#!/usr/bin/env python3
"""Alimente data/tb_fr.json pour le dashboard TB1/TB2 France.

DA  : API publique energy-charts.info (pas de cle, CC BY 4.0) avec retries/backoff
      (limite ~2 req/min/IP -> 429 possibles, on respecte Retry-After).
ID  : API RTE Wholesale Market (OAuth2 client_credentials) si RTE_CLIENT_ID /
      RTE_CLIENT_SECRET sont definis dans les secrets GitHub Actions.

Regle d'or : ne JAMAIS ecraser des donnees existantes par un fetch vide
(429, panne, timeout, etc.). Si un fetch echoue, on conserve l'ancien bloc.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # fallback si zoneinfo indisponible
    PARIS = timezone(timedelta(hours=1))

DAYS = int(os.getenv("HISTORY_DAYS", "400"))
OUT = os.getenv("OUT", "data/tb_fr.json")
EC = "https://api.energy-charts.info/price?bzn=FR&start={s}&end={e}"
RTE_TOKEN = "https://digital.iservices.rte-france.com/token/oauth/"
RTE_API = "https://digital.iservices.rte-france.com/open_api/"
RTE_ID_RESOURCE = os.getenv("RTE_ID_RESOURCE", "wholesale_market/v1/epex_spot_power_exchanges")


def http_json(url, headers=None, data=None, retries=5):
    """GET/POST JSON avec retry + backoff sur 429 et 5xx."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers or {}, data=data)
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                wait = min(60, 15 * (attempt + 1))
                print(f"HTTP {e.code} sur {url[:80]}, retry dans {wait}s ({attempt + 1}/{retries})", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError(f"echec apres {retries} tentatives: {url[:80]} (derniere erreur: {last})")


def fetch_da():
    end = datetime.now(PARIS).date() + timedelta(days=1)
    start = end - timedelta(days=DAYS)
    j = http_json(EC.format(s=start.isoformat(), e=end.isoformat()))
    pts = [[t, p] for t, p in zip(j["unix_seconds"], j["price"]) if p is not None]
    return pts


def fetch_id_rte():
    cid = os.getenv("RTE_CLIENT_ID")
    secret = os.getenv("RTE_CLIENT_SECRET")
    if not (cid and secret):
        print("RTE_CLIENT_ID/SECRET absents -> intraday non recupere (normal si secrets non configures)")
        return []
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    tok = http_json(
        RTE_TOKEN,
        headers={"Authorization": "Basic " + basic},
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
    )
    end = datetime.now(PARIS)
    start = end - timedelta(days=DAYS)
    url = RTE_API + RTE_ID_RESOURCE + "?" + urllib.parse.urlencode({
        "start_date": start.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "end_date": end.strftime("%Y-%m-%dT%H:%M:%S%z"),
    })
    j = http_json(url, headers={"Authorization": "Bearer " + tok["access_token"]})
    recs = j.get("values")
    if recs is None:
        recs = next((v for v in j.values() if isinstance(v, list)), [])
    out = []
    for r in recs:
        t = r.get("start") or r.get("datetime") or r.get("date")
        p = r.get("price")
        if p is None:
            p = r.get("value")
        if t and p is not None:
            dt = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            out.append([int(dt.timestamp()), p])
    return out


def read_old():
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
            return old.get("da") or [], old.get("id") or []
        except Exception as e:
            print(f"lecture de l'ancien {OUT} impossible ({e}), on repart de zero", file=sys.stderr)
    return [], []


def main():
    old_da, old_id = read_old()
    da, id_ = old_da, old_id
    try:
        new_da = fetch_da()
        if new_da:
            da = new_da
        else:
            print("DA: reponse vide, on garde l'ancien bloc", file=sys.stderr)
    except Exception as e:
        print(f"DA energy-charts KO, on garde l'ancien bloc: {e}", file=sys.stderr)
    try:
        new_id = fetch_id_rte()
        if new_id:
            id_ = new_id
    except Exception as e:
        print(f"ID RTE KO, on garde l'ancien bloc: {e}", file=sys.stderr)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({
            "zone": "FR",
            "generated_at": datetime.now(PARIS).isoformat(),
            "da": da,
            "id": id_,
        }, f)
    print(f"OK: {len(da)} pts DA, {len(id_)} pts ID -> {OUT} (genere le {datetime.now(PARIS).isoformat()})")


if __name__ == "__main__":
    main()
