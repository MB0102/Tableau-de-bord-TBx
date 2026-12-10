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
# --- Source intraday : scraping des pages publiques "Market Results" d'EPEX SPOT ---
# L'API RTE Wholesale Market v3 n'expose qu'une ressource, france_power_exchanges, qui est le
# marche DAY-AHEAD J/J+1 sans parametre de plage (guide v3.0 du 25/10/2024) ; l'intraday
# trade-level officiel EPEX (M7, indices ID3) est payant. Les pages market-results d'EPEX
# publient gratuitement (usage interne) des tableaux par date de livraison : Continuous
# Intraday (M7) et encheres IDA1/2/3, zone FR.
STATUS_OUT = os.getenv("STATUS_OUT", "data/source_status.json")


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


EPEX_MR = "https://www.epexspot.com/en/market-results"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"}
ID_SCRAPE_DAYS = int(os.getenv("ID_SCRAPE_DAYS", "3"))


def http_get(url, retries=4):
    """GET HTML avec UA navigateur, retry 429/5xx, fallback cloudscraper si Cloudflare."""
    try:
        import cloudscraper
    except ImportError:
        cloudscraper = None
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
        except urllib.error.HTTPError as e:
            last = e
            hdrs = dict(e.headers or {})
            if e.code == 429 or e.code >= 500:
                wait = min(60, int(hdrs.get("Retry-After") or 15))
                print("HTTP %s sur %s, retry dans %ss" % (e.code, url[:90], wait), file=sys.stderr)
                time.sleep(wait)
                continue
            if e.code in (403, 503) and cloudscraper is not None:
                try:
                    sc = cloudscraper.create_scraper()
                    r = sc.get(url, timeout=60)
                    return r.status_code, r.text, dict(r.headers)
                except Exception as e2:
                    last = e2
            err = RuntimeError("HTTP %s sur %s" % (e.code, url[:110]))
            err.code = e.code
            raise err
    raise RuntimeError("echec apres %s tentatives: %s (%s)" % (retries, url[:110], last))


def parse_epex_table(html):
    """Extrait [(heure_txt, prix_txt)] des tableaux market-results avec une colonne price."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    tables = soup.find_all("table")
    for table in tables:
        headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        if not any("price" in h for h in headers):
            continue
        try:
            i_t = next(i for i, h in enumerate(headers) if ("start" in h or "time" in h or "delivery" in h or "hour" in h))
            i_p = next(i for i, h in enumerate(headers) if "price" in h)
        except StopIteration:
            continue
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) <= max(i_t, i_p):
                continue
            rows.append((tds[i_t].get_text(" ", strip=True), tds[i_p].get_text(" ", strip=True)))
    return rows, len(tables)


def row_ts(day, txt_t):
    m = re.search(r"(\d{1,2}):(\d{2})", txt_t)
    if not m:
        return None
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=PARIS)
    d = d.replace(hour=int(m.group(1)), minute=int(m.group(2)))
    return int(d.timestamp())


def fetch_id_epex(old_id):
    """Scrape les Market Results EPEX (Continuous Intraday FR, fallback IDA1/2/3) sur
    ID_SCRAPE_DAYS jours glissants, fusionne avec l'historique, retourne la liste fusionnee."""
    st = {"source": "epexspot.com market-results Continuous Intraday FR (fallback IDA)", "days": ID_SCRAPE_DAYS}
    pts = {}
    for t, p in (old_id or []):
        pts[int(t)] = float(p)
    end = datetime.now(PARIS).date()
    per_day = {}
    added = 0
    for k in range(ID_SCRAPE_DAYS):
        day = (end - timedelta(days=k)).isoformat()
        base = EPEX_MR + "?data_mode=table&market_area=FR&delivery_date=" + day
        urls = [(base + "&modality=Continuous&sub_modality=Intraday", "cont")]
        urls += [(base + "&modality=Auction&sub_modality=Intraday&auction=" + a, "ida") for a in ("IDA1", "IDA2", "IDA3")]
        n = 0
        err = None
        for url, kind in urls:
            try:
                code, html, hdrs = http_get(url)
                if "cf-mitigated" in hdrs or "Just a moment" in html[:3000]:
                    err = "cloudflare"
                    st["cloudflare"] = True
                    break
                rows, ntables = parse_epex_table(html)
                got = 0
                for txt_t, txt_p in rows:
                    ts = row_ts(day, txt_t)
                    if ts is None:
                        continue
                    try:
                        price = float(txt_p.replace(",", ".").replace("EUR", "").strip())
                    except ValueError:
                        continue
                    if ts not in pts:
                        pts[ts] = price
                        added += 1
                        got += 1
                if kind == "cont":
                    n = got
                    if got == 0 and "sample_html" not in st:
                        st["sample_html"] = html[:800]
                        st["tables"] = ntables
                elif n == 0:
                    n = got
                if n > 0 and kind == "cont":
                    break
            except Exception as e:
                err = "HTTP %s (%s)" % (getattr(e, "code", "?"), kind)
            time.sleep(2)
        per_day[day] = err if err else n
    out = [[t, pts[t]] for t in sorted(pts)]
    st.update(ok=True, points=len(out), added=added, per_day=per_day)
    write_status(st)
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
        new_id = fetch_id_epex(old_id)
        if new_id:
            id_ = new_id
        else:
            print("ID epex: aucun point, on garde l'ancien bloc", file=sys.stderr)
    except Exception as e:
        print(f"ID epex KO, on garde l'ancien bloc: {e}", file=sys.stderr)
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
