"""Generate the 'Health Overview' Grafana dashboard (InfluxQL + server-side expressions).

Usage (from this folder): python build_overview.py fitbit-overview.json
"""
import json
import sys

DS = {"type": "influxdb", "uid": "fitbit-influxdb"}
# Age for HRmax in the VO2 max estimate comes from the Google Health profile, written daily
# to the "Profile" measurement by the fitbit-profile-sync CronJob (it changes on the birthday).
AGE_Q = 'SELECT last("age") FROM "Profile" WHERE time > now() - 400d'
EXPR = {"type": "__expr__", "uid": "__expr__"}

# Day buckets aligned at 12:00 UTC: the night's sleep (starts ~21-23 UTC) and the
# daily vitals Fitbit stamps at local midnight (21/22 UTC) fall into the same bucket.
DAY = "GROUP BY time(1d,12h) fill(none)"
EXT = "time >= ${__from}ms - 30d AND time <= ${__to}ms"  # range + 30 days for baselines
MAIN_SLEEP = "\"isMainSleep\" = 'True' AND "

_ids = iter(range(1, 1000))


def iq(ref, q, hide=False, alias=None, fmt="time_series"):
    t = {"refId": ref, "datasource": DS, "query": q, "rawQuery": True,
         "resultFormat": fmt, "hide": hide}
    # Hidden queries feed server-side expressions. A common alias gives them the same
    # series name, so Math can combine them without "items dropped from union" warnings.
    alias = alias or ("v" if hide else None)
    if alias:
        t["alias"] = alias
    return t


def math(ref, expr, hide=False):
    return {"refId": ref, "datasource": EXPR, "type": "math", "expression": expr, "hide": hide}


def reduce(ref, src, fn="last"):
    return {"refId": ref, "datasource": EXPR, "type": "reduce", "expression": src,
            "reducer": fn, "settings": {"mode": "dropNN"}, "hide": True}


def zscore(p, meas, field, where=""):
    """Daily value, 30-day moving baseline and stddev -> z-score expression ${p}Z."""
    return [
        iq(p + "D", f'SELECT mean("{field}") FROM "{meas}" WHERE {where}$timeFilter {DAY}', True),
        iq(p + "B", f'SELECT moving_average(mean("{field}"), 30) FROM "{meas}" WHERE {where}{EXT} {DAY}', True),
        iq(p + "S", f'SELECT stddev("{field}") FROM "{meas}" WHERE {where}{EXT}', True),
        reduce(p + "SD", p + "S"),
        math(p + "Z", f"(${p}D - ${p}B) / ${p}SD", True),
    ]


def vitals_inputs():
    return (zscore("R", "RestingHR", "value")
            + zscore("H", "HRV", "dailyRmssd")
            + zscore("BR", "BreathingRate", "value")
            + [iq("TZ", f'SELECT mean("RelativeValue") / mean("stddev30d") FROM "Skin Temperature Variation" WHERE $timeFilter {DAY}', True)])


def clamp(ref, src, hide=False):
    return math(ref, f"(${src} > 100) * 100 + (${src} >= 0) * (${src} <= 100) * ${src}", hide)


STRESS_DESC = (
    "Derived nightly physiological stress, 0-100 (not Fitbit's own stress score). "
    "z = (last night - 30-day moving average) / stddev for resting HR (zR), HRV RMSSD (zH) and breathing rate (zB); "
    "zT = skin temperature deviation / its 30-day stddev. "
    "Stress = 30 + 12*(zR - zH) + 8*max(zB, 0) + 8*|zT|, clamped to 0-100. "
    "A normal night is about 30; >60 means the body is clearly under load (illness, alcohol, hard training, poor sleep).")
READY_DESC = (
    "Derived readiness / recovery, 0-100 (not Fitbit's Daily Readiness). "
    "Readiness = 40 + 30*min(sleep hours / 8, 1) + 10*zH - 10*zR - 5*|zT|, clamped to 0-100, "
    "with the same z-scores as the stress score. A normal night with 8 h of sleep gives about 70.")


def stress_targets(final="STRESS", hide_final=False):
    return vitals_inputs() + [
        math("SX", "30 + 12 * ($RZ - $HZ) + 8 * ($BRZ > 0) * $BRZ + 8 * abs($TZ)", True),
        clamp(final, "SX", hide_final),
    ]


