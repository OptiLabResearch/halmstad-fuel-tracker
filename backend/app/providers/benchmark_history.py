"""Stdlib-only collectors for free Swedish/EU historical fuel benchmarks and macro series.

Sources (zero extra dependencies, $0/month, strict HTTPS allowlist):
  - fuel-prices.eu D1 panel (`fp-d1-eu-weekly-panel.csv.gz`): CC BY 4.0, EU Weekly Oil Bulletin
    (Swedish Energy Agency weighted consumer avg, incl. taxes, SEK/L, 2005+)
  - fuel-prices.eu D1 pretax (`fp-d1-eu-weekly-pretax-real.csv.gz`): CC BY 4.0, net-of-tax & tax wedge
  - OKQ8 Företag (`prishistorik-foretag_*.xlsx`): daily B2B list prices incl. & excl. 25% VAT (2007+)
  - datasets/oil-prices (`brent-daily.csv`): daily Brent crude spot price (USD/bbl)
  - Frankfurter + Riksbanken SWEA API: daily USD/SEK exchange rate
"""
from __future__ import annotations

import csv
import gzip
import io
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from ..db import Database
from ..models import utcnow_iso
from ..net import OutboundPolicyError, safe_error_label, validate_outbound_url

logger = logging.getLogger("fuel_tracker.benchmarks")

D1_PANEL_URL = "https://www.fuel-prices.eu/research/data/d1-eu-weekly-bulletin/fp-d1-eu-weekly-panel.csv.gz"
D1_PRETAX_URL = "https://www.fuel-prices.eu/research/data/d1-eu-weekly-bulletin/fp-d1-eu-weekly-pretax-real.csv.gz"
OKQ8_PAGE_URL = "https://www.okq8.se/foretag/priser/"
BRENT_CSV_URL = "https://raw.githubusercontent.com/datasets/oil-prices/main/data/brent-daily.csv"
FRANKFURTER_BASE = "https://api.frankfurter.dev/v1"
RIKSBANK_LATEST_USD_SEK = "https://api.riksbank.se/swea/v1/Observations/Latest/SEKUSDPMI"

APPROVED_BENCHMARK_HOSTS = {
    "www.fuel-prices.eu",
    "fuel-prices.eu",
    "www.okq8.se",
    "opti.okq8.se",
    "raw.githubusercontent.com",
    "api.frankfurter.app",
    "api.frankfurter.dev",
    "api.riksbank.se",
}

