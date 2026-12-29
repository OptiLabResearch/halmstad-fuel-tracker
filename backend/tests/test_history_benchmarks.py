from __future__ import annotations

import gzip
import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.history_analytics import (
    build_annotated_events,
    compute_monthly_seasonality,
    compute_period_changes,
    compute_weekday_stats,
    detect_anomalies,
)
from app.main import create_app
from app.providers.benchmark_history import (
    discover_okq8_xlsx_url,
    flag_transient_okq8_anomalies,
    parse_brent_csv,
    parse_d1_panel_csv_gz,
    parse_d1_pretax_csv_gz,
    parse_okq8_xlsx,
)


def _make_d1_gz(csv_text: str) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(csv_text.encode("utf-8"))
    return buf.getvalue()


def _make_minimal_okq8_xlsx() -> bytes:
    """Build a minimal valid OOXML .xlsx with a single 2026 sheet for testing."""
    buf = io.BytesIO()
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="2026" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '</Relationships>'
    )
    strings = ["Datum", "Bensin 95-oktan", "Nettopris 95-oktan", "Diesel ", "Nettopris Diesel", "Neste MY HVO 100", "Etanol"]
    sst = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    # 2026-12-01 serial = 46357, 2026-11-30 = 46356
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1">'
        '<c r="A1" t="s"><v>0</v></c>'
        '<c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>'
        '<c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c>'
        '<c r="F1" t="s"><v>5</v></c><c r="G1" t="s"><v>6</v></c>'
        '</row>'
        '<row r="2">'
        '<c r="A2"><v>46356</v></c><c r="B2"><v>15.24</v></c><c r="C2"><v>12.19</v></c>'
        '<c r="D2"><v>20.64</v></c><c r="E2"><v>16.51</v></c><c r="F2"><v>32.49</v></c><c r="G2"><v>14.94</v></c>'
        '</row>'
        '<row r="3">'
        '<c r="A3"><v>46357</v></c><c r="B3"><v>18.24</v></c><c r="C3"><v>14.59</v></c>'
        '<c r="D3"><v>23.64</v></c><c r="E3"><v>18.91</v></c><c r="F3"><v>32.49</v></c><c r="G3"><v>15.54</v></c>'
        '</row>'
        '</sheetData></worksheet>'
    )
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def test_parse_d1_panel_and_pretax():
    panel_csv = (
        "# comment line\n"
        "country_code,country_name,week,in_eu,euro95_eur_l,diesel_eur_l,currency,eur_rate,eur_rate_date,euro95_local_l,diesel_local_l\n"
        "DE,Germany,2026-12-21,True,1.70,1.60,EUR,1,2026-12-21,1.70,1.60\n"
        "SE,Sweden,2026-12-21,True,1.622,1.998,SEK,11.2465,2026-12-21,18.245,22.466\n"
    )
    rows = parse_d1_panel_csv_gz(_make_d1_gz(panel_csv))
    assert len(rows) == 2
    by_f = {r["fuel_type"]: r for r in rows}
    assert by_f["bensin_95"]["price_sek"] == 18.245
    assert by_f["diesel"]["price_sek"] == 22.466
    assert by_f["bensin_95"]["series_kind"] == "national_weighted_avg"

    pretax_csv = (
        "country_code,week,euro95_pretax_eur_l,diesel_pretax_eur_l,euro95_tax_share_pct,diesel_tax_share_pct\n"
        "SE,2026-12-21,0.872,1.246,46.3,37.6\n"
    )
    pt = parse_d1_pretax_csv_gz(_make_d1_gz(pretax_csv), fx_map={"2026-12-21": 11.2465})
    assert len(pt) == 2
    b95_pt = next(x for x in pt if x["fuel_type"] == "bensin_95")
    assert b95_pt["tax_share_pct"] == 46.3
    assert b95_pt["price_excl_vat_sek"] == round(0.872 * 11.2465, 3)


def test_discover_and_parse_okq8_xlsx():
    html = (
        '<a href="https://opti.okq8.se/siteassets/pdf/foretag/priser/prishistorik-foretag_q8truck-2026-12-28.xlsx">Truck</a>'
        '<a href="https://opti.okq8.se/siteassets/pdf/foretag/priser/prishistorik-foretag_2026-12-28.xlsx">Business</a>'
    )
    assert discover_okq8_xlsx_url(html) == (
        "https://opti.okq8.se/siteassets/pdf/foretag/priser/prishistorik-foretag_2026-12-28.xlsx"
    )
    rows = parse_okq8_xlsx(_make_minimal_okq8_xlsx(), years={"2026"})
    assert len(rows) == 8  # 2 days * 4 fuels
    dec1_95 = next(r for r in rows if r["obs_date"] == "2026-12-01" and r["fuel_type"] == "bensin_95")
    assert dec1_95["price_sek"] == 18.24
    assert dec1_95["price_excl_vat_sek"] == 14.59
    assert dec1_95["series_kind"] == "b2b_list"


def test_sync_state_error_without_row_count(tmp_path: Path):
    db = Database(tmp_path / "s.db")
    db.upsert_benchmark_sync_state("usd_sek", ok=False, error="timeout")
    st = db.get_benchmark_sync_state("usd_sek")[0]
    assert st["row_count"] == 0
    assert st["last_error"] == "timeout"


