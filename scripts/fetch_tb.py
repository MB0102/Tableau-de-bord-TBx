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
RTE_ID_RESOURCES = [x.strip() for x in (os.getenv("RTE_ID_RESOURCE") or "").split(",") if x.strip()] or [
    "wholesale_market/v3/france_power_exchanges",
    "wholesale_market/v2/france_power_exchanges",
    "wholesale_market/v1/epex_spot_power_exchanges",
]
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


def parse_points(j):
    """Aplatit les formes connues : {cle: [{values: [{start_date, price}]}]} ou liste plate."""
    out = []
    def pick(d, *keys):
        for k in keys:
            v = d.get(k)
            if v is not None:
                return v
        return None
    def add(t, p):
        if t is not None and p is not None:
            try:
                dt = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
                out.append([int(dt.timestamp()), float(p)])
            except Exception:
                pass
    recs = j if isinstance(j, list) else (next((v for v in j.values() if isinstance(v, list)), []) if isinstance(j, dict) else [])
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        vals = rec.get("values")
        if isinstance(vals, list):
            for x in vals:
                if isinstance(x, dict):
                    add(pick(x, "start_date", "start", "datetime", "date"), pick(x, "price", "value"))
        else:
            add(pick(rec, "start_date", "start", "datetime", "date"), pick(rec, "price", "value"))
    out.sort(key=lambda p: p[0])
    return out


def rte_get(tok, res, start, end):
    url = RTE_API + res + "?" + urllib.parse.urlencode({
        "start_date": start.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "end_date": end.strftime("%Y-%m-%dT%H:%M:%S%z"),
    })
    return http_json(url, headers={"Authorization": "Bearer " + tok["access_token"]})


def fetch_id_rte():
    st = {"days": DAYS, "candidates": RTE_ID_RESOURCES}
    cid = os.getenv("RTE_CLIENT_ID")
    secret = os.getenv("RTE_CLIENT_SECRET")
    st["secrets_present"] = bool(cid and secret)
    st["cid_len"] = len(cid or "")
    st["secret_len"] = len(secret or "")
    st["cid_is_uuid"] = bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", cid or ""))
    st["cid_trim_diff"] = len(cid or "") - len((cid or "").strip())
    st["secret_trim_diff"] = len(secret or "") - len((secret or "").strip())
    if not (cid and secret):
        print("RTE_CLIENT_ID/SECRET absents -> intraday non recupere (normal si secrets non configures)")
        st.update(ok=False, step="secrets", error="RTE_CLIENT_ID/SECRET absents")
        write_status(st)
        return []
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    try:
        tok = http_json(
            RTE_TOKEN,
            headers={"Authorization": "Basic " + basic},
            data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
        )
        st["token_ok"] = True
    except Exception as e:
        st.update(ok=False, step="token", http=getattr(e, "code", None), error=str(e)[:300])
        write_status(st)
        raise
    end = datetime.now(PARIS)
    start = end - timedelta(days=DAYS)
    chosen = None
    for res in RTE_ID_RESOURCES:
        try:
            j = rte_get(tok, res, end - timedelta(days=1), end)
            parse_points(j)
            chosen = res
            break
        except Exception as e:
            st["probe " + res] = "HTTP %s %s" % (getattr(e, "code", "?"), str(e)[:80])
    if not chosen:
        st.update(ok=False, step="probe", error="aucune ressource candidate ne repond 200")
        write_status(st)
        raise RuntimeError("aucune ressource RTE candidate ne repond: " + json.dumps({k: v for k, v in st.items() if k.startswith("probe ")})[:300])
    out = []
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=30), end)
        try:
            j = rte_get(tok, chosen, cur, nxt)
            out += parse_points(j)
        except Exception as e:
            print("tranche %s..%s KO (%s), on continue" % (cur.date(), nxt.date(), e), file=sys.stderr)
        cur = nxt
    seen = {}
    for t, p in out:
        seen[t] = p
    pts = [[t, seen[t]] for t in sorted(seen)]
    ts = [p[0] for p in pts]
    gran = min((b - a for a, b in zip(ts, ts[1:])), default=None)
    st.update(ok=True, step="api", resource=chosen, points=len(pts), granularity_s=gran)
    write_status(st)
    return pts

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
