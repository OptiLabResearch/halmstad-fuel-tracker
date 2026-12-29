"""Nationwide Swedish fuel price coverage engine (Option A — strict $0 extra recurring cost).

Hybrid architecture:
- Static catalog: ~3,415 Swedish stations from OpenStreetMap Overpass (ODbL), mapped locally
  to 21 counties & 290 municipalities via bundled SCB/OKFSE GeoJSON (zero commercial discovery calls).
- References: EU Weekly Oil Bulletin (CC BY 4.0) + OKQ8 B2B / bensinstation.nu chain list prices.
- Live pump prices: strictly budgeted on-demand HERE Fuel v3 `bbox` queries (1 call covers an
  entire county up to 2,500 stations) with TTL deduplication and hard daily/monthly auto-cutoff.
- Honest 6-tier price classification: reported | last_known | estimated | chain_reference |
  national_reference | unavailable.
"""
from __future__ import annotations

import json
from functools import lru_cache
import logging
import statistics
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .matcher import haversine_km, normalize_brand
from .models import FUEL_TYPES, is_price_suspect, utcnow_iso
from .net import safe_error_label, validate_outbound_url
from .sweden_geo import SwedenGeoIndex

logger = logging.getLogger("fuel_tracker.sweden")

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_HOSTS = {"overpass-api.de", "overpass.kumi.systems"}

# Exact 9 non-overlapping tiles covering 100% of Sweden (each strictly < 400 km x 400 km)
SWEDEN_HERE_TILES: list[tuple[str, float, float, float, float]] = [
    ("sw_south", 11.0, 55.3, 17.0, 58.7),
    ("se_east",  17.0, 55.3, 19.6, 58.7),
    ("mid_w",    11.0, 58.7, 17.5, 62.1),
    ("mid_e",    17.5, 58.7, 19.5, 62.1),
    ("n1_w",     12.0, 62.1, 19.0, 65.5),
    ("n1_e",     19.0, 62.1, 22.0, 65.5),
    ("n2_s_w",   13.0, 65.5, 20.5, 67.5),
    ("n2_s_e",   20.5, 65.5, 24.2, 67.5),
    ("n2_n",     16.0, 67.5, 24.2, 69.1),
]

DEFAULT_DATA_SOURCE_SETTINGS: dict[str, Any] = {
    "here_daily_limit": 25,
    "here_monthly_limit": 500,
    "google_daily_limit": 30,
    "google_monthly_limit": 800,
    "tomtom_monthly_limit": 200,
    "region_refresh_ttl_hours": 6,
    "osm_sync_interval_days": 30,
    "sweden_daily_sweep_enabled": False,  # Default OFF — protects against metered HERE charges
    "auto_fallback_on_quota": True,
    "zero_cost_mode": True,
    "estimate_min_samples": 3,
    "estimate_min_stations": 2,
    "estimate_max_age_hours": 48,
}

SWEDEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS se_regions (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    bbox_json TEXT NOT NULL,
    here_bbox_json TEXT NOT NULL,
    station_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS se_municipalities (
    code TEXT PRIMARY KEY,
    region_code TEXT NOT NULL,
    name TEXT NOT NULL,
    centroid_lat REAL NOT NULL,
    centroid_lon REAL NOT NULL,
    bbox_json TEXT NOT NULL,
    here_bbox_json TEXT NOT NULL,
    station_count INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (region_code) REFERENCES se_regions(code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_se_muni_region ON se_municipalities(region_code);

CREATE TABLE IF NOT EXISTS se_stations (
    id TEXT PRIMARY KEY,
    osm_type TEXT NOT NULL,
    osm_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    postcode TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    region_code TEXT,
    municipality_code TEXT,
    fuel_types_json TEXT NOT NULL DEFAULT '[]',
    open_24x7 INTEGER,
    opening_hours TEXT NOT NULL DEFAULT '',
    here_id TEXT,
    local_station_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_se_stations_region ON se_stations(region_code);
CREATE INDEX IF NOT EXISTS idx_se_stations_muni ON se_stations(municipality_code);
CREATE INDEX IF NOT EXISTS idx_se_stations_here ON se_stations(here_id);
CREATE INDEX IF NOT EXISTS idx_se_stations_local ON se_stations(local_station_id);

CREATE TABLE IF NOT EXISTS se_station_prices (
    se_station_id TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    price_sek REAL NOT NULL,
    price_kind TEXT NOT NULL DEFAULT 'pump',
    source_updated_at TEXT,
    fetched_at TEXT NOT NULL,
    is_suspect INTEGER NOT NULL DEFAULT 0,
    raw_fuel_code TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (se_station_id, fuel_type, provider),
    FOREIGN KEY (se_station_id) REFERENCES se_stations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_se_prices_fuel ON se_station_prices(fuel_type, is_suspect);

CREATE TABLE IF NOT EXISTS se_refresh_log (
    scope_key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    station_count INTEGER NOT NULL DEFAULT 0,
    priced_count INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS se_sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Map OSM fuel:* tags to TankKoll canonical fuel keys
_OSM_FUEL_MAP: list[tuple[str, str]] = [
    ("fuel:octane_95", "bensin_95"),
    ("fuel:e10", "bensin_95"),
    ("fuel:octane_98", "bensin_98"),
    ("fuel:diesel", "diesel"),
    ("fuel:e85", "e85"),
    ("fuel:hvo100", "hvo100"),
    ("fuel:hvo", "hvo100"),
    ("fuel:biogas", "biogas"),
    ("fuel:cng", "biogas"),
    ("fuel:adblue", "adblue"),
]

SWEDISH_FUEL_DISPLAY = ["bensin_95", "diesel", "bensin_98", "e85", "hvo100"]


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _age_hours(ts: str | None, now: datetime | None = None) -> float | None:
    dt = _parse_iso(ts)
    if not dt:
        return None
    ref = now or datetime.now(timezone.utc)
    return max(0.0, (ref - dt).total_seconds() / 3600.0)


def _format_osm_address(tags: dict[str, str]) -> str:
    street = (tags.get("addr:street") or "").strip()
    num = (tags.get("addr:housenumber") or "").strip()
    if street and num:
        return f"{street} {num}"
    return street


def _extract_osm_fuels(tags: dict[str, str]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for tag, fkey in _OSM_FUEL_MAP:
        val = (tags.get(tag) or "").strip().lower()
        if val in ("yes", "1", "true") and fkey not in seen:
            found.append(fkey)
            seen.add(fkey)
    return found


def parse_overpass_elements(elements: list[dict[str, Any]], geo: SwedenGeoIndex) -> list[dict[str, Any]]:
    """Normalize raw Overpass API `out center tags;` elements into se_stations rows."""
    now = utcnow_iso()
    rows: list[dict[str, Any]] = []
    for el in elements:
        etype = el.get("type")
        eid = el.get("id")
        if etype not in ("node", "way", "relation") or eid is None:
            continue
        if etype == "node":
            lat, lon = el.get("lat"), el.get("lon")
        else:
            center = el.get("center") or {}
            lat, lon = center.get("lat"), center.get("lon")
        if lat is None or lon is None:
            continue
        lat_f, lon_f = float(lat), float(lon)
        if not (55.0 <= lat_f <= 69.5 and 10.5 <= lon_f <= 24.5):
            continue
        tags = el.get("tags") or {}
        raw_name = (tags.get("name") or "").strip()
        raw_brand = (tags.get("brand") or tags.get("operator") or "").strip()
        brand = normalize_brand(raw_brand, raw_name)
        name = raw_name or brand or "Bensinstation"
        reg_code, muni_code = geo.locate(lat_f, lon_f)
        oh = (tags.get("opening_hours") or "").strip()
        open_24 = 1 if oh == "24/7" else (0 if oh else None)
        rows.append({
            "id": f"osm:{etype}:{eid}",
            "osm_type": etype,
            "osm_id": int(eid),
            "name": name[:140],
            "brand": brand[:60],
            "address": _format_osm_address(tags)[:140],
            "postcode": (tags.get("addr:postcode") or "").strip()[:16],
            "city": (tags.get("addr:city") or tags.get("addr:place") or "").strip()[:80],
            "lat": round(lat_f, 6),
            "lon": round(lon_f, 6),
            "region_code": reg_code,
            "municipality_code": muni_code,
            "fuel_types_json": json.dumps(_extract_osm_fuels(tags)),
            "open_24x7": open_24,
            "opening_hours": oh[:120],
            "updated_at": now,
        })
    return rows


def resolve_station_price(
    *,
    live_price: dict[str, Any] | None,
    chain_price: float | None,
    national_price: float | None,
    national_date: str | None,
    reported_max_age_h: float = 24.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve a single station's displayed price with honest 6-tier quality labeling."""
    if live_price and not live_price.get("is_suspect"):
        ts = live_price.get("source_updated_at") or live_price.get("fetched_at")
        age_h = _age_hours(ts, now)
        is_manual = live_price.get("price_kind") == "manual"
        max_fresh = 72.0 if is_manual else reported_max_age_h
        if age_h is not None and age_h <= max_fresh:
            quality = "reported"
        else:
            quality = "last_known"
        return {
            "price_sek": round(float(live_price["price_sek"]), 2),
            "quality": quality,
            "source": live_price.get("provider") or "here_fuel",
            "timestamp": ts,
            "age_hours": round(age_h, 1) if age_h is not None else None,
        }
    if chain_price is not None:
        return {
            "price_sek": round(float(chain_price), 2),
            "quality": "chain_reference",
            "source": "chain_list_price",
            "timestamp": None,
            "age_hours": None,
        }
    if national_price is not None:
        return {
            "price_sek": round(float(national_price), 2),
            "quality": "national_reference",
            "source": "eu_wob_d1",
            "timestamp": national_date,
            "age_hours": None,
        }
    return {
        "price_sek": None,
        "quality": "unavailable",
        "source": None,
        "timestamp": None,
        "age_hours": None,
    }


@lru_cache(maxsize=1)
def _sweden_geography() -> SwedenGeoIndex:
    return SwedenGeoIndex()


class SwedenCoverageDB:
    """Nationwide Swedish station directory & price layer reusing the core Database lock."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.geo = _sweden_geography()
        self._init_schema_and_seed_boundaries()

    def _init_schema_and_seed_boundaries(self) -> None:
        with self.db._conn() as conn:
            conn.executescript(SWEDEN_SCHEMA)
            if self.geo.regions:
                conn.executemany(
                    """
                    INSERT INTO se_regions (code, name, bbox_json, here_bbox_json)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        name = excluded.name,
                        bbox_json = excluded.bbox_json,
                        here_bbox_json = excluded.here_bbox_json
                    """,
                    [
                        (r["code"], r["name"], json.dumps(r["bbox"]), json.dumps(r["here_bbox"]))
                        for r in self.geo.regions
                    ],
                )
            if self.geo.municipalities:
                conn.executemany(
                    """
                    INSERT INTO se_municipalities
                        (code, region_code, name, centroid_lat, centroid_lon, bbox_json, here_bbox_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        region_code = excluded.region_code,
                        name = excluded.name,
                        centroid_lat = excluded.centroid_lat,
                        centroid_lon = excluded.centroid_lon,
                        bbox_json = excluded.bbox_json,
                        here_bbox_json = excluded.here_bbox_json
                    """,
                    [
                        (
                            m["code"], m["region_code"], m["name"],
                            m["centroid_lat"], m["centroid_lon"],
                            json.dumps(m["bbox"]), json.dumps(m["here_bbox"]),
                        )
                        for m in self.geo.municipalities
                    ],
                )
            self._recompute_counts_tx(conn)

    def _recompute_counts_tx(self, conn: Any) -> None:
        conn.execute("UPDATE se_regions SET station_count = 0")
        conn.execute("UPDATE se_municipalities SET station_count = 0")
        for r in conn.execute("SELECT region_code, COUNT(*) AS c FROM se_stations WHERE region_code IS NOT NULL GROUP BY region_code").fetchall():
            conn.execute("UPDATE se_regions SET station_count = ? WHERE code = ?", (int(r["c"]), r["region_code"]))
        for r in conn.execute("SELECT municipality_code, COUNT(*) AS c FROM se_stations WHERE municipality_code IS NOT NULL GROUP BY municipality_code").fetchall():
            conn.execute("UPDATE se_municipalities SET station_count = ? WHERE code = ?", (int(r["c"]), r["municipality_code"]))

    # ---- Configurable Data Source Settings & Budgets ----
    def get_source_settings(self) -> dict[str, Any]:
        saved = self.db.get_setting("data_source_budgets", {})
        return {**DEFAULT_DATA_SOURCE_SETTINGS, **(saved if isinstance(saved, dict) else {})}

    def update_source_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_source_settings()
        for k, v in updates.items():
            if k in DEFAULT_DATA_SOURCE_SETTINGS and v is not None:
                cur[k] = v
        self.db.set_setting("data_source_budgets", cur)
        return cur

    def get_provider_today_calls(self, provider: str) -> int:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.db._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(calls, 0) AS c FROM api_usage WHERE provider = ? AND day = ?",
                (provider, day),
            ).fetchone()
            return int(row["c"]) if row else 0

    def check_here_budget(self, ceiling: int | None = None) -> tuple[bool, dict[str, Any]]:
        """Check both daily and monthly hard limits before any HERE API call."""
        cfg = self.get_source_settings()
        daily_lim = int(cfg["here_daily_limit"])
        monthly_lim = int(cfg["here_monthly_limit"])
        if ceiling is not None:
            monthly_lim = min(monthly_lim, ceiling)
        used_today = self.get_provider_today_calls("here_fuel")
        used_month = self.db.get_monthly_calls("here_fuel")
        allowed = used_today < daily_lim and used_month < monthly_lim
        reason = None
        if used_today >= daily_lim:
            reason = f"Daily HERE budget reached ({used_today}/{daily_lim}). Auto-suspended until tomorrow UTC."
        elif used_month >= monthly_lim:
            reason = f"Monthly HERE budget reached ({used_month}/{monthly_lim}). Auto-suspended until next month."
        return allowed, {
            "today_calls": used_today,
            "daily_limit": daily_lim,
            "month_calls": used_month,
            "monthly_limit": monthly_lim,
            "daily_remaining": max(0, daily_lim - used_today),
            "monthly_remaining": max(0, monthly_lim - used_month),
            "reason": reason,
        }

    # ---- OSM Station Importer ----
    def upsert_osm_stations(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        if not rows:
            return {"imported": 0, "linked_local": 0}
        local_stations = self.db.list_stations()
        with self.db._conn() as conn:
            conn.executemany(
                """
                INSERT INTO se_stations (
                    id, osm_type, osm_id, name, brand, address, postcode, city,
                    lat, lon, region_code, municipality_code, fuel_types_json,
                    open_24x7, opening_hours, updated_at
                ) VALUES (
                    :id, :osm_type, :osm_id, :name, :brand, :address, :postcode, :city,
                    :lat, :lon, :region_code, :municipality_code, :fuel_types_json,
                    :open_24x7, :opening_hours, :updated_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    brand = excluded.brand,
                    address = excluded.address,
                    postcode = excluded.postcode,
                    city = excluded.city,
                    lat = excluded.lat,
                    lon = excluded.lon,
                    region_code = excluded.region_code,
                    municipality_code = excluded.municipality_code,
                    fuel_types_json = excluded.fuel_types_json,
                    open_24x7 = COALESCE(excluded.open_24x7, se_stations.open_24x7),
                    opening_hours = excluded.opening_hours,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            # Link matching local Halmstad stations (exact proximity <= 180m + brand match)
            linked = 0
            for ls in local_stations:
                best_id = None
                best_d = 0.18
                for r in rows:
                    if abs(r["lat"] - ls["lat"]) > 0.003 or abs(r["lon"] - ls["lon"]) > 0.005:
                        continue
                    d = haversine_km(ls["lat"], ls["lon"], r["lat"], r["lon"])
                    if d <= best_d and (not ls.get("brand") or not r.get("brand") or ls["brand"].lower() == r["brand"].lower()):
                        best_d = d
                        best_id = r["id"]
                if best_id:
                    conn.execute(
                        "UPDATE se_stations SET local_station_id = ?, here_id = COALESCE(here_id, ?) WHERE id = ?",
                        (ls["id"], ls.get("here_id"), best_id),
                    )
                    linked += 1
            self._recompute_counts_tx(conn)
            conn.execute(
                "INSERT INTO se_sync_meta (key, value) VALUES ('osm_last_sync', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (utcnow_iso(),),
            )
            conn.execute(
                "INSERT INTO se_sync_meta (key, value) VALUES ('osm_station_count', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(len(rows)),),
            )
        return {"imported": len(rows), "linked_local": linked}

    async def sync_osm_from_overpass(self) -> dict[str, Any]:
        """Single read-only Overpass API call fetching all Swedish amenity=fuel stations."""
        query = '[out:json][timeout:45];area["ISO3166-1"="SE"]->.se;nwr["amenity"="fuel"](area.se);out center tags;'
        url = validate_outbound_url(OVERPASS_URL, require_https=True, allow_hosts=OVERPASS_HOSTS, resolve_dns=True)
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=55.0) as client:
            resp = await client.post(url, data={"data": query}, headers={"User-Agent": "TankKoll/1.2 (self-hosted fuel tracker)"})
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code != 200:
            raise RuntimeError(f"Overpass returned HTTP {resp.status_code}")
        elements = resp.json().get("elements") or []
        parsed = parse_overpass_elements(elements, self.geo)
        stats = self.upsert_osm_stations(parsed)
        return {
            "ok": True,
            "raw_elements": len(elements),
            "imported": stats["imported"],
            "linked_local": stats["linked_local"],
            "latency_ms": ms,
            "attribution": "© OpenStreetMap contributors (ODbL)",
        }

    # ---- Ingest HERE bbox prices into se_station_prices (deduped against se_stations) ----
    def ingest_here_candidates(self, candidates: list[Any], scope_key: str, ttl_hours: int = 6) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat().replace("+00:00", "Z")
        expires_iso = (now + timedelta(hours=ttl_hours)).isoformat().replace("+00:00", "Z")

        matched = 0
        created_extra = 0
        priced_stations = 0
        price_rows_written = 0

        with self.db._conn() as conn:
            existing_rows = [dict(r) for r in conn.execute("SELECT id, lat, lon, brand, here_id FROM se_stations").fetchall()]
            by_here_id = {r["here_id"]: r["id"] for r in existing_rows if r.get("here_id")}
            # Simple spatial bucket (0.05 deg ~ 5 km) for fast nearest-station matching
            buckets: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
            for r in existing_rows:
                buckets[(int(r["lat"] * 20), int(r["lon"] * 20))].append(r)

            for cand in candidates:
                se_id = by_here_id.get(cand.provider_id)
                if not se_id:
                    bx, by = int(cand.lat * 20), int(cand.lon * 20)
                    best_d = 0.22  # 220m tolerance between OSM centroid & HERE node
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            for er in buckets.get((bx + dx, by + dy), []):
                                d = haversine_km(cand.lat, cand.lon, er["lat"], er["lon"])
                                if d <= best_d:
                                    brand_ok = (
                                        not cand.brand or not er.get("brand")
                                        or cand.brand.lower() == er["brand"].lower()
                                        or d <= 0.08
                                    )
                                    if brand_ok:
                                        best_d = d
                                        se_id = er["id"]
                    if se_id:
                        conn.execute("UPDATE se_stations SET here_id = ? WHERE id = ?", (cand.provider_id, se_id))
                        by_here_id[cand.provider_id] = se_id
                        matched += 1
                else:
                    matched += 1

                if not se_id:
                    # Insert HERE-only Swedish station so zero priced stations are silently dropped
                    se_id = f"here:{cand.provider_id}"
                    rcode, mcode = self.geo.locate(cand.lat, cand.lon)
                    conn.execute(
                        """
                        INSERT INTO se_stations (
                            id, osm_type, osm_id, name, brand, address, lat, lon,
                            region_code, municipality_code, fuel_types_json, open_24x7,
                            here_id, updated_at
                        ) VALUES (?, 'here', 0, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            name = excluded.name, brand = excluded.brand, address = excluded.address,
                            region_code = excluded.region_code, municipality_code = excluded.municipality_code,
                            updated_at = excluded.updated_at
                        """,
                        (
                            se_id, cand.name[:140], cand.brand[:60], cand.address[:140],
                            round(cand.lat, 6), round(cand.lon, 6), rcode, mcode,
                            (1 if cand.open_24x7 else 0) if cand.open_24x7 is not None else None,
                            cand.provider_id, now_iso,
                        ),
                    )
                    by_here_id[cand.provider_id] = se_id
                    created_extra += 1

                if cand.prices:
                    priced_stations += 1
                    for p in cand.prices:
                        conn.execute(
                            """
                            INSERT INTO se_station_prices (
                                se_station_id, fuel_type, provider, price_sek, price_kind,
                                source_updated_at, fetched_at, is_suspect, raw_fuel_code
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(se_station_id, fuel_type, provider) DO UPDATE SET
                                price_sek = excluded.price_sek,
                                source_updated_at = excluded.source_updated_at,
                                fetched_at = excluded.fetched_at,
                                is_suspect = excluded.is_suspect,
                                raw_fuel_code = excluded.raw_fuel_code
                            """,
                            (
                                se_id, p.fuel_type, p.provider, round(float(p.price_sek), 3),
                                p.price_kind, p.updated_at, now_iso, int(bool(p.is_suspect)), p.raw_fuel_code,
                            ),
                        )
                        price_rows_written += 1

            self._recompute_counts_tx(conn)
            conn.execute(
                """
                INSERT INTO se_refresh_log (scope_key, provider, station_count, priced_count, fetched_at, expires_at, last_error)
                VALUES (?, 'here_fuel', ?, ?, ?, ?, NULL)
                ON CONFLICT(scope_key) DO UPDATE SET
                    station_count = excluded.station_count,
                    priced_count = excluded.priced_count,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at,
                    last_error = NULL
                """,
                (scope_key, len(candidates), priced_stations, now_iso, expires_iso),
            )
        return {
            "received": len(candidates),
            "matched_osm": matched,
            "created_here_only": created_extra,
            "priced_stations": priced_stations,
            "price_rows": price_rows_written,
        }

    def get_refresh_cache(self, scope_key: str) -> dict[str, Any] | None:
        with self.db._conn() as conn:
            row = conn.execute("SELECT * FROM se_refresh_log WHERE scope_key = ?", (scope_key,)).fetchone()
            if not row:
                return None
            d = dict(row)
            exp = _parse_iso(d.get("expires_at"))
            d["is_fresh"] = bool(exp and exp > datetime.now(timezone.utc))
            return d

    # ---- Sync local Halmstad prices into se_station_prices (zero extra API calls!) ----
    def sync_local_prices_into_sweden_layer(self) -> int:
        """Mirror already-fetched local pump prices into se_station_prices for linked stations."""
        written = 0
        with self.db._conn() as conn:
            rows = conn.execute(
                """
                SELECT s.id AS se_station_id, cp.fuel_type, cp.provider, cp.price_sek,
                       cp.price_kind, cp.updated_at, cp.fetched_at, cp.is_suspect, cp.raw_fuel_code
                FROM se_stations s
                JOIN current_prices cp ON cp.station_id = s.local_station_id
                WHERE cp.price_kind IN ('pump', 'manual')
                """
            ).fetchall()
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO se_station_prices (
                        se_station_id, fuel_type, provider, price_sek, price_kind,
                        source_updated_at, fetched_at, is_suspect, raw_fuel_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(se_station_id, fuel_type, provider) DO UPDATE SET
                        price_sek = excluded.price_sek,
                        source_updated_at = excluded.source_updated_at,
                        fetched_at = excluded.fetched_at,
                        is_suspect = excluded.is_suspect
                    """,
                    (
                        r["se_station_id"], r["fuel_type"], r["provider"],
                        r["price_sek"], r["price_kind"], r["updated_at"],
                        r["fetched_at"], r["is_suspect"], r["raw_fuel_code"],
                    ),
                )
                written += 1
        return written

    # ---- Reference Prices (EU WOB National + Chain List Prices) ----
    def get_national_references(self) -> dict[str, dict[str, Any]]:
        refs: dict[str, dict[str, Any]] = {}
        chain_rows = self.db.get_chain_prices()
        by_fuel_chain: dict[str, list[float]] = defaultdict(list)
        for cr in chain_rows:
            by_fuel_chain[cr["fuel_type"]].append(float(cr["price_sek"]))

        for fkey in SWEDISH_FUEL_DISPLAY:
            eu = self.db.get_benchmark_series(fkey, source="eu_wob_d1", latest=2)
            ok = self.db.get_benchmark_series(fkey, source="okq8_b2b", latest=2)
            latest_eu = eu[-1] if eu else None
            prev_eu = eu[-2] if len(eu) >= 2 else None
            latest_ok = ok[-1] if ok else None
            prev_ok = ok[-2] if len(ok) >= 2 else None
            chain_vals = by_fuel_chain.get(fkey, [])
            chain_avg = round(sum(chain_vals) / len(chain_vals), 2) if chain_vals else None

            if latest_eu:
                change = round(float(latest_eu["price_sek"]) - float(prev_eu["price_sek"]), 2) if prev_eu else None
                refs[fkey] = {
                    "fuel_type": fkey,
                    "label": FUEL_TYPES.get(fkey, {}).get("label", fkey),
                    "price_sek": round(float(latest_eu["price_sek"]), 2),
                    "change_sek": change,
                    "change_period": "vs prev. week",
                    "source": "eu_wob_d1",
                    "source_label": "EU Weekly Oil Bulletin (CC BY 4.0)",
                    "updated_at": latest_eu["obs_date"],
                    "quality": "national_reference",
                    "chain_avg_sek": chain_avg,
                    "okq8_b2b_sek": round(float(latest_ok["price_sek"]), 2) if latest_ok else None,
                }
            elif latest_ok:
                change = round(float(latest_ok["price_sek"]) - float(prev_ok["price_sek"]), 2) if prev_ok else None
                refs[fkey] = {
                    "fuel_type": fkey,
                    "label": FUEL_TYPES.get(fkey, {}).get("label", fkey),
                    "price_sek": round(float(latest_ok["price_sek"]), 2),
                    "change_sek": change,
                    "change_period": "vs prev. day",
                    "source": "okq8_b2b",
                    "source_label": "OKQ8 Företag list price",
                    "updated_at": latest_ok["obs_date"],
                    "quality": "chain_reference",
                    "chain_avg_sek": chain_avg,
                    "okq8_b2b_sek": round(float(latest_ok["price_sek"]), 2),
                }
            elif chain_avg is not None:
                refs[fkey] = {
                    "fuel_type": fkey,
                    "label": FUEL_TYPES.get(fkey, {}).get("label", fkey),
                    "price_sek": chain_avg,
                    "change_sek": None,
                    "change_period": None,
                    "source": "bensinstation_nu",
                    "source_label": "Chain list avg (bensinstation.nu)",
                    "updated_at": chain_rows[0]["fetched_at"][:10] if chain_rows else None,
                    "quality": "chain_reference",
                    "chain_avg_sek": chain_avg,
                    "okq8_b2b_sek": None,
                }
            else:
                refs[fkey] = {
                    "fuel_type": fkey,
                    "label": FUEL_TYPES.get(fkey, {}).get("label", fkey),
                    "price_sek": None,
                    "change_sek": None,
                    "change_period": None,
                    "source": None,
                    "source_label": "Unavailable",
                    "updated_at": None,
                    "quality": "unavailable",
                    "chain_avg_sek": None,
                    "okq8_b2b_sek": None,
                }
        return refs

    def _chain_price_map(self, fuel_type: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for cr in self.db.get_chain_prices():
            if cr["fuel_type"] == fuel_type:
                out[cr["chain"].lower()] = float(cr["price_sek"])
        return out

    # ---- Regional & Municipal Aggregation (Strictly Honest!) ----
    def _aggregate_groups(
        self,
        groups: list[dict[str, Any]],
        group_col: str,
        fuel_type: str,
    ) -> list[dict[str, Any]]:
        cfg = self.get_source_settings()
        min_samples = int(cfg["estimate_min_samples"])
        min_stations = int(cfg["estimate_min_stations"])
        max_age_h = float(cfg["estimate_max_age_hours"])
        nat = self.get_national_references().get(fuel_type, {})
        nat_price = nat.get("price_sek")
        now = datetime.now(timezone.utc)

        with self.db._conn() as conn:
            price_rows = conn.execute(
                f"""
                WITH ranked AS (
                    SELECT *, ROW_NUMBER() OVER (
                        PARTITION BY se_station_id ORDER BY COALESCE(source_updated_at, fetched_at) DESC, provider
                    ) AS rank
                    FROM se_station_prices WHERE fuel_type = ? AND is_suspect = 0
                )
                SELECT s.{group_col} AS gcode, p.se_station_id, p.price_sek, p.source_updated_at, p.fetched_at
                FROM se_stations s
                JOIN ranked p ON p.se_station_id = s.id
                WHERE p.rank = 1 AND s.{group_col} IS NOT NULL
                """,
                (fuel_type,),
            ).fetchall()

        obs_recent: dict[str, list[float]] = defaultdict(list)
        stations_recent: dict[str, set[str]] = defaultdict(set)
        obs_all: dict[str, list[float]] = defaultdict(list)
        stations_all: dict[str, set[str]] = defaultdict(set)
        latest_ts: dict[str, str] = {}

        for r in price_rows:
            g = r["gcode"]
            p = float(r["price_sek"])
            sid = r["se_station_id"]
            ts = r["source_updated_at"] or r["fetched_at"]
            obs_all[g].append(p)
            stations_all[g].add(sid)
            if ts and (g not in latest_ts or ts > latest_ts[g]):
                latest_ts[g] = ts
            age = _age_hours(ts, now)
            if age is not None and age <= max_age_h:
                obs_recent[g].append(p)
                stations_recent[g].add(sid)

        results: list[dict[str, Any]] = []
        for grp in groups:
            code = grp["code"]
            scount = int(grp.get("station_count") or 0)
            rec = obs_recent.get(code, [])
            rec_st = stations_recent.get(code, set())
            all_p = obs_all.get(code, [])
            all_st = stations_all.get(code, set())

            if len(rec) >= min_samples and len(rec_st) >= min_stations:
                med = round(statistics.median(rec), 2)
                quality = "estimated" if len(rec_st) < max(3, int(scount * 0.25)) else "reported"
                price_sek = med
                min_p, max_p = round(min(rec), 2), round(max(rec), 2)
                diff = round(med - nat_price, 2) if nat_price is not None else None
                sample_n = len(rec_st)
                source = "here_fuel/local"
            elif all_p:
                med = round(statistics.median(all_p), 2)
                quality = "last_known"
                price_sek = med
                min_p, max_p = round(min(all_p), 2), round(max(all_p), 2)
                diff = round(med - nat_price, 2) if nat_price is not None else None
                sample_n = len(all_st)
                source = "here_fuel/local"
            elif nat_price is not None:
                # Never fabricate municipal differences — explicitly show national reference!
                price_sek = nat_price
                quality = nat.get("quality", "national_reference")
                min_p, max_p = None, None
                diff = 0.0
                sample_n = 0
                source = nat.get("source")
            else:
                price_sek = None
                quality = "unavailable"
                min_p, max_p = None, None
                diff = None
                sample_n = 0
                source = None

            cov_pct = round((len(all_st) / scount) * 100.0, 1) if scount > 0 else 0.0
            results.append({
                **grp,
                "fuel_type": fuel_type,
                "price_sek": price_sek,
                "min_price_sek": min_p,
                "max_price_sek": max_p,
                "diff_vs_national_sek": diff,
                "quality": quality,
                "source": source,
                "sample_stations": sample_n,
                "priced_stations": len(all_st),
                "coverage_pct": cov_pct,
                "latest_timestamp": latest_ts.get(code),
            })
        return results

    def list_regions(self, fuel_type: str = "bensin_95") -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM se_regions ORDER BY name ASC").fetchall()]
        for r in rows:
            r["bbox"] = json.loads(r.pop("bbox_json"))
            r["here_bbox"] = json.loads(r.pop("here_bbox_json"))
        return self._aggregate_groups(rows, "region_code", fuel_type)

    def list_municipalities(self, fuel_type: str = "bensin_95", region_code: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if region_code:
            clauses.append("m.region_code = ?")
            params.append(region_code.zfill(2))
        if q and q.strip():
            clauses.append("(LOWER(m.name) LIKE ? OR LOWER(r.name) LIKE ?)")
            like = f"%{q.strip().lower()}%"
            params.extend([like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db._conn() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT m.*, r.name AS region_name
                    FROM se_municipalities m
                    JOIN se_regions r ON r.code = m.region_code
                    {where}
                    ORDER BY m.name ASC
                    """,
                    params,
                ).fetchall()
            ]
        for r in rows:
            r["bbox"] = json.loads(r.pop("bbox_json"))
            r["here_bbox"] = json.loads(r.pop("here_bbox_json"))
        return self._aggregate_groups(rows, "municipality_code", fuel_type)

    def list_stations(
        self,
        *,
        fuel_type: str = "bensin_95",
        region_code: str | None = None,
        municipality_code: str | None = None,
        q: str | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if region_code:
            clauses.append("s.region_code = ?")
            params.append(region_code.zfill(2))
        if municipality_code:
            clauses.append("s.municipality_code = ?")
            params.append(municipality_code.zfill(4))
        if q and q.strip():
            like = f"%{q.strip().lower()}%"
            clauses.append("(LOWER(s.name) LIKE ? OR LOWER(s.brand) LIKE ? OR LOWER(s.city) LIKE ? OR LOWER(s.address) LIKE ?)")
            params.extend([like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 1000)))

        nat = self.get_national_references().get(fuel_type, {})
        nat_price = nat.get("price_sek")
        nat_date = nat.get("updated_at")
        chain_map = self._chain_price_map(fuel_type)
        now = datetime.now(timezone.utc)

        with self.db._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT s.*, r.name AS region_name, m.name AS municipality_name,
                       p.price_sek, p.provider, p.price_kind, p.source_updated_at, p.fetched_at, p.is_suspect
                FROM se_stations s
                LEFT JOIN se_regions r ON r.code = s.region_code
                LEFT JOIN se_municipalities m ON m.code = s.municipality_code
                LEFT JOIN se_station_prices p
                    ON p.se_station_id = s.id AND p.fuel_type = ? AND p.is_suspect = 0
                {where}
                ORDER BY (p.price_sek IS NULL) ASC, p.price_sek ASC, s.name ASC
                LIMIT ?
                """,
                [fuel_type, *params],
            ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            live = (
                {
                    "price_sek": d["price_sek"],
                    "provider": d["provider"],
                    "price_kind": d["price_kind"],
                    "source_updated_at": d["source_updated_at"],
                    "fetched_at": d["fetched_at"],
                    "is_suspect": bool(d["is_suspect"]),
                }
                if d.get("price_sek") is not None
                else None
            )
            c_price = chain_map.get((d.get("brand") or "").lower())
            resolved = resolve_station_price(
                live_price=live,
                chain_price=c_price,
                national_price=nat_price,
                national_date=nat_date,
                now=now,
            )
            out.append({
                "id": d["id"],
                "name": d["name"],
                "brand": d["brand"],
                "address": d["address"],
                "postcode": d["postcode"],
                "city": d["city"],
                "lat": d["lat"],
                "lon": d["lon"],
                "region_code": d["region_code"],
                "region_name": d.get("region_name"),
                "municipality_code": d["municipality_code"],
                "municipality_name": d.get("municipality_name"),
                "fuel_types": json.loads(d.get("fuel_types_json") or "[]"),
                "open_24x7": bool(d["open_24x7"]) if d["open_24x7"] is not None else None,
                "opening_hours": d.get("opening_hours") or "",
                "here_id": d.get("here_id"),
                "resolved": resolved,
            })
        return out

    def get_meta_summary(self) -> dict[str, Any]:
        with self.db._conn() as conn:
            total_se = int(conn.execute("SELECT COUNT(*) AS c FROM se_stations").fetchone()["c"])
            priced_se = int(conn.execute("SELECT COUNT(DISTINCT se_station_id) AS c FROM se_station_prices WHERE is_suspect = 0").fetchone()["c"])
            osm_sync = conn.execute("SELECT value FROM se_sync_meta WHERE key = 'osm_last_sync'").fetchone()
            recent_refreshes = [
                dict(r) for r in conn.execute("SELECT * FROM se_refresh_log ORDER BY fetched_at DESC LIMIT 10").fetchall()
            ]
        return {
            "total_stations": total_se,
            "priced_stations": priced_se,
            "regions_count": len(self.geo.regions),
            "municipalities_count": len(self.geo.municipalities),
            "osm_last_sync": osm_sync["value"] if osm_sync else None,
            "recent_refreshes": recent_refreshes,
        }
