import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # fallback si zoneinfo indisponible
    PARIS = timezone(timedelta(hours=1))

DA_RECENT_DAYS = int(os.getenv("DA_RECENT_DAYS", "400"))          # fenetre recente re-telechargee a chaque run (revisions de prix)
DA_BACKFILL_START = os.getenv("DA_BACKFILL_START", "2015-01-01")  # borne arriere visee par le backfill progressif
DA_BACKFILL_CHUNK = int(os.getenv("DA_BACKFILL_CHUNK_DAYS", "366")) # ~1 an de backfill par run
OUT = os.getenv("OUT", "data/tb_fr.json")
STATUS_OUT = os.getenv("STATUS_OUT", "data/source_status.json")
EC = "https://api.energy-charts.info/price?bzn=FR&start={s}&end={e}"

# --- Sources ---
# Day-ahead FR : API publique energy-charts, sans authentification.
# Intraday FR : scraping des pages publiques "Market Results" d'EPEX SPOT (Continuous M7
# 15 min, fallback encheres IDA1/2/3), usage interne uniquement. Recette verifiee en 2026-12 :
# Continuous n'accepte PAS sub_modality (la page repond "no data"), il faut product=15 ; les
# valeurs sont dans .js-table-values table, les heures dans .js-table-times ul li, et les
# lignes 15 min ont la classe lvl-2. Ne PAS envoyer X-Requested-With ni Sec-Fetch, ne PAS
# reutiliser de cookie de session, et envoyer Referer + UA Chrome : sinon EPEX renvoie une
# coquille JS (WAF) sans tableau. On verifie aussi le h2 (date reellement rendue).


