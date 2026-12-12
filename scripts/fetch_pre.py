import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # fallback si zoneinfo indisponible
    PARIS = timezone(timedelta(hours=1))

OUT = os.getenv("OUT", "data/pre_fr.json")
STATUS_OUT = os.getenv("STATUS_OUT", "data/source_status.json")
ENTSOE_TOKEN = os.getenv("ENTSOE_TOKEN", "").strip()  # strip : un copier-coller avec retour a la ligne casserait la requete (HTTP 400/401)

# --- Source PRE : ENTSO-E Transparency Platform, documentType A85 (Imbalance Prices, item 17.1.G),
# processType A16 (Realized), zone France : controlArea_Domain=10YFR-RTE------C (BZ/CA/MBA, sert pour A85) puis
# bidding zone 10YFR-RTE------C en secours. periodStart/periodEnd en UTC yyyyMMddHHmm, fenetre
# maxi 1 an par requete. La reponse est du XML (parfois zippe) : Balancing_MarketDocument avec
# TimeSeries/Period/Point (position + imbalance_Price.amount, resolution PT15M/PT30M/PT60M),
# ou l'ancien schema GL_MarketDocument (price.amount). Licence CC BY 4.0 avec attribution.
# Token : variable d'environnement ENTSOE_TOKEN (a demander a transparency@entsoe.eu).

API = "https://web-api.tp.entsoe.eu/api"
DOC_TYPE = "A85"
PROCESS_TYPE = "A16"
CONTROL_AREA = os.getenv("PRE_CONTROL_AREA", "10YFR-RTE------C")  # pour la France, 10YFR-RTE------C sert AUSSI de control area pour A85 (BZ/CA/MBA)
BIDDING_ZONE = os.getenv("PRE_BIDDING_ZONE", "10YFR-RTE------C")
PRE_RECENT_DAYS = int(os.getenv("PRE_RECENT_DAYS", "60"))          # fenetre recente re-telechargee (valeurs provisoires -> finales)
PRE_BACKFILL_START = os.getenv("PRE_BACKFILL_START", "2025-01-01")  # borne arriere du backfill (ISP 15 min depuis le 01/01/2025)
PRE_BACKFILL_CHUNK = int(os.getenv("PRE_BACKFILL_CHUNK_DAYS", "180"))
MAX_RANGE_DAYS = 360  # ENTSO-E refuse une fenetre > 1 an par requete