def readiness_targets(final="READY", with_inputs=True, hide_final=False):
    t = vitals_inputs() if with_inputs else []
    return t + [
        iq("SL", f'SELECT mean("minutesAsleep") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}', True),
        math("SM", "($SL > 8) + ($SL <= 8) * $SL / 8", True),
        math("RX", "40 + 30 * $SM + 10 * $HZ - 10 * $RZ - 5 * abs($TZ)", True),
        clamp(final, "RX", hide_final),
    ]


def steps(*pairs, base="red"):
    s = [{"color": base, "value": None}]
    for v, c in pairs:
        s.append({"color": c, "value": v})
    return {"mode": "absolute", "steps": s}


def gauge(title, targets, x, y, unit, mn, mx, thr, desc, decimals=0, w=4, h=6,
          time_from=None, display=None):
    p = {
        "id": next(_ids), "type": "gauge", "title": title, "description": desc,
        "datasource": {"type": "datasource", "uid": "-- Mixed --"} if any(
            t["datasource"] == EXPR for t in targets) else DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": {
            "unit": unit, "min": mn, "max": mx, "decimals": decimals,
            "color": {"mode": "thresholds"}, "thresholds": thr,
            "displayName": display or title,
        }, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "showThresholdLabels": False, "showThresholdMarkers": True,
                    "orientation": "auto", "sizing": "auto"},
    }
    if time_from:
        p["timeFrom"] = time_from
        p["hideTimeOverride"] = True
    return p


def stat(title, targets, x, y, unit, thr, desc, decimals=0, w=4, h=4, time_from=None,
         fields="", text_mode="value", color_mode="background"):
    p = {
        "id": next(_ids), "type": "stat", "title": title, "description": desc,
        "datasource": {"type": "datasource", "uid": "-- Mixed --"} if any(
            t["datasource"] == EXPR for t in targets) else DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals,
                                     "color": {"mode": "thresholds"}, "thresholds": thr,
                                     "displayName": title},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": fields, "values": False},
                    "colorMode": color_mode, "graphMode": "none", "textMode": text_mode,
                    "justifyMode": "center", "orientation": "auto"},
    }
    if time_from:
        p["timeFrom"] = time_from
        p["hideTimeOverride"] = True
    return p


def series(title, targets, x, y, w, h, unit, desc, draw="line", stack=False, thr=None,
           thr_style="off", overrides=None, decimals=None, mn=None, mx=None, fill=10, points="auto",
           time_from=None):
    d = {"unit": unit, "custom": {
        "drawStyle": draw, "lineWidth": 2, "fillOpacity": 80 if draw == "bars" else fill,
        "pointSize": 5, "showPoints": points, "spanNulls": False,
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
        "thresholdsStyle": {"mode": thr_style}, "barAlignment": 0,
        "gradientMode": "opacity" if draw != "bars" else "none"},
        "color": {"mode": "palette-classic"}}
    if decimals is not None:
        d["decimals"] = decimals
    if mn is not None:
        d["min"] = mn
    if mx is not None:
        d["max"] = mx
    if thr:
        d["thresholds"] = thr
    p = {
        "id": next(_ids), "type": "timeseries", "title": title, "description": desc,
        "datasource": {"type": "datasource", "uid": "-- Mixed --"} if any(
            t["datasource"] == EXPR for t in targets) else DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": d, "overrides": overrides or []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "none"}},
    }
    if time_from:
        p["timeFrom"] = time_from
    return p


def name(ref, display, color=None, extra=None):
    props = [{"id": "displayName", "value": display}]
    if color:
        props.append({"id": "color", "value": {"mode": "fixed", "fixedColor": color}})
    props += extra or []
    return {"matcher": {"id": "byFrameRefID", "options": ref}, "properties": props}


def dashed():
    return [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
            {"id": "custom.lineWidth", "value": 1}, {"id": "custom.fillOpacity", "value": 0},
            {"id": "custom.showPoints", "value": "never"}]


def row(title, y, collapsed=False):
    return {"id": next(_ids), "type": "row", "title": title, "collapsed": collapsed,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []}


BASELINE_DESC = ("Baseline = your average over the last 30 days; normal range = baseline +/- 1 standard "
                 "deviation (about 2 nights out of 3 fall inside it). The same baseline drives the "
                 "stress and readiness scores.")


