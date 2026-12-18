"""Small helpers shared by the build_*.py dashboard generators (Prometheus panels)."""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}


_next_id = 0


def _id():
    global _next_id
    _next_id += 1
    return _next_id


def target(expr, legend="", instant=False, fmt="time_series", ref="A"):
    t = {"datasource": DS, "expr": expr, "refId": ref, "legendFormat": legend}
    if instant:
        t.update({"instant": True, "range": False})
    if fmt != "time_series":
        t["format"] = fmt
    return t


def thresholds(*steps):
    """steps: (value, color) pairs; the first value is ignored (base)."""
    return {
        "mode": "absolute",
        "steps": [{"value": None if i == 0 else v, "color": c} for i, (v, c) in enumerate(steps)],
    }


def row(title, y):
    return {"id": _id(), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []}


def stat(title, desc, expr, x, y, w=3, h=4, unit="none", steps=None, decimals=0):
    return {
        "id": _id(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(expr, instant=True)],
        "fieldConfig": {"defaults": {
            "unit": unit, "decimals": decimals,
            "thresholds": steps or thresholds((0, "green"), (1, "red")),
            "color": {"mode": "thresholds"},
        }, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background", "graphMode": "none", "textMode": "value",
                    "justifyMode": "center", "orientation": "auto"},
    }


def timeseries(title, desc, targets, x, y, w=8, h=8, unit="percentunit", maxv=None,
               stack=False, steps=None):
    defaults = {
        "unit": unit, "min": 0,
        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 30 if stack else 10,
                   "showPoints": "never", "spanNulls": True,
                   "stacking": {"mode": "normal" if stack else "none", "group": "A"},
                   "thresholdsStyle": {"mode": "dashed" if steps else "off"}},
        "color": {"mode": "palette-classic"},
    }
    if maxv is not None:
        defaults["max"] = maxv
    if steps:
        defaults["thresholds"] = steps
    return {
        "id": _id(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "table", "placement": "bottom",
                               "calcs": ["lastNotNull", "max"]},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def bargauge(title, desc, targets, x, y, w=8, h=8, unit="percentunit", maxv=1, steps=None):
    defaults = {"unit": unit, "min": 0, "color": {"mode": "thresholds"},
                "thresholds": steps or thresholds((0, "green"), (0.7, "orange"), (0.85, "red"))}
    if maxv is not None:
        defaults["max"] = maxv
    return {
        "id": _id(), "type": "bargauge", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"orientation": "horizontal", "displayMode": "gradient",
                    "showUnfilled": True, "valueMode": "color", "namePlacement": "top",
                    # Fixed sizes: auto-sizing makes long names huge and truncated.
                    "text": {"titleSize": 13, "valueSize": 16}, "minVizHeight": 10,
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    }


def table(title, desc, expr, x, y, columns, w=12, h=8, value_name="Value", unit="none"):
    """columns: label names to keep, in order; the query value becomes value_name."""
    keep = {c: i for i, c in enumerate(columns + ["Value"])}
    return {
        "id": _id(), "type": "table", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(expr, instant=True, fmt="table")],
        "fieldConfig": {"defaults": {"unit": unit, "decimals": 0}, "overrides": []},
        "options": {"showHeader": True, "cellHeight": "sm",
                    "sortBy": [{"displayName": value_name, "desc": True}]},
        # Keep only the useful labels (drops job, instance, uid...), then order and rename.
        "transformations": [
            {"id": "filterFieldsByName", "options": {"include": {"names": columns + ["Value"]}}},
            {"id": "organize", "options": {"indexByName": keep, "renameByName": {"Value": value_name}}},
        ],
    }


def write(dashboard, filename):
    out = Path(__file__).with_name(filename)
    out.write_text(json.dumps(dashboard, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out.name}: {len(dashboard['panels'])} panels, {out.stat().st_size} bytes")