USER_AGENT = "TankKoll/1.1 (self-hosted fuel price tracker)"
XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID_ATTR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _col_to_idx(ref: str) -> int:
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return 0
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _excel_serial_to_iso(val: str) -> str | None:
    try:
        d = float(val)
        if 30000 < d < 70000:
            return (datetime(1899, 12, 30) + timedelta(days=d)).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        pass
    s = str(val or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    return None


def _parse_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(str(val).strip().replace(",", "."))
        if f != f:  # NaN
            return None
        return f
    except (TypeError, ValueError):
        return None


def _is_valid_hist_price(fuel_type: str, price: float) -> bool:
    if fuel_type == "adblue":
        return 2.0 <= price <= 30.0
    if fuel_type == "e85":
        return 5.0 <= price <= 30.0
    if fuel_type == "hvo100":
        return 8.0 <= price <= 50.0
    return 5.0 <= price <= 45.0


def parse_d1_panel_csv_gz(payload: bytes, fetched_at: str | None = None) -> list[dict[str, Any]]:
    """Parse fuel-prices.eu D1 gzipped CSV and extract Sweden (SE) weekly rows in SEK/L."""
    now = fetched_at or utcnow_iso()
    rows: list[dict[str, Any]] = []
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as gz:
        text = gz.read().decode("utf-8", errors="replace")
    reader = csv.DictReader(line for line in text.splitlines() if line and not line.startswith("#"))
    for r in reader:
        if (r.get("country_code") or "").strip().upper() != "SE":
            continue
        obs_date = (r.get("week") or "").strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", obs_date):
            continue
        fx = _parse_float(r.get("eur_rate"))
        for col, fuel_key in (("euro95_local_l", "bensin_95"), ("diesel_local_l", "diesel")):
            val = _parse_float(r.get(col))
            if val is None or not _is_valid_hist_price(fuel_key, val):
                continue
            rows.append({
                "source": "eu_wob_d1",
                "series_kind": "national_weighted_avg",
                "fuel_type": fuel_key,
                "obs_date": obs_date,
                "price_sek": round(val, 3),
                "price_excl_vat_sek": None,
                "tax_share_pct": None,
                "currency_orig": "EUR->SEK",
                "fx_rate_to_sek": round(fx, 4) if fx else None,
                "is_anomaly": 0,
                "fetched_at": now,
            })
    return rows


def parse_d1_pretax_csv_gz(
    payload: bytes, fx_map: dict[str, float] | None = None
) -> list[dict[str, Any]]:
    """Parse D1 pretax/tax-wedge gzipped CSV and extract SE tax share & excl-VAT prices."""
    updates: list[dict[str, Any]] = []
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as gz:
        text = gz.read().decode("utf-8", errors="replace")
    reader = csv.DictReader(line for line in text.splitlines() if line and not line.startswith("#"))
    for r in reader:
        if (r.get("country_code") or "").strip().upper() != "SE":
            continue
        obs_date = (r.get("week") or "").strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", obs_date):
            continue
        fx = (fx_map or {}).get(obs_date)
        for pretax_col, tax_pct_col, fuel_key in (
            ("euro95_pretax_eur_l", "euro95_tax_share_pct", "bensin_95"),
            ("diesel_pretax_eur_l", "diesel_tax_share_pct", "diesel"),
        ):
            pretax_eur = _parse_float(r.get(pretax_col))
            tax_pct = _parse_float(r.get(tax_pct_col))
            if pretax_eur is None and tax_pct is None:
                continue
            pretax_sek = round(pretax_eur * fx, 3) if (pretax_eur is not None and fx) else None
            updates.append({
                "source": "eu_wob_d1",
                "fuel_type": fuel_key,
                "obs_date": obs_date,
                "price_excl_vat_sek": pretax_sek,
                "tax_share_pct": round(tax_pct, 2) if tax_pct is not None else None,
            })
    return updates


def discover_okq8_xlsx_url(html: str) -> str | None:
    """Find the latest date-stamped OKQ8 passenger/business price history .xlsx link (exclude q8truck/gas)."""
    matches = re.findall(
        r'href=["\'](https?://opti\.okq8\.se/[^"\']*prishistorik-foretag_\d{4}-\d{2}-\d{2}\.xlsx)["\']',
        html,
        flags=re.I,
    )
    if not matches:
        matches = re.findall(
            r'href=["\']([^"\']*prishistorik-foretag_\d{4}-\d{2}-\d{2}\.xlsx)["\']',
            html,
            flags=re.I,
        )
    if not matches:
        return None
    matches.sort(reverse=True)
    url = matches[0]
    if url.startswith("/"):
        url = f"https://www.okq8.se{url}"
    return url


def _detect_okq8_columns(header: list[str]) -> dict[str, tuple[int, int | None]]:
    """Map canonical fuel keys to (gross_col_idx, net_col_idx_or_None) from an OKQ8 header row."""
    result: dict[str, tuple[int, int | None]] = {}

    def _find_gross(patterns: tuple[str, ...], exclude: tuple[str, ...] = ()) -> int | None:
        for i, raw in enumerate(header):
            hl = (raw or "").strip().lower()
            if not hl or hl.startswith("netto") or "+/-" in hl:
                continue
            if any(ex in hl for ex in exclude):
                continue
            if any(p in hl for p in patterns):
                return i
        return None

    def _find_net(gross_idx: int) -> int | None:
        if gross_idx + 1 < len(header):
            nxt = (header[gross_idx + 1] or "").strip().lower()
            if nxt.startswith("netto"):
                return gross_idx + 1
        return None

    specs = (
        ("bensin_95", ("bensin 95",), ("bio",)),
        ("bensin_98", ("bensin 98",), ()),
        ("diesel", ("diesel",), ("extra", "bio", "hvo", "rme", "truck")),
        ("diesel_plus", ("diesel extra",), ()),
        ("hvo100", ("neste my", "diesel bio hvo", "hvo 100", "hvo100"), ()),
        ("e85", ("etanol", "e85"), ()),
        ("adblue", ("adblue",), ()),
    )
    for fuel_key, pats, excl in specs:
        gi = _find_gross(pats, excl)
        if gi is not None:
            result[fuel_key] = (gi, _find_net(gi))
    return result


def parse_okq8_xlsx(
    payload: bytes,
    *,
    years: set[str] | None = None,
    fetched_at: str | None = None,
) -> list[dict[str, Any]]:
    """Parse OKQ8 Företag .xlsx using stdlib zipfile + ElementTree (zero extra deps)."""
    now = fetched_at or utcnow_iso()
    out: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        sst: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            sst_root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in sst_root.findall("m:si", XLSX_NS):
                sst.append("".join(t.text or "" for t in si.findall(".//m:t", XLSX_NS)))

        wb_root = ET.fromstring(z.read("xl/workbook.xml"))
        rels_root = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rel_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels_root if "Id" in el.attrib}

        for sheet_el in wb_root.findall(".//m:sheet", XLSX_NS):
            sname = (sheet_el.attrib.get("name") or "").strip()
            if not sname.isdigit():
                continue
            if years is not None and sname not in years:
                continue
            rid = sheet_el.attrib.get(RID_ATTR, "")
            target = rel_map.get(rid, "")
            if not target:
                continue
            if not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
            if target not in z.namelist():
                continue

            root = ET.fromstring(z.read(target))
            parsed_rows: list[list[str]] = []
            for row_el in root.findall(".//m:sheetData/m:row", XLSX_NS):
                cells: dict[int, str] = {}
                for c in row_el.findall("m:c", XLSX_NS):
                    idx = _col_to_idx(c.attrib.get("r", "A1"))
                    t = c.attrib.get("t", "")
                    v_el = c.find("m:v", XLSX_NS)
                    if t == "s" and v_el is not None and v_el.text is not None:
                        si_idx = int(v_el.text)
                        cells[idx] = sst[si_idx] if 0 <= si_idx < len(sst) else ""
                    elif v_el is not None and v_el.text is not None:
                        cells[idx] = v_el.text
                if cells:
                    mx = max(cells)
                    parsed_rows.append([cells.get(k, "") for k in range(mx + 1)])

            if not parsed_rows:
                continue
            header_idx = next(
                (i for i, r in enumerate(parsed_rows[:8]) if any("datum" in str(x).lower() for x in r)),
                None,
            )
            if header_idx is None:
                continue
            col_map = _detect_okq8_columns(parsed_rows[header_idx])
            if not col_map:
                continue

            for r in parsed_rows[header_idx + 1 :]:
                obs_date = _excel_serial_to_iso(r[0]) if r else None
                if not obs_date or not obs_date.startswith(f"{sname}-"):
                    continue
                for fuel_key, (gi, ni) in col_map.items():
                    if gi >= len(r):
                        continue
                    gross = _parse_float(r[gi])
                    if gross is None or not _is_valid_hist_price(fuel_key, gross):
                        continue
                    net = _parse_float(r[ni]) if (ni is not None and ni < len(r)) else None
                    if net is not None and (net <= 0 or net > gross):
                        net = None
                    out.append({
                        "source": "okq8_b2b",
                        "series_kind": "b2b_list",
                        "fuel_type": fuel_key,
                        "obs_date": obs_date,
                        "price_sek": round(gross, 3),
                        "price_excl_vat_sek": round(net, 3) if net is not None else None,
                        "tax_share_pct": None,
                        "currency_orig": "SEK",
                        "fx_rate_to_sek": None,
                        "is_anomaly": 0,
                        "fetched_at": now,
                    })
    return out