def write_status(pre_st):
    """Publie le diagnostic PRE dans source_status.json SANS ecraser les cles existantes
    (ex le statut TB ecrit par fetch_tb.py) : on fusionne sous la cle "pre"."""
    try:
        os.makedirs(os.path.dirname(STATUS_OUT), exist_ok=True)
        st = {}
        if os.path.exists(STATUS_OUT):
            try:
                with open(STATUS_OUT, encoding="utf-8") as f:
                    old = json.load(f)
                if isinstance(old, dict):
                    st = old
            except Exception:
                st = {}
        pre_st["at"] = datetime.now(PARIS).isoformat()
        st["pre"] = pre_st
        with open(STATUS_OUT, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception as e:
        print(f"ecriture du statut KO: {e}", file=sys.stderr)


def scrub(url):
    """Ne jamais logger le token : on le masque dans les URLs affichees."""
    return url.replace(ENTSOE_TOKEN, "***") if ENTSOE_TOKEN else url


def ack_reason(body):
    """ENTSO-E repond parfois par un acquittement XML avec <Reason><text>... : on l'extrait."""
    m = re.search(r"<text>([^<]+)</text>", body or "")
    return m.group(1) if m else ""


def http_get(url, retries=5, extra_headers=None):
    """GET avec retry + backoff sur 429 et 5xx (stdlib uniquement). Sur 4xx, le corps brut
    (acquittement ENTSO-E avec la raison) est lu et remonte dans l'erreur pour le log CI."""
    last = None
    for attempt in range(retries):
        try:
            hdrs = {"User-Agent": "Mozilla/5.0"}
            if extra_headers:
                hdrs.update(extra_headers)
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                wait = min(60, 15 * (attempt + 1))
                try:
                    wait = min(60, int(e.headers.get("Retry-After") or wait))
                except Exception:
                    pass
                print(f"HTTP {e.code} sur {scrub(url)[:80]}, retry dans {wait}s ({attempt + 1}/{retries})", file=sys.stderr)
                time.sleep(wait)
                continue
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            snippet = re.sub(r"\s+", " ", body)[:600]
            reason = ack_reason(body)
            raise RuntimeError(f"HTTP {e.code} sur {scrub(url)[:90]}" +
                               (f" (ack: {reason})" if reason else "") +
                               (f" body={scrub(snippet)}" if snippet else ""))
    raise RuntimeError(f"echec apres {retries} tentatives: {scrub(url)[:80]} (derniere erreur: {last})")


def maybe_unzip(data):
    """A85 arrive parfois zippe (PK) : on concatene tous les XML contenus."""
    if data[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            return b"\n".join(z.read(n) for n in z.namelist() if n.lower().endswith(".xml"))
        except Exception as e:
            raise RuntimeError(f"zip A85 illisible: {e}")
    return data


def lname(tag):
    return tag.rsplit("}", 1)[-1]


def child(elem, name):
    for c in elem:
        if lname(c.tag) == name:
            return c
    return None


def child_text(elem, name):
    c = child(elem, name)
    return c.text.strip() if c is not None and c.text else None


def descendants(elem, name):
    return [e for e in elem.iter() if lname(e.tag) == name]


def parse_duration(res):
    """PT15M / PT30M / PT60M / PT1H -> secondes."""
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", res or "")
    if not m:
        return 900
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + s or 900


def parse_utc(text):
    """'2021-10-28T22:00Z' (ou avec offset/fraction) -> epoch UTC en secondes."""
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def parse_a85(xml_bytes):
    """Parse un payload A85 : un ou plusieurs documents XML (Balancing_MarketDocument ou
    GL_MarketDocument, namespace indifferent ; le zip A85 contient un XML par document).
    Retourne {"pre": {ts: prix}, "up": {...}, "down": {...}, "series": n, "doc_status": str|None}.
    Chaque Point -> pre ; si la categorie du point (A05 = defaut -> hausse, A04 = excedent -> baisse)
    ou le businessType de la serie l'identifie, le point alimente aussi up/down."""
    out = {"pre": {}, "up": {}, "down": {}, "series": 0, "doc_status": None}
    text = xml_bytes.decode("utf-8", "replace")
    parts = [p for p in re.split(r"(?=<\?xml)", text) if p.strip()]
    if not parts:
        parts = [text]
    for part in parts:
        _parse_a85_doc(part.encode("utf-8"), out)
    return out


def _parse_a85_doc(xml_bytes, out):
    try:
        root = ET.fromstring(xml_bytes)
    except Exception as e:
        raise RuntimeError(f"XML A85 illisible: {e}")
    # Acquittement "No matching data found" -> document vide mais valide
    reasons = [r for r in descendants(root, "Reason")]
    if root is not None and lname(root.tag) == "Acknowledgement_MarketDocument" or any(
            (r.text or "").lower().find("no matching data") >= 0 for r in reasons):
        return out
    ds_elem = child(root, "docStatus")
    if ds_elem is not None:
        out["doc_status"] = child_text(ds_elem, "value") or (ds_elem.text or "").strip() or None
    for ts in descendants(root, "TimeSeries"):
        out["series"] += 1
        bt = (child_text(ts, "businessType") or "").upper()
        series_dir = None
        if "17.1.G" in bt or bt in ("A19",):
            series_dir = None  # prix de reglement standard (FR : prix unique)
        if "17.1.H" in bt:
            series_dir = "down"
        for period in [c for c in ts if lname(c.tag) == "Period"]:
            ti = child(period, "timeInterval")
            start = child_text(ti, "start") if ti is not None else None
            if not start:
                continue
            t0 = parse_utc(start)
            step = parse_duration(child_text(period, "resolution"))
            for pt in [c for c in period if lname(c.tag) == "Point"]:
                pos = child_text(pt, "position")
                amount = child_text(pt, "imbalance_Price.amount") or child_text(pt, "price.amount")
                if pos is None or amount is None:
                    continue
                try:
                    price = float(amount.replace(",", "."))
                except ValueError:
                    continue
                ts_epoch = t0 + (int(pos) - 1) * step
                if ts_epoch not in out["pre"]:
                    out["pre"][ts_epoch] = price
                cat = (child_text(pt, "imbalance_Price.category") or "").upper()
                direction = series_dir
                if cat == "A05":
                    direction = "up"
                elif cat == "A04":
                    direction = "down"
                if direction == "up" and ts_epoch not in out["up"]:
                    out["up"][ts_epoch] = price
                elif direction == "down" and ts_epoch not in out["down"]:
                    out["down"][ts_epoch] = price
    return out


def fetch_range(start_utc, end_utc):
    """Une fenetre UTC [start, end[ sur A85. Variantes essayees en sequence jusqu'a obtenir
    des points : control area puis bidding zone, sans puis avec processType=A16 (selon les
    comptes ENTSO-E, processType peut etre refuse avec A85 -> HTTP 400). Retourne le dict de
    parse_a85 (vide si aucune donnee)."""
    base = {
        "documentType": DOC_TYPE,
        "periodStart": start_utc.strftime("%Y%m%d%H%M"),
        "periodEnd": end_utc.strftime("%Y%m%d%H%M"),
    }
    # Variantes essayees en sequence : domaine (controlArea, biddingZone, in_Domain),
    # avec/sans processType=A16, token en query param ou en header SECURITY_TOKEN.
    variants = [
        ({"controlArea_Domain": CONTROL_AREA}, {}),
        ({"controlArea_Domain": CONTROL_AREA, "processType": PROCESS_TYPE}, {}),
        ({"biddingZone_Domain": BIDDING_ZONE}, {}),
        ({"in_Domain": CONTROL_AREA}, {}),
        ({"controlArea_Domain": CONTROL_AREA}, {"SECURITY_TOKEN": ENTSOE_TOKEN}),
        ({"controlArea_Domain": CONTROL_AREA, "processType": PROCESS_TYPE}, {"SECURITY_TOKEN": ENTSOE_TOKEN}),
    ]
    last_err = None
    empty = {"pre": {}, "up": {}, "down": {}, "series": 0, "domain": CONTROL_AREA}
    for extra, hdrs in variants:
        q = dict(base)
        q.update(extra)
        if hdrs:
            url = API + "?" + urllib.parse.urlencode(q)  # token uniquement en header
        else:
            q["securityToken"] = ENTSOE_TOKEN
            url = API + "?" + urllib.parse.urlencode(q)
        tag = ",".join(extra.keys()) + ("|header" if hdrs else "|query")
        try:
            data = maybe_unzip(http_get(url, extra_headers=hdrs or None))
            parsed = parse_a85(data)
            parsed["domain"] = extra.get("controlArea_Domain") or extra.get("biddingZone_Domain") or extra.get("in_Domain")
            if parsed["pre"]:
                print(f"PRE variante {tag} : OK, {len(parsed['pre'])} pts", file=sys.stderr)
                return parsed
            empty = parsed
            print(f"PRE variante {tag} : 200 mais 0 point (series={parsed['series']})", file=sys.stderr)
        except Exception as e:
            last_err = e
            msg = str(e)
            print(f"PRE variante {tag} : {msg[:300]}", file=sys.stderr)
            if "HTTP 400" in msg or "HTTP 401" in msg or "HTTP 403" in msg:
                continue  # variante suivante (mauvaise combinaison de parametres ou token)
            raise
    if last_err is not None:
        raise last_err
    return empty


def fetch_pre(old_pre, old_up, old_down, backfill_to):
    """Fusion sans perte, meme pattern que fetch_tb.py :
    - re-telecharge la fenetre recente (revisions provisoires -> finales) ;
    - backfill progressif par chunk vers PRE_BACKFILL_START, curseur pre_backfill_to.
    Ne renvoie jamais un bloc vide si l'ancien existe (no-empty-overwrite)."""
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)  # pas de periodEnd dans le futur (sinon HTTP 400 possible)
    pre = {int(t): float(p) for t, p in old_pre}
    up = {int(t): float(p) for t, p in old_up}
    down = {int(t): float(p) for t, p in old_down}
    added = 0
    recent = fetch_range(end - timedelta(days=PRE_RECENT_DAYS), end)
    for t, p in recent["pre"].items():
        if t not in pre:
            added += 1
        pre[t] = p
    for t, p in recent.get("up", {}).items():
        up[t] = p
    for t, p in recent.get("down", {}).items():
        down[t] = p
    new_bf = backfill_to
    floor = date.fromisoformat(PRE_BACKFILL_START)
    if pre:
        oldest = datetime.fromtimestamp(min(pre), timezone.utc).date()
        cursor = date.fromisoformat(backfill_to) if backfill_to else oldest
        chunk_end = min(cursor, oldest)
        chunk_start = max(chunk_end - timedelta(days=min(PRE_BACKFILL_CHUNK, MAX_RANGE_DAYS)), floor)
        if chunk_start < chunk_end:
            time.sleep(3)  # politesse cote ENTSO-E
            from datetime import time as _t
            chunk = fetch_range(datetime.combine(chunk_start, _t.min, tzinfo=timezone.utc),
                                datetime.combine(chunk_end, _t.min, tzinfo=timezone.utc))
            for t, p in chunk["pre"].items():
                if t not in pre:
                    added += 1
                pre[t] = p
            for t, p in chunk.get("up", {}).items():
                up[t] = p
            for t, p in chunk.get("down", {}).items():
                down[t] = p
            print(f"PRE backfill : chunk {chunk_start} -> {chunk_end} ({len(chunk['pre'])} pts)")
            new_bf = chunk_start.isoformat()
    return ([[t, pre[t]] for t in sorted(pre)],
            [[t, up[t]] for t in sorted(up)],
            [[t, down[t]] for t in sorted(down)],
            new_bf, added, recent)


def read_old():
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
            return (old.get("pre") or [], old.get("pre_up") or [], old.get("pre_down") or [],
                    old.get("cae") or {"k": [], "solde": []}, old.get("pre_backfill_to"))
        except Exception as e:
            print(f"lecture de l'ancien {OUT} impossible ({e}), on repart de zero", file=sys.stderr)
    return [], [], [], {"k": [], "solde": []}, None


def main():
    old_pre, old_up, old_down, old_cae, old_bf = read_old()
    if not ENTSOE_TOKEN:
        write_status({"ok": False, "skipped": True,
                      "reason": "ENTSOE_TOKEN absent (secret GitHub a renseigner) : aucune collecte, donnees conservees",
                      "points": len(old_pre)})
        if not os.path.exists(OUT):  # squelette pour que la page ait un fichier a lire
            os.makedirs(os.path.dirname(OUT), exist_ok=True)
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump({"zone": "FR", "generated_at": datetime.now(PARIS).isoformat(),
                           "pre": [], "pre_up": [], "pre_down": [],
                           "cae": {"k": [], "solde": []}, "pre_backfill_to": None}, f, ensure_ascii=False)
        print("PRE: ENTSOE_TOKEN absent, run ignore (donnees conservees)", file=sys.stderr)
        return
    pre, up, down, bf, added, recent = old_pre, old_up, old_down, old_bf, 0, {"pre": {}}
    try:
        pre, up, down, bf, added, recent = fetch_pre(old_pre, old_up, old_down, old_bf)
        if not pre and old_pre:
            print("PRE: reponse vide, on garde l'ancien bloc (no-empty-overwrite)", file=sys.stderr)
            pre, up, down, bf = old_pre, old_up, old_down, old_bf
    except Exception as e:
        print(f"PRE ENTSO-E KO, on garde l'ancien bloc: {e}", file=sys.stderr)
        write_status({"ok": False, "error": str(e)[:300], "points": len(old_pre)})
        pre, up, down, bf = old_pre, old_up, old_down, old_bf
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"zone": "FR", "generated_at": datetime.now(PARIS).isoformat(),
                   "pre": pre, "pre_up": up, "pre_down": down, "cae": old_cae,
                   "pre_backfill_to": bf}, f, ensure_ascii=False)
    write_status({"ok": True, "source": "ENTSO-E Transparency Platform documentType=A85 processType=A16 (17.1.G), controlArea_Domain="
                  + CONTROL_AREA + " (secours biddingZone_Domain=" + BIDDING_ZONE + ")",
                  "points": len(pre), "added": added, "backfill_to": bf,
                  "recent_days": PRE_RECENT_DAYS, "doc_status": recent.get("doc_status"),
                  "domain": recent.get("domain"), "series": recent.get("series"),
                  "licence": "CC BY 4.0, attribution ENTSO-E Transparency Platform"})
    print(f"OK: {len(pre)} pts PRE (up={len(up)}, down={len(down)}, backfill_to={bf}, +{added}) -> {OUT}")


if __name__ == "__main__":
    main()
