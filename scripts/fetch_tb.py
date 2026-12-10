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
# Recette verifiee en 2026-12 (scraper Aghicha/Epex_scraper) : Continuous n'accepte PAS sub_modality
# (la page repond "no data"), il faut product=15 ; les valeurs sont dans .js-table-values table,
# les heures dans .js-table-times ul li, et les lignes 15 min ont la classe lvl-2. Ne PAS envoyer
# X-Requested-With ni Sec-Fetch, ne PAS ouvrir de session cookie, et envoyer Referer + UA Chrome :
# sinon EPEX renvoie une coquille JS de 475 Ko sans tableau. Verifier aussi le h2 (date rendue).
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9",
      "Referer": EPEX_MR}
ID_SCRAPE_DAYS = intID_SCRAPE_DAYS = int(os.getenv("ID_SCRAPE_DAYS", "3"))


def http_get(url, retries=5):
    """GET HTML en navigation simple (requests si dispo, sinon urllib), retry 429/5xx,
    cloudscraper en secours sur 403/503."""
    try:
        import requests
    except ImportError:
        requests = None
    try:
        import cloudscraper
    except ImportError:
        cloudscraper = None
    last = None
    for attempt in range(retries):
        code, text, hdrs = 0, "", {}
        try:
            if requests is not None:
                r = requests.get(url, headers=UA, timeout=60)
                code, text, hdrs = r.status_code, r.text, dict(r.headers)
            else:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=60) as r:
                    code, text, hdrs = r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
        except urllib.error.HTTPError as e:
            code, hdrs, last = e.code, dict(e.headers or {}), e
        except Exception as e:
            code, last = 0, e
        if code in (200, 202):
            return code, text, hdrs
        if code == 429 or code >= 500:
            wait = min(60, int(hdrs.get("Retry-After") or 15))
            print("HTTP %s sur %s, retry dans %ss" % (code, url[:90], wait), file=sys.stderr)
            time.sleep(wait)
            continue
        if code in (403, 503) and cloudscraper is not None:
            try:
                sc = cloudscraper.create_scraper()
                r = sc.get(url, headers=UA, timeout=60)
                if r.status_code == 200:
                    return 200, r.text, dict(r.headers)
                code, last = r.status_code, RuntimeError("cloudscraper HTTP %s" % r.status_code)
            except Exception as e2:
                last = e2
        err = RuntimeError("HTTP %s sur %s" % (code, url[:110]))
        err.code = code
        raise err
    raise RuntimeError("echec apres %s tentatives: %s (%s)" % (retries, url[:110], last))


def epex_urls(day):
    """URLs market-results pour un jour de livraison FR, 15 min (Continuous M7 d'abord, IDA en secours)."""
    base = EPEX_MR + "?data_mode=table&market_area=FR&delivery_date=" + day
    return [
        (base + "&modality=Continuous&product=15", "cont15"),
        (base + "&modality=Auction&sub_modality=Intraday&auction=IDA1&product=15", "ida1"),
        (base + "&modality=Auction&sub_modality=Intraday&auction=IDA2&product=15", "ida2"),
        (base + "&modality=Auction&sub_modality=Intraday&auction=IDA3&product=15", "ida3"),
    ]