def parse_brent_csv(text: str, since_date: str = "2005-01-01", fetched_at: str | None = None) -> list[dict[str, Any]]:
    now = fetched_at or utcnow_iso()
    rows: list[dict[str, Any]] = []
    reader = csv.DictReader(text.splitlines())
    for r in reader:
        obs_date = (r.get("Date") or "").strip()
        if not obs_date or obs_date < since_date:
            continue
        val = _parse_float(r.get("Price"))
        if val is None or val <= 0 or val > 300:
            continue
        rows.append({
            "series": "brent_usd",
            "obs_date": obs_date,
            "value": round(val, 2),
            "source": "eia_oil_prices",
            "fetched_at": now,
        })
    return rows


def flag_transient_okq8_anomalies(db: Database) -> int:
    """Detect and flag single-source transient OKQ8 typos (e.g. 2007-08-12 +2.35 kr/l spike).

    Rule: a single-day step >= 1.50 kr/l (or >= 12%) that reverses by >= 70% within 10 days
    AND is not echoed (>= 0.80 kr/l same direction) in eu_wob_d1 is marked is_anomaly=1.
    """
    flagged: list[tuple[int, str, str, str]] = []
    wob_by_fuel: dict[str, list[tuple[str, float]]] = {}
    for fk in ("bensin_95", "diesel"):
        wob_by_fuel[fk] = [(r["obs_date"], r["price_sek"]) for r in db.get_benchmark_series(fk, source="eu_wob_d1")]

    def _wob_confirmed(fk: str, obs_date: str, direction: float) -> bool:
        pts = wob_by_fuel.get(fk)
        if not pts:
            return False
        dt = date.fromisoformat(obs_date)
        before = [p for d, p in pts if (dt - timedelta(days=14)).isoformat() <= d <= obs_date]
        during = [p for d, p in pts if obs_date <= d <= (dt + timedelta(days=10)).isoformat()]
        if not before or not during:
            return False
        delta = during[-1] - before[0]
        return (delta * direction) > 0 and abs(delta) >= 0.80

    for fk in ("bensin_95", "bensin_98", "diesel", "e85", "hvo100"):
        pts = db.get_benchmark_series(fk, source="okq8_b2b", include_anomalies=True)
        if len(pts) < 12:
            continue
        i = 1
        while i < len(pts) - 1:
            prev_p = pts[i - 1]["price_sek"]
            cur_p = pts[i]["price_sek"]
            step = cur_p - prev_p
            if abs(step) >= 1.50 and abs(step) / prev_p >= 0.12:
                cur_dt = date.fromisoformat(pts[i]["obs_date"])
                # look up to 10 days ahead for reversal
                revert_idx = None
                for j in range(i + 1, min(i + 12, len(pts))):
                    jd = date.fromisoformat(pts[j]["obs_date"])
                    if (jd - cur_dt).days > 10:
                        break
                    rev = pts[j]["price_sek"] - cur_p
                    if (rev * step) < 0 and abs(rev) >= 0.70 * abs(step):
                        revert_idx = j
                        break
                if revert_idx is not None and not _wob_confirmed(fk, pts[i]["obs_date"], step):
                    for k in range(i, revert_idx):
                        flagged.append((1, "okq8_b2b", fk, pts[k]["obs_date"]))
                    i = revert_idx + 1
                    continue
            i += 1

    if flagged:
        db.set_benchmark_anomalies(flagged)
    return len(flagged)


