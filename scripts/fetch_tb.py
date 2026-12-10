import base64
import json
import os
import re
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
# API RTE Wholesale Market v3 : UNE seule ressource, /france_power_exchanges, = marche DAY-AHEAD
# (EPEX SPOT / Nord Pool) pour J et J+1 uniquement, SANS aucun parametre de plage (guide v3.0 du
# 25/10/2024). Elle ne fournit ni intraday ni historique. L intraday continu (M7) est payant (EEX).
STATUS_OUT = os.getenv("STATUS_OUT", "data/rte_status.json")


def write_status(st):
    """Publie un diagnostic (sans aucun secret) pour comprendre pourquoi l'intraday est vide."""
    try:
        os.makedirs(os.path.dirname(STATUS_OUT), exist_ok=True)
        st["at"] = datetime.now(PARIS).isoformat()
        with open(STATUS_OUT, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception as e:
        print(f"ecriture du statut KO: {e}", file=sys.stderr)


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
            try:
                body = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                body = ""
            err = RuntimeError(f"HTTP {e.code} sur {url[:90]} body={body}")
            err.code = e.code
            raise err
    raise RuntimeError(f"echec apres {retries} tentatives: {url[:80]} (derniere erreur: {last})")


def fetch_da():
    end = datetime.now(PARIS).date() + timedelta(days=1)
    start = end - timedelta(days=DAYS)
    j = http_json(EC.format(s=start.isoformat(), e=end.isoformat()))
    pts = [[t, p] for t, p in zip(j["unix_seconds"], j["price"]) if p is not None]
    return pts


def fetch_id_rte():
    """Pas de source intraday gratuite pour la France : RTE Wholesale Market v3 = day-ahead
    J/J+1 uniquement (voir commentaire en haut) ; EPEX SPOT intraday continu (M7) = payant.
    -> bloc id laisse vide, diagnostic publie dans data/rte_status.json.
    Si tu prends un abonnement EPEX plus tard, branche le telechargement ici."""
    st = {"days": DAYS, "ok": False, "step": "source",
          "error": "pas de source intraday gratuite : RTE Wholesale Market v3 expose uniquement france_power_exchanges (day-ahead J/J+1, aucun parametre de plage, guide v3.0 du 25/10/2024) ; intraday continu EPEX M7 = payant (EEX webshop)"}
    cid = os.getenv("RTE_CLIENT_ID")
    secret = os.getenv("RTE_CLIENT_SECRET")
    st["secrets_present"] = bool(cid and secret)
    write_status(st)
    print("ID : pas de source intraday gratuite -> bloc id laisse vide (voir data/rte_status.json)")
    return []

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
    da, id_ = old_da, []  # pas de source intraday gratuite : on remet id a zero plutot que garder d'anciennes donnees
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
