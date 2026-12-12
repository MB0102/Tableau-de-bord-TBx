"""Tests unitaires de scripts/fetch_pre.py (stdlib uniquement) :
   - parsing ENTSO-E A85 (XML) sur echantillon (schema 451-6 Balancing_MarketDocument
     et ancien schema GL_MarketDocument, PT15M et PT30M) ;
   - reponse zippee et acquittement "No matching data found" ;
   - merge/backfill sans perte + curseur, et no-empty-overwrite.
   Lancer : python3 scripts/test_fetch_pre.py
"""
import io
import os
import sys
import zipfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_pre as fp

ECHANTILLON_451_6 = """<?xml version="1.0" encoding="UTF-8"?>
<Balancing_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-6:balancingdocument:4:4">
  <mRID>exemple</mRID><revisionNumber>1</revisionNumber><type>A85</type>
  <process.processType>A16</process.processType>
  <docStatus><value>A01</value></docStatus>
  <area_Domain.mRID codingScheme="A01">10YFR-RTE——W</area_Domain.mRID>
  <period.timeInterval><start>2025-01-01T23:00Z</start><end>2025-01-02T23:00Z</end></period.timeInterval>
  <TimeSeries>
    <mRID>1</mRID><businessType>A19</businessType><curveType>A03</curveType>
    <Period>
      <timeInterval><start>2025-01-01T23:00Z</start><end>2025-01-02T00:00Z</end></timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><imbalance_Price.amount>36.36</imbalance_Price.amount><imbalance_Price.category>A05</imbalance_Price.category></Point>
      <Point><position>2</position><imbalance_Price.amount>-12.50</imbalance_Price.amount><imbalance_Price.category>A04</imbalance_Price.category></Point>
      <Point><position>3</position><imbalance_Price.amount>64.64</imbalance_Price.amount></Point>
      <Point><position>4</position><imbalance_Price.amount>0</imbalance_Price.amount></Point>
    </Period>
  </TimeSeries>
</Balancing_MarketDocument>
"""

ECHANTILLON_GL_30M = """<?xml version="1.0" encoding="UTF-8"?>
<GL_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-5:glmarketdocument:4:0">
  <mRID>exemple2</mRID><type>A85</type>
  <TimeSeries>
    <mRID>1</mRID><businessType>A19</businessType>
    <inBiddingZone_Domain.mRID codingScheme="A01">10YFR-RTE——C</inBiddingZone_Domain.mRID>
    <Period>
      <timeInterval><start>2024-12-31T23:00:00Z</start><end>2025-01-01T23:00:00Z</end></timeInterval>
      <resolution>PT30M</resolution>
      <Point><position>1</position><price.amount>10.5</price.amount></Point>
      <Point><position>2</position><price.amount>20.25</price.amount></Point>
    </Period>
  </TimeSeries>
</GL_MarketDocument>
"""

ACK_NO_DATA = """<?xml version="1.0" encoding="UTF-8"?>
<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-5:acknowledgementdocument:7:0">
  <mRID>ack</mRID><type>A59</type>
  <Reason><code>999</code><text>No matching data found</text></Reason>
</Acknowledgement_MarketDocument>
"""


def test_parse_451_6_15min():
    r = fp.parse_a85(ECHANTILLON_451_6.encode())
    t0 = int(datetime(2025, 1, 1, 23, 0, tzinfo=timezone.utc).timestamp())
    assert r["series"] == 1, r
    assert r["doc_status"] == "A01", r
    assert len(r["pre"]) == 4, r
    assert r["pre"][t0] == 36.36 and r["pre"][t0 + 900] == -12.50 and r["pre"][t0 + 1800] == 64.64
    assert r["up"].get(t0) == 36.36, r["up"]       # A05 = defaut -> composante hausse
    assert r["down"].get(t0 + 900) == -12.50, r["down"]  # A04 = excedent -> baisse
    assert t0 + 2700 not in r["up"] and t0 + 2700 not in r["down"]
    print("ok parse 451-6 PT15M (ts UTC, prix, categories)")


def test_parse_gl_30min():
    r = fp.parse_a85(ECHANTILLON_GL_30M.encode())
    t0 = int(datetime(2024, 12, 31, 23, 0, tzinfo=timezone.utc).timestamp())
    assert len(r["pre"]) == 2 and r["pre"][t0] == 10.5 and r["pre"][t0 + 1800] == 20.25, r
    print("ok parse ancien schema GL PT30M (price.amount)")


def test_ack_no_data():
    r = fp.parse_a85(ACK_NO_DATA.encode())
    assert r["pre"] == {} and r["series"] == 0, r
    print("ok acquittement 'No matching data found' -> vide")


def test_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a85-1.xml", ECHANTILLON_451_6)
        z.writestr("a85-2.xml", ECHANTILLON_GL_30M)
    data = fp.maybe_unzip(buf.getvalue())
    r = fp.parse_a85(data)
    assert len(r["pre"]) == 6, r  # 4 + 2 points, ts distincts
    assert fp.maybe_unzip(b"<x/>") == b"<x/>"
    print("ok reponse zippee (plusieurs XML)")