async def _get_bytes_bounded(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    strict_urls: bool = True,
) -> httpx.Response:
    if strict_urls:
        validate_outbound_url(url, require_https=True, allow_hosts=APPROVED_BENCHMARK_HOSTS)
    req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    resp = await client.get(url, headers=req_headers, follow_redirects=True)
    if strict_urls:
        validate_outbound_url(str(resp.url), require_https=True, allow_hosts=APPROVED_BENCHMARK_HOSTS)
    if len(resp.content) > max_bytes:
        raise OutboundPolicyError(f"Response exceeds {max_bytes} byte limit.")
    return resp


async def sync_eu_wob_d1(
    db: Database,
    client: httpx.AsyncClient | None = None,
    *,
    force: bool = False,
    strict_urls: bool = True,
) -> dict[str, Any]:
    """Fetch EU Weekly Oil Bulletin Sweden panel + pretax tax wedge from fuel-prices.eu D1."""
    source = "eu_wob_d1"
    state_list = db.get_benchmark_sync_state(source)
    prev_lm = state_list[0]["etag_or_lastmod"] if state_list else None
    has_rows = db.get_benchmark_row_count(source) > 0

    async def _run(http: httpx.AsyncClient) -> dict[str, Any]:
        try:
            hdrs = {}
            if prev_lm and has_rows and not force:
                hdrs["If-Modified-Since"] = prev_lm
            resp = await _get_bytes_bounded(http, D1_PANEL_URL, max_bytes=5_000_000, headers=hdrs, strict_urls=strict_urls)
            if resp.status_code == 304:
                db.upsert_benchmark_sync_state(source, resolved_url=D1_PANEL_URL, ok=True, error=None)
                return {"source": source, "ok": True, "skipped": "not_modified", "rows": 0}
            if resp.status_code != 200:
                err = f"http_{resp.status_code}"
                db.upsert_benchmark_sync_state(source, resolved_url=D1_PANEL_URL, ok=False, error=err)
                return {"source": source, "ok": False, "error": err}

            rows = parse_d1_panel_csv_gz(resp.content)
            count = db.upsert_benchmark_rows(rows)
            fx_map = {r["obs_date"]: r["fx_rate_to_sek"] for r in rows if r["fx_rate_to_sek"]}

            # Enrich with pretax / tax wedge (non-fatal if companion file temporarily fails)
            tax_updated = 0
            try:
                pt_resp = await _get_bytes_bounded(http, D1_PRETAX_URL, max_bytes=8_000_000, strict_urls=strict_urls)
                if pt_resp.status_code == 200:
                    pt_rows = parse_d1_pretax_csv_gz(pt_resp.content, fx_map=fx_map)
                    tax_updated = db.update_benchmark_tax_fields(pt_rows)
            except Exception as exc:
                logger.warning("D1 pretax enrichment skipped: %s", safe_error_label(exc))

            lm = resp.headers.get("last-modified") or resp.headers.get("etag")
            latest = db.get_benchmark_latest_date(source)
            total = db.get_benchmark_row_count(source)
            db.upsert_benchmark_sync_state(
                source,
                resolved_url=D1_PANEL_URL,
                etag_or_lastmod=lm,
                latest_obs_date=latest,
                row_count=total,
                ok=True,
                error=None,
            )
            return {
                "source": source,
                "ok": True,
                "rows": count,
                "tax_updated": tax_updated,
                "latest_obs_date": latest,
                "total_rows": total,
            }
        except Exception as exc:
            err = safe_error_label(exc)
            db.upsert_benchmark_sync_state(source, resolved_url=D1_PANEL_URL, ok=False, error=err)
            return {"source": source, "ok": False, "error": err}

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=30.0) as local:
        return await _run(local)