def test_flag_transient_okq8_typo(tmp_path: Path):
    db = Database(tmp_path / "t.db")
    base = date(2007, 8, 1)
    ok_rows = []
    for i in range(25):
        d = (base + timedelta(days=i)).isoformat()
        # Simulate 2007-08-12 transient +2.35 kr/l typo reverting on 08-19
        p = 13.89 if 11 <= i < 18 else 11.54
        ok_rows.append({
            "source": "okq8_b2b",
            "series_kind": "b2b_list",
            "fuel_type": "bensin_95",
            "obs_date": d,
            "price_sek": p,
            "price_excl_vat_sek": None,
            "tax_share_pct": None,
            "currency_orig": "SEK",
            "fx_rate_to_sek": None,
            "is_anomaly": 0,
            "fetched_at": "2026-12-29T00:00:00Z",
        })
    db.upsert_benchmark_rows(ok_rows)
    wob_rows = [
        {
            "source": "eu_wob_d1",
            "series_kind": "national_weighted_avg",
            "fuel_type": "bensin_95",
            "obs_date": d,
            "price_sek": 11.40,
            "price_excl_vat_sek": None,
            "tax_share_pct": None,
            "currency_orig": "EUR->SEK",
            "fx_rate_to_sek": 9.3,
            "is_anomaly": 0,
            "fetched_at": "2026-12-29T00:00:00Z",
        }
        for d in ("2007-08-06", "2007-08-13", "2007-08-20")
    ]
    db.upsert_benchmark_rows(wob_rows)

    flagged = flag_transient_okq8_anomalies(db)
    assert flagged == 7
    clean = db.get_benchmark_series("bensin_95", source="okq8_b2b")
    assert all(r["price_sek"] == 11.54 for r in clean)


def test_parse_brent_csv():
    txt = "Date,Price\n2004-12-31,40.0\n2026-12-21,91.50\n2026-12-22,93.05\n"
    rows = parse_brent_csv(txt, since_date="2005-01-01")
    assert len(rows) == 2
    assert rows[-1]["value"] == 93.05


def test_anomalies_events_and_macro_context():
    pts = [{"obs_date": (date(2026, 11, 20) + timedelta(days=i)).isoformat(), "price_sek": 15.24 if i < 11 else 18.24} for i in range(25)]
    an = detect_anomalies(pts)
    assert len(an) == 1
    assert an[0]["date"] == "2026-12-01"
    assert an[0]["delta_sek"] == 3.0

    brent = [{"obs_date": "2026-11-24", "value": 80.0}, {"obs_date": "2026-12-15", "value": 88.0}]
    fx = [{"obs_date": "2026-11-24", "value": 10.0}, {"obs_date": "2026-12-15", "value": 10.5}]
    curated = [{
        "id": "test-tax",
        "date": "2026-12-01",
        "end_date": None,
        "category": "swedish_policy",
        "severity": "major",
        "fuels": ["bensin_95"],
        "title": "CO2 cut ends",
        "summary": "Tax snap-back.",
        "confidence": "documented_cause",
        "drivers": [],
        "sources": [],
    }]
    res = build_annotated_events(
        fuel_type="bensin_95",
        range_key="1y",
        since_date="2026-01-01",
        ref_points=pts,
        brent_series=brent,
        fx_series=fx,
        curated=curated,
    )
    assert res["curated_count"] == 1
    assert res["anomaly_count"] == 0
    assert res["events"][0]["brent_change"]["pct"] == 10.0
    assert res["events"][0]["usd_sek_change"]["pct"] == 5.0


def test_weekday_seasonality_and_periods():
    # 10 complete weeks where Wednesday is 0.04 kr/l cheaper than Mon
    start = date(2026, 1, 5)  # Monday
    pts = []
    for i in range(70):
        d = start + timedelta(days=i)
        p = 18.00 - (0.04 if d.weekday() == 2 else 0.0)
        pts.append({"obs_date": d.isoformat(), "price_sek": p})
    ws = compute_weekday_stats(pts, source_name="okq8_b2b", tank_size_l=60.0, period_days=365)
    assert ws["available"] is True
    assert ws["cheapest"]["short"] == "Wed"
    assert ws["practical_impact"] == "weak"
    assert ws["max_spread_sek"] == 0.04

    # Period changes
    pc = compute_period_changes(pts, "okq8_b2b")
    assert any(r["key"] == "30d" for r in pc)

    # 4 full years with June higher than Jan
    s_pts = []
    for yr in range(2022, 2026):
        for mo in range(1, 13):
            bump = 1.0 if mo == 6 else (-0.5 if mo == 1 else 0.0)
            s_pts.append({"obs_date": f"{yr}-{mo:02d}-15", "price_sek": 17.0 + bump})
    se = compute_monthly_seasonality(s_pts, source_name="eu_wob_d1")
    assert se["available"] is True
    assert se["peak_month"]["label"] == "Jun"
    assert se["trough_month"]["label"] == "Jan"


def test_history_dashboard_endpoint(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(settings)
    client = TestClient(app)
    r = client.get("/api/history/dashboard?fuel=bensin_95&range=1y&weekday_period=3y")
    assert r.status_code == 200
    data = r.json()
    assert set(data["series"].keys()) == {"okq8_b2b", "eu_wob_d1", "local_pump", "fill_ups"}
    assert "events" in data and "timing" in data and "sources" in data