def band(meas, field):
    """30-day moving baseline with a shaded +/- 1 SD band (expressions LO/HI)."""
    return [
        iq("C", f'SELECT moving_average(mean("{field}"), 30) FROM "{meas}" WHERE {EXT} {DAY}', alias="v"),
        iq("S", f'SELECT stddev("{field}") FROM "{meas}" WHERE {EXT}', True), reduce("SR", "S"),
        math("LO", "$C - $SR"), math("HI", "$C + $SR"),
    ]


def band_overrides():
    flat = [{"id": "custom.lineWidth", "value": 0}, {"id": "custom.showPoints", "value": "never"}]
    return [name("C", "30-day baseline", "text", dashed()),
            name("LO", "Normal low", "text", flat + [{"id": "custom.fillOpacity", "value": 0},
                                                      {"id": "custom.hideFrom", "value": {"legend": True, "tooltip": False, "viz": False}}]),
            name("HI", "Normal range (+/-1 SD)", "text", flat + [{"id": "custom.fillOpacity", "value": 15},
                                                                 {"id": "custom.fillBelowTo", "value": "Normal low"}])]


def base_q(meas, field, where="", scale="", now_label="Today"):
    f = f'"{field}"'
    return iq("A", f'SELECT last({f}){scale} AS "{now_label}", mean({f}){scale} AS "Baseline", '
                   f'(mean({f}) - stddev({f})){scale} AS "Low", (mean({f}) + stddev({f})){scale} AS "High" '
                   f'FROM "{meas}" WHERE {where}time > now() - 30d', alias="$col")