def test_duration_utc():
    assert fp.parse_duration("PT15M") == 900 and fp.parse_duration("PT30M") == 1800
    assert fp.parse_duration("PT60M") == 3600 and fp.parse_duration("PT1H") == 3600
    assert fp.parse_utc("2025-01-01T23:00Z") == int(datetime(2025, 1, 1, 23, tzinfo=timezone.utc).timestamp())
    assert fp.parse_utc("2025-01-01T23:00:00+00:00") == fp.parse_utc("2025-01-01T23:00Z")
    print("ok parse_duration / parse_utc")


def test_merge_backfill_sans_perte():
    def ts(y, m, d):
        return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())
    old = [[ts(2025, 6, 1), 1.0], [ts(2025, 6, 2), 2.0], [ts(2025, 6, 3), 3.0]]
    old_bf = "2025-06-04"
    appels = []

    def fake_range(start, end):
        appels.append((start, end))
        if start.year >= 2026:  # fenetre recente : 1 point nouveau
            return {"pre": {ts(2026, 12, 10): 4.0}, "up": {}, "down": {}}
        # chunk backfill 2025-01-01 -> 2025-06-01 : 2 points historiques
        return {"pre": {ts(2025, 2, 1): 0.5, ts(2025, 4, 1): 1.5}, "up": {}, "down": {}}

    orig = fp.fetch_range
    fp.fetch_range = fake_range
    try:
        pre, up, down, bf, added, _ = fp.fetch_pre(old, [], [], old_bf)
    finally:
        fp.fetch_range = orig
    got = [t for t, _ in pre]
    attendu = [ts(2025, 2, 1), ts(2025, 4, 1), ts(2025, 6, 1), ts(2025, 6, 2), ts(2025, 6, 3), ts(2026, 12, 10)]
    assert got == attendu, got  # aucun point perdu, nouveaux ajoutes, tri chronologique
    assert bf == "2025-01-01", bf                       # curseur recule jusqu'a la borne
    assert len(appels) == 2, appels                      # 1 fenetre recente + 1 chunk backfill
    print(f"ok merge/backfill sans perte (6 pts, curseur -> {bf}, {len(appels)} requetes)")


def test_no_empty_overwrite():
    old = [[1000, 1.0], [2000, 2.0]]

    def fake_range(start, end):
        return {"pre": {}, "up": {}, "down": {}}

    orig = fp.fetch_range
    fp.fetch_range = fake_range
    try:
        pre, up, down, bf, added, _ = fp.fetch_pre(old, [], [], None)
    finally:
        fp.fetch_range = orig
    assert [t for t, _ in pre] == [1000, 2000], pre  # fetch vide : l'ancien est conserve
    print("ok no-empty-overwrite (fetch vide -> ancien conserve)")


def test_fetch_range_variantes():
    # 1er appel (controlArea sans processType) -> HTTP 400 ; variante suivante (avec A16) -> donnees
    from datetime import datetime, timezone as tz
    calls = []
    orig = fp.http_get

    def fake(url, retries=5, extra_headers=None):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("HTTP 400 sur https://web-api.tp.entsoe.eu/api (ack: Invalid combination of parameters) body=<Acknowledgement_MarketDocument>")
        return ECHANTILLON_451_6.encode()

    fp.http_get = fake
    try:
        r = fp.fetch_range(datetime(2025, 1, 1, tzinfo=tz.utc), datetime(2025, 1, 2, tzinfo=tz.utc))
    finally:
        fp.http_get = orig
    assert len(r["pre"]) == 4 and len(calls) == 2, (r, calls)
    assert "processType" not in calls[0] and "processType=A16" in calls[1], calls
    assert "controlArea_Domain" in calls[0], calls[0]
    print("ok fetch_range : variante processType=A16 repliquee apres HTTP 400")


def test_eic_ascii():
    # Les EIC ENTSO-E font 16 caracteres ASCII : un tiret em-dash (——) provoque un HTTP 400
    for code in (fp.CONTROL_AREA, fp.BIDDING_ZONE):
        assert len(code) == 16 and code.isascii() and "—" not in code, code
    assert fp.CONTROL_AREA == "10YFR-RTE------C" and fp.BIDDING_ZONE == "10YFR-RTE------C"  # FR : le meme code EIC couvre BZ/CA et la requete A85
    print("ok codes EIC ASCII 16 caracteres (control area + bidding zone)")


def test_ack_reason_et_scrub():
    assert "No matching data found" in fp.ack_reason("<Reason><code>999</code><text>No matching data found</text></Reason>")
    fp.ENTSOE_TOKEN = "SECRET123"
    try:
        assert "SECRET123" not in fp.scrub("https://x?securityToken=SECRET123&documentType=A85")
    finally:
        fp.ENTSOE_TOKEN = ""
    print("ok ack_reason + scrub (le token n'est jamais logue)")


def main():
    test_parse_451_6_15min()
    test_parse_gl_30min()
    test_ack_no_data()
    test_zip()
    test_duration_utc()
    test_merge_backfill_sans_perte()
    test_no_empty_overwrite()
    test_fetch_range_variantes()
    test_ack_reason_et_scrub()
    test_eic_ascii()
    print("TOUS LES TESTS PASSENT")


if __name__ == "__main__":
    main()