def parse_epex_page(html, day, product=15):
    """Extrait [(ts, prix)] d'une page market-results EPEX. Retourne (None, motif) si inutilisable."""
    from bs4 import BeautifulSoup
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")
    h2 = soup.find("h2")
    if h2 is not None:
        m = re.search(r"(\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*$", " ".join(h2.get_text(" ", strip=True).split()))
        if m:
            try:
                page_day = datetime.strptime(m.group(1), "%d %B %Y").date().isoformat()
                if page_day != day:
                    return None, "page_date %s != %s" % (page_day, day)
            except ValueError:
                pass
    times = [" ".join(li.get_text(" ", strip=True).split()) for li in soup.select(".js-table-times ul li")]
    table = soup.select_one(".js-table-values table") or soup.select_one("table.table-01")
    if table is None:
        return None, "no_table"
    tbody = table.find("tbody")
    if tbody is None:
        return None, "no_tbody"
    rows = [tr for tr in tbody.find_all("tr", recursive=False) if tr.find_all("td")]
    if not rows:
        return None, "no_rows"
    ncols = len(rows[0].find_all("td"))
    price_idx = None
    thead = table.find("thead")
    if thead:
        fallback = None
        for tr in thead.find_all("tr"):
            ths = tr.find_all("th")
            texts = [" ".join(th.get_text(" ", strip=True).split()) for th in ths]
            pi = next((i for i, t in enumerate(texts) if "price" in t.lower()), None)
            if pi is not None:
                if len(ths) == ncols:
                    price_idx = pi
                    break
                if fallback is None:
                    fallback = pi
        if price_idx is None:
            price_idx = fallback
    if price_idx is None:
        return None, "no_price_col"
    has_levels = any({"lvl-1", "lvl-2"} & set(r.get("class", [])) for r in rows)
    out = []
    for i, tr in enumerate(rows):
        if has_levels:
            cls = set(tr.get("class", []))
            res = 15 if "lvl-2" in cls else (30 if "lvl-1" in cls else 60)
            if res != product:
                continue
        cells = tr.find_all("td")
        if price_idx >= len(cells):
            continue
        label = times[i] if i < len(times) else ""
        m = re.search(r"(\d{1,2}):(\d{2})", label)
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
        else:
            m2 = re.match(r"\s*(\d{1,2})\b", label)
            if not m2:
                continue
            h, mi = int(m2.group(1)) % 24, 0
        raw = " ".join(cells[price_idx].get_text(" ", strip=True).split())
        s = raw.replace(",", "").replace("\xa0", "").replace(" ", "")
        try:
            price = float(s)
        except ValueError:
            continue
        d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=PARIS).replace(hour=h, minute=mi)
        out.append((int(d.timestamp()), price))
    return out, "ok(%d)" % len(out)


def fetch_id_epex(old_id):
    """Scrape les Market Results EPEX (Continuous FR product=15, fallback IDA1/2/3) sur
    ID_SCRAPE_DAYS jours glissants, fusionne avec l'historique, retourne la liste fusionnee.
    Les jours deja complets (>= 90 points) ne sont pas re-fetched (limite anti rate-limit EPEX/WAF)."""
    st = {"source": "epexspot.com market-results FR product=15 (Continuous M7, fallback IDA1/2/3)", "days": ID_SCRAPE_DAYS}
    pts = {}
    for t, p in (old_id or []):
        pts[int(t)] = float(p)
    day_counts = {}
    for t in pts:
        d = datetime.fromtimestamp(t, PARIS).date().isoformat()
        day_counts[d] = day_counts.get(d, 0) + 1
    end = datetime.now(PARIS).date()
    per_day = {}
    skipped = []
    added = 0
    for k in range(ID_SCRAPE_DAYS):
        day = (end - timedelta(days=k)).isoformat()
        have = day_counts.get(day, 0)
        if have >= 90:
            per_day[day] = "deja complet (%d pts)" % have
            skipped.append(day)
            continue
        n = 0
        err = None
        for url, kind in epex_urls(day):
            got = None
            for attempt in range(4):
                try:
                    code, html, hdrs = http_get(url)
                except Exception as e:
                    err = "HTTP %s (%s)" % (getattr(e, "code", "?"), kind)
                    time.sleep(8)
                    continue
                if "cf-mitigated" in hdrs or "Just a moment" in html[:3000]:
                    err = "cloudflare"
                    st["cloudflare"] = True
                    break
                if "js-table-values" not in html and "js-table-times" not in html and "no-data" not in html:
                    err = "shell/throttle"
                    st["shell"] = st.get("shell", 0) + 1
                    if "sample_html" not in st:
                        st["sample_html"] = html[:300]
                    time.sleep(10)
                    continue
                pts_day, why = parse_epex_page(html, day, 15)
                if pts_day is None:
                    err = why
                    time.sleep(3)
                    continue
                got = 0
                for ts, price in pts_day:
                    if ts not in pts:
                        pts[ts] = price
                        added += 1
                        got += 1
                err = None
                break
            if got is not None:
                if kind.startswith("cont"):
                    n = got
                elif n == 0:
                    n = got
                if n > 0 and kind.startswith("cont"):
                    break
            time.sleep(5)
        per_day[day] = n if n > 0 else (err if err else 0)
    out = [[t, pts[t]] for t in sorted(pts)]
    st.update(ok=True, points=len(out), added=added, per_day=per_day, skipped=skipped)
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