async def sync_okq8_b2b(
    db: Database,
    client: httpx.AsyncClient | None = None,
    *,
    force: bool = False,
    strict_urls: bool = True,
) -> dict[str, Any]:
    """Discover and parse OKQ8 business list price history .xlsx (full backfill once, current+prev yr thereafter)."""
    source = "okq8_b2b"
    state_list = db.get_benchmark_sync_state(source)
    prev_url = state_list[0]["resolved_url"] if state_list else None
    prev_lm = state_list[0]["etag_or_lastmod"] if state_list else None
    has_rows = db.get_benchmark_row_count(source) > 0

    async def _run(http: httpx.AsyncClient) -> dict[str, Any]:
        try:
            page_resp = await _get_bytes_bounded(http, OKQ8_PAGE_URL, max_bytes=1_500_000, strict_urls=strict_urls)
            if page_resp.status_code != 200:
                err = f"page_http_{page_resp.status_code}"
                db.upsert_benchmark_sync_state(source, ok=False, error=err)
                return {"source": source, "ok": False, "error": err}
            xlsx_url = discover_okq8_xlsx_url(page_resp.text)
            if not xlsx_url:
                err = "xlsx_link_not_found"
                db.upsert_benchmark_sync_state(source, ok=False, error=err)
                return {"source": source, "ok": False, "error": err}

            hdrs = {}
            if prev_url == xlsx_url and prev_lm and has_rows and not force:
                hdrs["If-Modified-Since"] = prev_lm
            xlsx_resp = await _get_bytes_bounded(http, xlsx_url, max_bytes=10_000_000, headers=hdrs, strict_urls=strict_urls)
            if xlsx_resp.status_code == 304:
                db.upsert_benchmark_sync_state(source, resolved_url=xlsx_url, ok=True, error=None)
                return {"source": source, "ok": True, "skipped": "not_modified", "rows": 0}
            if xlsx_resp.status_code != 200:
                err = f"xlsx_http_{xlsx_resp.status_code}"
                db.upsert_benchmark_sync_state(source, resolved_url=xlsx_url, ok=False, error=err)
                return {"source": source, "ok": False, "error": err}

            cur_year = datetime.now(timezone.utc).year
            years = None if (not has_rows or force) else {str(cur_year), str(cur_year - 1)}
            rows = parse_okq8_xlsx(xlsx_resp.content, years=years)
            if not rows:
                err = "xlsx_parse_empty"
                db.upsert_benchmark_sync_state(source, resolved_url=xlsx_url, ok=False, error=err)
                return {"source": source, "ok": False, "error": err}

            count = db.upsert_benchmark_rows(rows)
            anomalies_flagged = flag_transient_okq8_anomalies(db)
            lm = xlsx_resp.headers.get("last-modified") or xlsx_resp.headers.get("etag")
            latest = db.get_benchmark_latest_date(source)
            total = db.get_benchmark_row_count(source)
            db.upsert_benchmark_sync_state(
                source,
                resolved_url=xlsx_url,
                etag_or_lastmod=lm,
                latest_obs_date=latest,
                row_count=total,
                ok=True,
                error=None,
            )
            return {
                "source": source,
                "ok": True,
                "rows": count,
                "anomalies_flagged": anomalies_flagged,
                "latest_obs_date": latest,
                "total_rows": total,
            }
        except Exception as exc:
            err = safe_error_label(exc)
            db.upsert_benchmark_sync_state(source, ok=False, error=err)
            return {"source": source, "ok": False, "error": err}

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=40.0) as local:
        return await _run(local)