def write_status(st):
    """Publie un diagnostic (sans aucun secret) pour comprendre l'etat des sources."""
    try:
        os.makedirs(os.path.dirname(STATUS_OUT), exist_ok=True)
        st["at"] = datetime.now(PARIS).isoformat()
        with open(STATUS_OUT, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception as e:
        print(f"ecriture du statut KO: {e}", file=sys.stderr)


def http_json(url, retries=5):
    """GET JSON avec retry + backoff sur 429 et 5xx."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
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


def fetch_da_range(start, end):
    j = http_json(EC.format(s=start.isoformat(), e=end.isoformat()))
    return [[t, p] for t, p in zip(j["unix_seconds"], j["price"]) if p is not None]


def fetch_da(old_da, backfill_to):
    """Day-ahead FR via energy-charts, en fusion SANS plafond (fin de la troncature a 400 j) :
    - re-telecharge la fenetre recente (revisions de prix) ;
    - backfill progressif : un chunk d'environ 1 an par run en remontant vers DA_BACKFILL_START.
    Retourne (points tries, nouveau curseur backfill_to)."""
    end = datetime.now(PARIS).date() + timedelta(days=1)
    da = {t: p for t, p in old_da}
    for t, p in fetch_da_range(end - timedelta(days=DA_RECENT_DAYS), end):
        da[t] = p
    new_bf = backfill_to
    if old_da and DA_BACKFILL_START:
        oldest = datetime.fromtimestamp(min(da), timezone.utc).date()
        floor = date.fromisoformat(DA_BACKFILL_START)
        cursor = date.fromisoformat(backfill_to) if backfill_to else oldest
        chunk_end = min(cursor, oldest)
        chunk_start = max(chunk_end - timedelta(days=DA_BACKFILL_CHUNK), floor)
        if chunk_start < chunk_end:
            time.sleep(3)  # limite ~2 req/min cote energy-charts
            chunk = fetch_da_range(chunk_start, chunk_end)
            for t, p in chunk:
                da[t] = p
            print(f"DA backfill : chunk {chunk_start} -> {chunk_end} ({len(chunk)} pts)")
        new_bf = chunk_start.isoformat()
    return [[t, da[t]] for t in sorted(da)], new_bf


EPEX_MR = "https://www.epexspot.com/en/market-results"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9",
      "Referer": EPEX_MR}
ID_SCRAPE_DAYS = int(os.getenv("ID_SCRAPE_DAYS", "3"))
SHELL_BUDGET = 6   # nb max de coquilles WAF acceptees par run avant d'arreter tot
DAY_COMPLETE = 90  # un jour avec >= 90 points (sur 96) n'est plus re-fetch


def http_get(url, retries=5):
    """GET HTML en navigation simple (requests si dispo, sinon urllib), retry 429/5xx,
    cloudscraper en secours sur 403/503. Jamais de cookie de session reutilise."""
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
            wait = min(60, int(hdrs.get("Retry-After") or 15)) + random.uniform(0, 3)
            print("HTTP %s sur %s, retry dans %.0fs" % (code, url[:90], wait), file=sys.stderr)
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
    # Colonne retenue : "Price (€/MWh)" (enchères IDA) si present ; sur les pages Continuous M7,
    # EPEX nomme la colonne "Weight Avg. (€/MWh)" (moyenne ponderee des transactions du créneau),
    # puis eventuellement "Last" (dernier cours). Ordre : price > weight avg > last.
    def pick(texts):
        for key in ("price", "weight avg", "weighted avg", " avg", "last"):
            for i, t in enumerate(texts):
                if key in t.lower():
                    return i
        return None
    price_idx = None
    thead = table.find("thead")
    if thead:
        fallback = None
        for tr in thead.find_all("tr"):
            ths = tr.find_all("th")
            texts = [" ".join(th.get_text(" ", strip=True).split()) for th in ths]
            pi = pick(texts)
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
    ID_SCRAPE_DAYS jours glissants, fusionne avec l'historique (dedup par timestamp).
    Optimise pour rester sous le rate-limit/WAF d'EPEX : jours complets skippes, une seule
    requete suffit en regime permanent (Continuous du jour), budget de coquilles WAF cappe,
    pauses avec jitter entre les requetes."""
    st = {"source": "epexspot.com market-results FR product=15 (Continuous M7 = Weight Avg. (€/MWh), fallback IDA1/2/3 = Price (€/MWh))", "days": ID_SCRAPE_DAYS}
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
        if have >= DAY_COMPLETE:
            per_day[day] = "deja complet (%d pts)" % have
            skipped.append(day)
            continue
        covered = 0
        err = None
        terminal = False
        used_kind = None
        for url, kind in epex_urls(day):
            if st.get("shell", 0) >= SHELL_BUDGET:
                err = err or "budget WAF atteint, run arrete tot"
                break
            parsed = None
            for attempt in range(4):
                if st.get("shell", 0) >= SHELL_BUDGET:
                    err = "budget WAF atteint"
                    break
                try:
                    code, html, hdrs = http_get(url)
                except Exception as e:
                    err = "HTTP %s (%s)" % (getattr(e, "code", "?"), kind)
                    time.sleep(8 + random.uniform(0, 3))
                    continue
                if "cf-mitigated" in hdrs or "Just a moment" in html[:3000]:
                    err = "cloudflare"
                    st["cloudflare"] = True
                    break
                if "no-data" in html and "js-table-values" not in html and "js-table-times" not in html:
                    parsed = []  # page "no data" officielle : on arrete la journee la-dessus
                    err = None
                    terminal = True
                    break
                if "js-table-values" not in html and "js-table-times" not in html:
                    err = "shell/throttle"
                    st["shell"] = st.get("shell", 0) + 1
                    if "sample_html" not in st:
                        st["sample_html"] = html[:300]
                    time.sleep(10 + random.uniform(0, 4))
                    continue
                pts_day, why = parse_epex_page(html, day, 15)
                if pts_day is None:
                    err = why
                    time.sleep(3)
                    continue
                parsed = pts_day
                err = None
                break
            if parsed is not None:
                used_kind = kind
                for ts, price in parsed:
                    if ts not in pts:
                        pts[ts] = price
                        added += 1
                if kind.startswith("cont"):
                    covered = len(parsed)
                elif covered == 0:
                    covered = len(parsed)
                if covered > 0 and kind.startswith("cont"):
                    break  # Continuous a couvert le jour, pas besoin des IDA
            if terminal:
                break
            time.sleep(5 + random.uniform(0, 3))
        per_day[day] = (used_kind + ":" + str(covered)) if covered > 0 else (err if err else 0)
    out = [[t, pts[t]] for t in sorted(pts)]
    st.update(ok=True, points=len(out), added=added, per_day=per_day, skipped=skipped)
    write_status(st)
    return out


def read_old():
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
            return old.get("da") or [], old.get("id") or [], old.get("da_backfill_to")
        except Exception as e:
            print(f"lecture de l'ancien {OUT} impossible ({e}), on repart de zero", file=sys.stderr)
    return [], [], None


def main():
    old_da, old_id, old_bf = read_old()
    da, id_, bf = old_da, old_id, old_bf
    try:
        new_da, new_bf = fetch_da(old_da, old_bf)
        if new_da:
            da, bf = new_da, new_bf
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
        json.dump({"zone": "FR", "generated_at": datetime.now(PARIS).isoformat(), "da": da, "id": id_, "da_backfill_to": bf}, f)
    print(f"OK: {len(da)} pts DA (backfill_to={bf}), {len(id_)} pts ID -> {OUT} (genere le {datetime.now(PARIS).isoformat()})")


if __name__ == "__main__":
    main()
