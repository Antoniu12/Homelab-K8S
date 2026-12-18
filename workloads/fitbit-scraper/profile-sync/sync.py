"""Daily sync of data the fitbit-fetch-data collector does not store.

- Profile: the age from the Google Health profile (Google updates it on the birthday).
- VO2Max:  Fitbit's own daily VO2 max ("cardio fitness score"), full history every run.

Standard library only, so it runs on a plain python image. The refresh token is read from
the collector's token file and never written back; client id/secret and InfluxDB credentials
come from the environment.
"""
import base64
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

API = "https://health.googleapis.com/v4/users/me"
TZ = ZoneInfo(os.environ.get("LOCAL_TIMEZONE", "Europe/Bucharest"))


def http(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    return json.loads(body) if body else None


def access_token():
    with open(os.environ["TOKEN_FILE_PATH"], encoding="utf-8") as f:
        refresh = json.load(f)["refresh_token"]
    data = urllib.parse.urlencode({
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }).encode()
    return http("https://oauth2.googleapis.com/token", data)["access_token"]


def get_all(path, auth):
    points, token = [], None
    while True:
        q = {"pageSize": 1000}
        if token:
            q["pageToken"] = token
        page = http(f"{API}/{path}?{urllib.parse.urlencode(q)}", headers=auth)
        points += page.get("dataPoints", [])
        token = page.get("nextPageToken")
        if not token:
            return points


def local_midnight_ns(d):
    """Same convention as the collector: daily values at local midnight of that date."""
    t = dt.datetime(d["year"], d["month"], d["day"], tzinfo=TZ)
    return int(t.timestamp()) * 10**9


def write(lines):
    q = urllib.parse.urlencode({"db": os.environ["INFLUXDB_DATABASE"], "precision": "ns"})
    url = f"http://{os.environ['INFLUXDB_HOST']}:{os.environ['INFLUXDB_PORT']}/write?{q}"
    cred = f"{os.environ['INFLUXDB_USERNAME']}:{os.environ['INFLUXDB_PASSWORD']}"
    http(url, "\n".join(lines).encode(), method="POST",
         headers={"Authorization": "Basic " + base64.b64encode(cred.encode()).decode()})


def main():
    auth = {"Authorization": "Bearer " + access_token()}
    device = os.environ.get("DEVICENAME", "Fitbit Air").replace(" ", "\\ ")
    lines = []

    profile = http(f"{API}/profile", headers=auth)
    if "age" in profile:
        lines.append(f"Profile age={int(profile['age'])}i")

    for p in get_all("dataTypes/daily-vo2-max/dataPoints", auth):
        v = p.get("dailyVo2Max", {})
        if "vo2Max" not in v or "date" not in v:
            continue
        level = str(v.get("cardioFitnessLevel", "")).replace('"', "")
        lines.append(f'VO2Max,Device={device} value={float(v["vo2Max"])},level="{level}" '
                     f'{local_midnight_ns(v["date"])}')

    if lines:
        write(lines)
    print(f"profile age: {'yes' if 'age' in profile else 'missing'}, "
          f"VO2 max points written: {len(lines) - ('age' in profile)}")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code} {e.url.split('?')[0]}: {e.read()[:300]!r}", file=sys.stderr)
        sys.exit(1)