async def sync_macro_context(
    db: Database,
    client: httpx.AsyncClient | None = None,
    *,
    force: bool = False,
    strict_urls: bool = True,
) -> dict[str, Any]:
    """Fetch daily Brent crude (USD/bbl) and USD/SEK FX rate for event/anomaly context."""
    now = utcnow_iso()
    res: dict[str, Any] = {"source": "macro_context", "ok": True, "brent_rows": 0, "fx_rows": 0, "errors": []}

    async def _run(http: httpx.AsyncClient) -> dict[str, Any]:
        # 1. Brent crude daily
        try:
            b_state = db.get_benchmark_sync_state("brent_usd")
            b_lm = b_state[0]["etag_or_lastmod"] if b_state else None
            hdrs = {"If-Modified-Since": b_lm} if (b_lm and not force) else {}
            r = await _get_bytes_bounded(http, BRENT_CSV_URL, max_bytes=2_000_000, headers=hdrs, strict_urls=strict_urls)
            if r.status_code == 200:
                rows = parse_brent_csv(r.text, since_date="2005-01-01", fetched_at=now)
                res["brent_rows"] = db.upsert_macro_rows(rows)
                latest = rows[-1]["obs_date"] if rows else None
                db.upsert_benchmark_sync_state(
                    "brent_usd",
                    resolved_url=BRENT_CSV_URL,
                    etag_or_lastmod=r.headers.get("last-modified") or r.headers.get("etag"),
                    latest_obs_date=latest,
                    row_count=len(rows),
                    ok=True,
                )
            elif r.status_code != 304:
                err = f"brent_http_{r.status_code}"
                res["errors"].append(err)
                db.upsert_benchmark_sync_state("brent_usd", ok=False, error=err)
        except Exception as exc:
            err = f"brent_{safe_error_label(exc)}"
            res["errors"].append(err)
            db.upsert_benchmark_sync_state("brent_usd", ok=False, error=err)

        # 2. USD/SEK historical range (Frankfurter) + latest spot (Riksbanken)
        try:
            existing_fx = db.get_macro_series("usd_sek")
            today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            start_str = "2005-01-01" if (not existing_fx or force) else (
                (date.fromisoformat(existing_fx[-1]["obs_date"]) - timedelta(days=10)).isoformat()
            )
            fx_rows: list[dict[str, Any]] = []
            # Chunk in 5-year spans only for initial backfill so responses stay small
            cur_s = date.fromisoformat(start_str)
            end_d = date.fromisoformat(today_str)
            while cur_s <= end_d:
                cur_e = min(end_d, date(cur_s.year + 4, 12, 31))
                url = f"{FRANKFURTER_BASE}/{cur_s.isoformat()}..{cur_e.isoformat()}?from=USD&to=SEK"
                r = await _get_bytes_bounded(http, url, max_bytes=2_000_000, strict_urls=strict_urls)
                if r.status_code == 200:
                    data = r.json()
                    for dt_str, mp in (data.get("rates") or {}).items():
                        val = _parse_float(mp.get("SEK"))
                        if val is not None and 4.0 < val < 20.0:
                            fx_rows.append({
                                "series": "usd_sek",
                                "obs_date": dt_str,
                                "value": round(val, 4),
                                "source": "frankfurter_ecb",
                                "fetched_at": now,
                            })
                cur_s = cur_e + timedelta(days=1)

            # Overlay official Riksbanken latest observation
            try:
                rb = await _get_bytes_bounded(http, RIKSBANK_LATEST_USD_SEK, max_bytes=64_000, strict_urls=strict_urls)
                if rb.status_code == 200:
                    rb_d = rb.json()
                    dt_str = str(rb_d.get("date") or "")
                    val = _parse_float(rb_d.get("value"))
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", dt_str) and val and 4.0 < val < 20.0:
                        fx_rows.append({
                            "series": "usd_sek",
                            "obs_date": dt_str,
                            "value": round(val, 4),
                            "source": "riksbanken_swea",
                            "fetched_at": now,
                        })
            except Exception as exc:
                logger.warning("Riksbanken latest USD/SEK failed: %s", safe_error_label(exc))

            if fx_rows:
                res["fx_rows"] = db.upsert_macro_rows(fx_rows)
                latest_fx = max(r["obs_date"] for r in fx_rows)
                all_fx = db.get_macro_series("usd_sek")
                db.upsert_benchmark_sync_state(
                    "usd_sek",
                    resolved_url=FRANKFURTER_BASE,
                    latest_obs_date=latest_fx,
                    row_count=len(all_fx),
                    ok=True,
                )
        except Exception as exc:
            err = f"fx_{safe_error_label(exc)}"
            res["errors"].append(err)
            db.upsert_benchmark_sync_state("usd_sek", ok=False, error=err)

        res["ok"] = len(res["errors"]) == 0
        return res

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=30.0) as local:
        return await _run(local)