def base_stat(title, target, x, y, unit, desc, decimals=0):
    return {
        "id": next(_ids), "type": "stat", "title": title, "description": desc + " " + BASELINE_DESC,
        "datasource": DS, "gridPos": {"h": 4, "w": 6, "x": x, "y": y}, "targets": [target],
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": {"mode": "fixed", "fixedColor": "text"}},
                        "overrides": [{"matcher": {"id": "byRegexp", "options": "Today|Last night"},
                                       "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}}]}]},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "none", "textMode": "value_and_name",
                    "justifyMode": "center", "orientation": "vertical", "wideLayout": True},
    }


def build():
    panels = []
    y = 0
    panels.append(row("Today - am I OK?", y)); y += 1

    # --- Row 1: scores and sleep -------------------------------------------------
    panels.append(gauge("Readiness", readiness_targets(), 0, y, "none", 0, 100,
                        steps((40, "orange"), (60, "green")), READY_DESC, time_from="60d"))
    panels.append(gauge("Stress", stress_targets(), 4, y, "none", 0, 100,
                        steps((40, "yellow"), (60, "red"), base="green"), STRESS_DESC, time_from="60d"))
    panels.append(gauge("Sleep last night", [iq("A", f'SELECT last("minutesAsleep") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}time > now() - 36h')],
                        8, y, "h", 0, 12, steps((6, "orange"), (7, "green"), (9.5, "yellow")),
                        "Time asleep in the main sleep of last night. Target 7-9 h for adults.", decimals=1))
    panels.append(gauge("Sleep efficiency", [iq("A", f'SELECT last("efficiency") FROM "Sleep Summary" WHERE {MAIN_SLEEP}time > now() - 36h')],
                        12, y, "percent", 50, 100, steps((75, "orange"), (85, "green")),
                        "Time asleep / time in bed, as reported by Fitbit. 85 % or more is good."))
    panels.append(gauge("Deep + REM", [iq("A", f'SELECT (last("minutesDeep") + last("minutesREM")) * 100 / last("minutesAsleep") FROM "Sleep Summary" WHERE {MAIN_SLEEP}time > now() - 36h')],
                        16, y, "percent", 0, 60, steps((25, "orange"), (33, "green")),
                        "Share of last night's sleep spent in deep and REM sleep (the restorative stages). "
                        "Typical healthy adults: deep 13-23 % + REM 20-25 %, so about 33-48 %."))
    panels.append(gauge("Resting heart rate", [iq("A", 'SELECT last("value") FROM "RestingHR" WHERE time > now() - 3d')],
                        20, y, "bpm", 40, 100, steps((50, "green"), (68, "yellow"), (78, "red"), base="blue"),
                        "Fitbit resting heart rate for today (from last night). Lower is generally better; "
                        "compare with 'RHR vs baseline' below, a rise of 5+ bpm over your normal often means illness, "
                        "stress, alcohol or overtraining."))
    y += 6

    # --- Row 2: vitals and activity ----------------------------------------------
    panels.append(gauge("HRV (RMSSD)", [iq("A", 'SELECT last("dailyRmssd") FROM "HRV" WHERE time > now() - 3d')],
                        0, y, "ms", 0, 120, steps((25, "orange"), (40, "green")),
                        "Heart rate variability during sleep (RMSSD). Higher is better; it is very personal, "
                        "so look at 'HRV vs baseline' below more than at the absolute value."))
    panels.append(gauge("SpO2 last night", [iq("A", 'SELECT last("avg") FROM "SPO2" WHERE time > now() - 3d')],
                        4, y, "percent", 85, 100, steps((90, "orange"), (95, "green")),
                        "Average blood oxygen saturation during last night's sleep. 95 % or more is normal.", decimals=1))
    panels.append(gauge("Breathing rate", [iq("A", 'SELECT last("value") FROM "BreathingRate" WHERE time > now() - 3d')],
                        8, y, "none", 8, 28, steps((10, "orange"), (12, "green"), (20, "orange"), (24, "red")),
                        "Breaths per minute during sleep. Normal for adults at rest: 12-20.", decimals=1,
                        display="Breathing rate (br/min)"))
    panels.append(gauge("Skin temperature", [iq("A", 'SELECT last("RelativeValue") FROM "Skin Temperature Variation" WHERE time > now() - 3d')],
                        12, y, "celsius", -2, 2, steps((-1, "orange"), (-0.5, "green"), (0.5, "orange"), (1, "red")),
                        "Nightly skin temperature deviation from your personal baseline. "
                        "Within +/-0.5 C is normal; +1 C or more can be an early sign of illness.", decimals=2))
    panels.append(gauge("Steps today", [iq("A", 'SELECT last("value") FROM "Total Steps" WHERE time > now() - 26h')],
                        16, y, "none", 0, 15000, steps((5000, "orange"), (7500, "yellow"), (10000, "green")),
                        "Steps so far today. Goal 10 000."))
    panels.append(gauge("Active zone minutes (7 d)", [iq("A", 'SELECT sum("Fat Burn") + 2 * sum("Cardio") + 2 * sum("Peak") FROM "HR zones" WHERE time > now() - 7d')],
                        20, y, "none", 0, 300, steps((75, "yellow"), (150, "green")),
                        "Active zone minutes in the last 7 days, Fitbit style: fat-burn minutes count once, "
                        "cardio and peak minutes count twice. WHO recommends at least 150 per week."))
    y += 6

    # --- Row 3: baselines, fitness, device ---------------------------------------
    panels.append(stat("RHR vs baseline", zscore("R", "RestingHR", "value")[:2] + [math("DR", "$RD - $RB")],
                       0, y, "bpm", steps((3, "yellow"), (6, "red"), base="green"),
                       "Today's resting HR minus its 30-day moving average. Positive = higher than usual (worse).",
                       decimals=1, time_from="60d"))
    panels.append(stat("HRV vs baseline", zscore("H", "HRV", "dailyRmssd")[:2] + [math("DH", "($HD / $HB - 1) * 100")],
                       4, y, "percent", steps((-20, "yellow"), (-10, "green")),
                       "Last night's HRV versus its 30-day moving average. Negative = lower than usual (worse).",
                       decimals=0, time_from="60d"))
    vo2_thr = steps((35, "orange"), (42, "yellow"), (46, "green"), (52, "blue"))
    panels.append(stat("VO2 max (Fitbit)", [iq("A", 'SELECT last("value") FROM "VO2Max" WHERE time > now() - 30d')],
                       8, y, "none", vo2_thr,
                       "Fitbit's own cardio fitness score (VO2 max, ml/kg/min) from Google Health, "
                       "synced daily by the fitbit-profile-sync CronJob. Colors follow typical norms for men in their 20s.",
                       decimals=1))
    panels.append(stat("VO2 max (estimate)", [
        iq("AG", AGE_Q, True), reduce("AGR", "AG"),
        iq("R7", 'SELECT mean("value") FROM "RestingHR" WHERE time > now() - 7d', True), reduce("R7R", "R7"),
        math("V", "15.3 * (208 - 0.7 * $AGR) / $R7R")],
                       12, y, "none", steps((35, "orange"), (42, "yellow"), (46, "green"), (52, "blue")),
                       "Cardio fitness estimated with the Uth formula: VO2max = 15.3 * HRmax / RHR, "
                       "HRmax = 208 - 0.7 * age (age from the Google Health profile), RHR = 7-day average. "
                       "An estimate, in ml/kg/min. Colors follow typical norms for men in their 20s.",
                       decimals=1, w=3))
    panels.append(stat("Weight", [iq("A", 'SELECT last("weightKg") FROM "weight" WHERE time > now() - 365d')],
                       15, y, "masskg", steps(base="text"), "Last weight entry in Fitbit / Google Health.",
                       decimals=1, color_mode="value", w=3))
    panels.append(stat("Battery", [iq("A", 'SELECT last("value") FROM "DeviceBatteryLevel" WHERE time > now() - 7d')],
                       18, y, "percent", steps((20, "orange"), (40, "green")),
                       "Tracker battery level at the last sync.", w=3))
    panels.append(stat("Last data", [iq("A", 'SELECT last("value") FROM "HeartRate_Intraday" WHERE time > now() - 30d')],
                       21, y, "dateTimeFromNow", steps(base="text"),
                       "Time of the newest heart-rate sample in the database. If this is hours old, "
                       "the collector or the Google token has a problem.", fields="/^Time$/", color_mode="value", w=3))
    y += 4

    # --- Baselines --------------------------------------------------------------------
    panels.append(row("Your baselines (last 30 days)", y)); y += 1
    panels.append(base_stat("Resting heart rate", base_q("RestingHR", "value"), 0, y, "bpm",
                            "Lower than the baseline is good."))
    panels.append(base_stat("HRV (RMSSD)", base_q("HRV", "dailyRmssd"), 6, y, "ms",
                            "Higher than the baseline is good.", 1))
    panels.append(base_stat("Breathing rate", base_q("BreathingRate", "value"), 12, y, "none",
                            "Breaths per minute during sleep; it rises with illness.", 1))
    panels.append(base_stat("SpO2", base_q("SPO2", "avg"), 18, y, "percent",
                            "Average blood oxygen per night.", 1))
    y += 4
    panels.append(base_stat("Sleep", base_q("Sleep Summary", "minutesAsleep", MAIN_SLEEP, " / 60", "Last night"),
                            0, y, "h", "Hours asleep in the main sleep.", 1))
    panels.append(base_stat("Sleep efficiency", base_q("Sleep Summary", "efficiency", MAIN_SLEEP, "", "Last night"),
                            6, y, "percent", "Time asleep / time in bed."))
    panels.append(base_stat("Skin temperature", iq("A",
        'SELECT last("nightlyTemperatureCelsius") AS "Last night", last("baselineTemperatureCelsius") AS "Baseline", '
        'last("baselineTemperatureCelsius") - last("stddev30d") AS "Low", last("baselineTemperatureCelsius") + last("stddev30d") AS "High" '
        'FROM "Skin Temperature Variation" WHERE time > now() - 3d', alias="$col"),
        12, y, "celsius", "Nightly skin temperature; here the baseline and spread are Fitbit's own (30 days).", 2))
    panels.append(base_stat("Steps per day", base_q("Total Steps", "value"), 18, y, "none",
                            "Daily steps; 'Today' is the count so far."))
    y += 4

    # --- Trends ---------------------------------------------------------------------
    panels.append(row("Trends", y)); y += 1
    zone = steps((40, "yellow"), (60, "green"))
    panels.append(series("Readiness and stress", readiness_targets("READY") + stress_targets("STRESS")[len(vitals_inputs()):],
                         0, y, 24, 8, "none", READY_DESC + " " + STRESS_DESC, mn=0, mx=100, points="always",
                         overrides=[name("READY", "Readiness", "green"), name("STRESS", "Stress", "orange")]))
    y += 8

    panels.append(series("Resting heart rate", [
        iq("A", f'SELECT mean("value") FROM "RestingHR" WHERE $timeFilter {DAY}'),
        iq("B", f'SELECT moving_average(mean("value"), 7) FROM "RestingHR" WHERE {EXT} {DAY}'),
        *band("RestingHR", "value")],
        0, y, 12, 8, "bpm", "Daily resting heart rate with a 7-day average, your 30-day baseline and the "
        "shaded normal range (baseline +/- 1 SD). Above the band = body under load.", points="always",
        overrides=[name("A", "RHR", "red"), name("B", "7-day avg", "yellow")] + band_overrides()))
    panels.append(series("HRV (RMSSD)", [
        iq("A", f'SELECT mean("dailyRmssd") FROM "HRV" WHERE $timeFilter {DAY}'),
        iq("B", f'SELECT moving_average(mean("dailyRmssd"), 7) FROM "HRV" WHERE {EXT} {DAY}'),
        *band("HRV", "dailyRmssd")],
        12, y, 12, 8, "ms", "Nightly HRV with a 7-day average, your 30-day baseline and the shaded normal range "
        "(baseline +/- 1 SD). Below the band or a falling trend = accumulated fatigue.",
        points="always",
        overrides=[name("A", "HRV", "purple"), name("B", "7-day avg", "blue")] + band_overrides()))
    y += 8

    panels.append(series("Sleep stages per night", [
        iq("A", f'SELECT mean("minutesDeep") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}'),
        iq("B", f'SELECT mean("minutesREM") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}'),
        iq("C", f'SELECT mean("minutesLight") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}'),
        iq("D", f'SELECT mean("minutesAwake") / 60 FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}')],
        0, y, 12, 8, "h", "Main sleep of each night split by stage. The dashed line is the 7 h minimum.",
        draw="bars", stack=True, decimals=1, thr=steps((7, "green"), base="transparent"), thr_style="dashed",
        overrides=[name("A", "Deep", "dark-blue"), name("B", "REM", "light-blue"),
                   name("C", "Light", "super-light-blue"), name("D", "Awake", "orange")]))
    panels.append(series("Sleep quality", [
        iq("A", f'SELECT mean("efficiency") FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}'),
        iq("B", f'SELECT (mean("minutesDeep") + mean("minutesREM")) * 100 / mean("minutesAsleep") FROM "Sleep Summary" WHERE {MAIN_SLEEP}$timeFilter {DAY}'),
        iq("C", f'SELECT mean("min") FROM "SPO2" WHERE $timeFilter {DAY}')],
        12, y, 12, 8, "percent", "Sleep efficiency, share of deep + REM sleep and the lowest SpO2 of each night.",
        points="always", mn=0, mx=100,
        overrides=[name("A", "Efficiency", "green"), name("B", "Deep + REM", "blue"), name("C", "Lowest SpO2", "red")]))
    y += 8

    panels.append(series("Steps per day", [
        iq("A", 'SELECT "value" FROM "Total Steps" WHERE $timeFilter'),
        iq("B", f'SELECT moving_average(mean("value"), 7) FROM "Total Steps" WHERE {EXT} {DAY}')],
        0, y, 12, 8, "none", "Daily steps with a 7-day average. The dashed line is the 10 000 goal.",
        draw="bars", thr=steps((10000, "green"), base="transparent"), thr_style="dashed",
        overrides=[name("A", "Steps", "green"),
                   name("B", "7-day avg", "yellow", [{"id": "custom.drawStyle", "value": "line"},
                                                      {"id": "custom.fillOpacity", "value": 0}])]))
    panels.append(series("Active zone minutes per week", [
        iq("A", 'SELECT sum("Fat Burn") + 2 * sum("Cardio") + 2 * sum("Peak") FROM "HR zones" WHERE $timeFilter GROUP BY time(7d, 4d) fill(0)')],
        12, y, 12, 8, "none", "Weekly active zone minutes (Monday to Sunday, UTC). The dashed line is the WHO target of 150.",
        draw="bars", thr=steps((150, "green"), base="transparent"), thr_style="dashed",
        overrides=[name("A", "Active zone minutes", "orange")]))
    y += 8

    panels.append(series("SpO2 per night", [
        iq("A", 'SELECT "avg" FROM "SPO2" WHERE $timeFilter'),
        iq("B", 'SELECT "min" FROM "SPO2" WHERE $timeFilter')],
        0, y, 8, 8, "percent", "Average and lowest blood oxygen per night.", points="always", decimals=1,
        thr=steps((95, "transparent"), base="red"), thr_style="dashed",
        overrides=[name("A", "Average", "blue"), name("B", "Lowest", "red")]))
    panels.append(series("Breathing rate", [
        iq("A", 'SELECT "value" FROM "BreathingRate" WHERE $timeFilter'),
        iq("B", f'SELECT moving_average(mean("value"), 7) FROM "BreathingRate" WHERE {EXT} {DAY}'),
        *band("BreathingRate", "value")],
        8, y, 8, 8, "none", "Breaths per minute during sleep, with a 7-day average, 30-day baseline and "
        "normal range (+/- 1 SD).", points="always", decimals=1,
        overrides=[name("A", "Breaths/min", "green"), name("B", "7-day avg", "yellow")] + band_overrides()))
    panels.append(series("Skin temperature deviation", [
        iq("A", 'SELECT "RelativeValue" FROM "Skin Temperature Variation" WHERE $timeFilter')],
        16, y, 8, 8, "celsius", "Nightly deviation from your skin temperature baseline.", draw="bars", decimals=2,
        overrides=[name("A", "Deviation", "orange")]))
    y += 8

    panels.append(series("VO2 max", [
        iq("A", 'SELECT "value" FROM "VO2Max" WHERE $timeFilter'),
        iq("B", f'SELECT moving_average(mean("value"), 7) FROM "RestingHR" WHERE {EXT} {DAY}', True),
        iq("AG", AGE_Q, True), reduce("AGR", "AG"),
        math("E", "15.3 * (208 - 0.7 * $AGR) / $B")],
        0, y, 12, 8, "none", "Fitbit's VO2 max next to the Uth estimate from the 7-day average resting HR "
        "(see the VO2 max stats above), in ml/kg/min.", decimals=1, points="always",
        overrides=[name("A", "Fitbit", "blue"), name("E", "Estimate (Uth)", "text", dashed())]))
    panels.append(series("Weight", [
        iq("A", 'SELECT "weightKg" FROM "weight" WHERE $timeFilter'),
        iq("B", 'SELECT "value" FROM "bmi" WHERE $timeFilter')],
        12, y, 12, 8, "masskg", "Weight entries and BMI over the last year.", points="always", decimals=1,
        time_from="365d",
        overrides=[name("A", "Weight", "purple"),
                   name("B", "BMI", "text", [{"id": "unit", "value": "none"},
                                             {"id": "custom.axisPlacement", "value": "right"}])]))
    y += 8

    panels.append(series("Heart rate", [
        iq("A", 'SELECT mean("value") FROM "HeartRate_Intraday" WHERE $timeFilter GROUP BY time($__interval) fill(none)'),
        iq("B", 'SELECT max("value") FROM "HeartRate_Intraday" WHERE $timeFilter GROUP BY time($__interval) fill(none)')],
        0, y, 24, 8, "bpm", "Heart rate over the selected range (average and maximum per interval).", fill=0,
        points="never", overrides=[name("A", "Average", "red"), name("B", "Max", "orange", dashed())]))
    y += 8

    act = iq("A", 'SELECT "ActivityName", "duration" / 60 AS "Minutes", "steps", "calories", "AverageHeartRate" '
                  'FROM "Activity Records" WHERE $timeFilter ORDER BY time DESC', fmt="table")
    panels.append({
        "id": next(_ids), "type": "table", "title": "Activities", "datasource": DS,
        "description": "Recorded exercises, newest first.",
        "gridPos": {"h": 8, "w": 24, "x": 0, "y": y}, "targets": [act],
        "fieldConfig": {"defaults": {"decimals": 0}, "overrides": [
            {"matcher": {"id": "byName", "options": "Time"}, "properties": [{"id": "unit", "value": "dateTimeAsLocal"}]},
            {"matcher": {"id": "byName", "options": "ActivityName"}, "properties": [{"id": "displayName", "value": "Activity"}]},
            {"matcher": {"id": "byName", "options": "AverageHeartRate"}, "properties": [{"id": "displayName", "value": "Avg HR"}, {"id": "unit", "value": "bpm"}]}]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    })

    return {
        "uid": "fitbit-overview",
        "title": "Health Overview",
        "description": "At-a-glance health status from Google Health (Fitbit Air) data, with derived scores.",
        "tags": ["fitbit", "health"],
        "timezone": "browser",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "15m",
        "schemaVersion": 41,
        "time": {"from": "now-30d", "to": "now"},
        "links": [{"title": "Detailed Fitbit dashboard", "type": "link", "url": "/d/fitbit-health",
                   "icon": "dashboard", "keepTime": True, "targetBlank": False, "tooltip": "", "asDropdown": False,
                   "includeVars": False, "tags": []}],
        "templating": {"list": []},
        "annotations": {"list": []},
        "panels": panels,
    }


if __name__ == "__main__":
    with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
        json.dump(build(), f, indent=2)
        f.write("\n")
