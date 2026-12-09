#!/usr/bin/env python3
"""Alimente data/tb_fr.json pour le dashboard TB1/TB2 France.

- Day-ahead : API publique energy-charts.info (pas de cle, CC BY 4.0).
- Intraday  : API RTE Wholesale Market (compte gratuit sur data.rte-france.com,
  abonnement a l'API "Wholesale Market", OAuth2 client_credentials).
  Le chemin de ressource RTE_ID_RESOURCE est a ajuster selon votre catalogue :
  https://data.rte-france.com/catalog/-/api/market/Wholesale-Market/v1.0
"""
import base64
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # fallback approximatif
    PARIS = timezone(timedelta(hours=1))

DAYS = int(os.getenv("HISTORY_DAYS", "400"))
OUT = os.getenv("OUT", "data/tb_fr.json")
EC = "https://api.energy-charts.info/price?bzn=FR&start={s}&end={e}"
RTE_TOKEN = "https://digital.iservices.rte-france.com/token/oauth/"
RTE_API = "https://digital.iservices.rte-france.com/open_api/"
RTE_ID_RESOURCE = os.getenv("RTE_ID_RESOURCE", "wholesale_market/v1/epex_spot_power_exchanges")


def http_json(url, headers=None, data=None):
    req = urllib.request.Request(url, headers=headers or {}, data=data)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def fetch_da():
    end = datetime.now(PARIS).date() + timedelta(days=1)
    start = end - timedelta(days=DAYS)
    j = http_json(EC.format(s=start.isoformat(), e=end.isoformat()))
    return [[t, p] for t, p in zip(j["unix_seconds"], j["price"]) if p is not None]


def fetch_id_rte():
    cid, secret = os.getenv("RTE_CLIENT_ID"), os.getenv("RTE_CLIENT_SECRET")
    if not (cid and secret):
        print("RTE_CLIENT_ID/SECRET absents -> intraday ignore")
        return []
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    tok = http_json(
        RTE_TOKEN,
        headers={"Authorization": "Basic " + basic},
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
    )
    end = datetime.now(PARIS)
    start = end - timedelta(days=DAYS)
    # RTE exige l'heure locale AVEC offset (ex. 2026-12-09T00:00:00+01:00)
    url = RTE_API + RTE_ID_RESOURCE + "?" + urllib.parse.urlencode(
        {
            "start_date": start.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "end_date": end.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    j = http_json(url, headers={"Authorization": "Bearer " + tok["access_token"]})
    recs = j.get("values") or next((v for v in j.values() if isinstance(v, list)), [])
    out = []
    for r in recs:  # adapter les cles selon le schema exact du guide PDF RTE
        t = r.get("start") or r.get("datetime") or r.get("date")
        p = r.get("price") or r.get("value")
        if t and p is not None:
            out.append([int(datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()), p])
    return out


def main():
    da, id_ = [], []
    try:
        da = fetch_da()
    except Exception as e:
        print("DA energy-charts KO:", e, file=sys.stderr)
    try:
        id_ = fetch_id_rte()
    except Exception as e:
        print("ID RTE KO:", e, file=sys.stderr)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    payload = {"zone": "FR", "generated_at": datetime.now(PARIS).isoformat(), "da": da, "id": id_}
    with open(OUT, "w") as f:
        json.dump(payload, f)
    print(f"OK: {len(da)} pts DA, {len(id_)} pts ID -> {OUT}")


if __name__ == "__main__":
    main()
