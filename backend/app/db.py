from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .models import utcnow_iso
from .fuel_log import parse_fill_dt, STOCKHOLM_TZ

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS stations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    brand TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    open_24x7 INTEGER,
    google_place_id TEXT,
    here_id TEXT,
    tomtom_id TEXT,
    google_maps_uri TEXT,
    is_favourite INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stations_google_id ON stations(google_place_id);
CREATE INDEX IF NOT EXISTS idx_stations_here_id ON stations(here_id);
CREATE INDEX IF NOT EXISTS idx_stations_tomtom_id ON stations(tomtom_id);

CREATE TABLE IF NOT EXISTS current_prices (
    station_id TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    price_sek REAL NOT NULL,
    price_kind TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'l',
    updated_at TEXT,
    fetched_at TEXT NOT NULL,
    is_suspect INTEGER NOT NULL DEFAULT 0,
    history_allowed INTEGER NOT NULL DEFAULT 1,
    raw_fuel_code TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (station_id, fuel_type, provider),
    FOREIGN KEY (station_id) REFERENCES stations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    price_sek REAL NOT NULL,
    price_kind TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    source_updated_at TEXT,
    is_suspect INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (station_id) REFERENCES stations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_history_lookup
    ON price_history(fuel_type, recorded_at);
CREATE INDEX IF NOT EXISTS idx_history_station
    ON price_history(station_id, fuel_type, recorded_at);

CREATE TABLE IF NOT EXISTS chain_prices (
    chain TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    price_sek REAL NOT NULL,
    provider TEXT NOT NULL,
    updated_label TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (chain, fuel_type, provider)
);

CREATE TABLE IF NOT EXISTS api_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    month TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    last_latency_ms REAL,
    last_status TEXT,
    last_error TEXT,
    last_run_at TEXT,
    last_success_at TEXT,
    UNIQUE(provider, day)
);

CREATE TABLE IF NOT EXISTS provider_state (
    provider TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    last_success_at TEXT,
    last_local_success_at TEXT,
    last_latency_ms REAL,
    last_error TEXT,
    stations_returned INTEGER NOT NULL DEFAULT 0,
    stations_with_prices INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fuel_type TEXT NOT NULL,
    threshold_sek REAL NOT NULL DEFAULT 0,
    station_id TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    alert_type TEXT NOT NULL DEFAULT 'threshold',
    drop_sek REAL,
    window_days INTEGER,
    cooldown_hours INTEGER NOT NULL DEFAULT 24,
    last_triggered_at TEXT,
    last_triggered_price REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id INTEGER NOT NULL,
    station_id TEXT NOT NULL,
    station_name TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    price_sek REAL NOT NULL,
    provider TEXT NOT NULL,
    triggered_at TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending',
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    last_delivery_error TEXT,
    delivered_at TEXT,
    reference_price_sek REAL,
    drop_sek REAL,
    message TEXT,
    FOREIGN KEY (alert_id) REFERENCES alerts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discount_rules (
    id TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discount_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_url TEXT NOT NULL,
    status_code INTEGER,
    content_hash TEXT,
    changed INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS road_distances (
    origin_key TEXT NOT NULL,
    station_id TEXT NOT NULL,
    road_km REAL NOT NULL,
    duration_min REAL NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (origin_key, station_id)
);

CREATE TABLE IF NOT EXISTS fill_ups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filled_at TEXT NOT NULL,
    station_id TEXT,
    station_name TEXT NOT NULL DEFAULT '',
    brand TEXT NOT NULL DEFAULT '',
    fuel_type TEXT NOT NULL DEFAULT 'bensin_95',
    odometer_km REAL,
    litres REAL NOT NULL,
    pump_price_sek REAL NOT NULL,
    discount_sek REAL NOT NULL DEFAULT 0,
    effective_price_sek REAL NOT NULL,
    total_paid_sek REAL NOT NULL,
    is_full_tank INTEGER NOT NULL DEFAULT 1,
    missed_previous INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    is_sample INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fill_ups_date ON fill_ups(filled_at);

CREATE TABLE IF NOT EXISTS benchmark_history (
    source TEXT NOT NULL,
    series_kind TEXT NOT NULL,
    fuel_type TEXT NOT NULL,
    obs_date TEXT NOT NULL,
    price_sek REAL NOT NULL,
    price_excl_vat_sek REAL,
    tax_share_pct REAL,
    currency_orig TEXT NOT NULL DEFAULT 'SEK',
    fx_rate_to_sek REAL,
    is_anomaly INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source, fuel_type, obs_date)
);

CREATE INDEX IF NOT EXISTS idx_benchmark_lookup
    ON benchmark_history(fuel_type, source, obs_date);

CREATE TABLE IF NOT EXISTS benchmark_sync_state (
    source TEXT PRIMARY KEY,
    resolved_url TEXT,
    etag_or_lastmod TEXT,
    latest_obs_date TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS macro_history (
    series TEXT NOT NULL,
    obs_date TEXT NOT NULL,
    value REAL NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (series, obs_date)
);

CREATE INDEX IF NOT EXISTS idx_macro_lookup
    ON macro_history(series, obs_date);

CREATE TABLE IF NOT EXISTS vehicle_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    catalog_key TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'cardata.wiki',
    source_version TEXT NOT NULL DEFAULT '',
    make_slug TEXT NOT NULL,
    make TEXT NOT NULL,
    model TEXT NOT NULL,
    variant TEXT NOT NULL,
    year_from INTEGER,
    year_to INTEGER,
    body_type TEXT NOT NULL DEFAULT '',
    fuel_type TEXT NOT NULL DEFAULT 'unknown',
    displacement_cc INTEGER,
    cylinders INTEGER,
    power_kw INTEGER,
    power_hp INTEGER,
    torque_nm INTEGER,
    transmission TEXT NOT NULL DEFAULT '',
    gears INTEGER,
    drivetrain TEXT NOT NULL DEFAULT '',
    tank_litres REAL,
    cons_combined_l100 REAL,
    cons_urban_l100 REAL,
    cons_extra_urban_l100 REAL,
    cons_cycle TEXT NOT NULL DEFAULT '',
    co2_g_km INTEGER,
    emissions_standard TEXT NOT NULL DEFAULT '',
    battery_kwh REAL,
    electric_range_km INTEGER,
    weight_kg INTEGER,
    boot_litres INTEGER
);

CREATE INDEX IF NOT EXISTS idx_vc_make_model ON vehicle_catalog(make_slug, model);
CREATE INDEX IF NOT EXISTS idx_vc_make_years ON vehicle_catalog(make_slug, model, year_from, year_to);
CREATE INDEX IF NOT EXISTS idx_vc_fuel ON vehicle_catalog(fuel_type);

CREATE TABLE IF NOT EXISTS user_vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nickname TEXT NOT NULL DEFAULT '',
    catalog_id INTEGER,
    catalog_key TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 0,
    is_custom INTEGER NOT NULL DEFAULT 0,
    make TEXT NOT NULL,
    model TEXT NOT NULL,
    year INTEGER,
    variant TEXT NOT NULL DEFAULT '',
    body_type TEXT NOT NULL DEFAULT '',
    fuel_type TEXT NOT NULL DEFAULT 'petrol',
    tank_litres REAL,
    tank_source TEXT NOT NULL DEFAULT 'missing',
    cons_combined_l100 REAL,
    cons_combined_source TEXT NOT NULL DEFAULT 'missing',
    cons_urban_l100 REAL,
    cons_extra_urban_l100 REAL,
    cons_real_l100 REAL,
    cons_real_source TEXT NOT NULL DEFAULT '',
    cons_cycle TEXT NOT NULL DEFAULT '',
    co2_g_km INTEGER,
    emissions_standard TEXT NOT NULL DEFAULT '',
    displacement_cc INTEGER,
    cylinders INTEGER,
    power_kw INTEGER,
    power_hp INTEGER,
    torque_nm INTEGER,
    transmission TEXT NOT NULL DEFAULT '',
    gears INTEGER,
    drivetrain TEXT NOT NULL DEFAULT '',
    battery_kwh REAL,
    electric_range_km INTEGER,
    weight_kg INTEGER,
    boot_litres INTEGER,
    annual_distance_km REAL NOT NULL DEFAULT 15000,
    current_fuel_level_pct REAL NOT NULL DEFAULT 25,
    desired_fill_l REAL,
    overrides_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _row_to_fill_up(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_full_tank"] = bool(d["is_full_tank"])
    d["missed_previous"] = bool(d["missed_previous"])
    d["is_sample"] = bool(d["is_sample"])
    return d


class VehicleHasFillUps(ValueError):
    """A vehicle with fuel history cannot be deleted."""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.sync_fuel_expense: Callable[[sqlite3.Connection, dict[str, Any], str], None] | None = None
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """Thread-locked SQLite connection that commits/rolls back AND always closes."""
        with self._lock, closing(self._connect()) as conn, conn:
            yield conn

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            # Safe additive migrations for existing production DBs
            self._ensure_column(conn, "provider_state", "last_local_success_at", "TEXT")
            self._ensure_column(conn, "alert_events", "delivery_status", "TEXT NOT NULL DEFAULT 'skipped'")
            self._ensure_column(conn, "alert_events", "delivery_channels", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(conn, "alert_events", "delivery_attempts", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "alert_events", "last_delivery_error", "TEXT")
            self._ensure_column(conn, "alert_events", "delivered_at", "TEXT")
            self._ensure_column(conn, "alert_events", "reference_price_sek", "REAL")
            self._ensure_column(conn, "alert_events", "drop_sek", "REAL")
            self._ensure_column(conn, "alert_events", "message", "TEXT")
            self._ensure_column(conn, "alerts", "alert_type", "TEXT NOT NULL DEFAULT 'threshold'")
            self._ensure_column(conn, "alerts", "drop_sek", "REAL")
            self._ensure_column(conn, "alerts", "window_days", "INTEGER")
            self._ensure_column(conn, "alerts", "cooldown_hours", "INTEGER NOT NULL DEFAULT 24")
            self._ensure_column(conn, "vehicle_catalog", "catalog_key", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "user_vehicles", "catalog_key", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "fill_ups", "vehicle_id", "INTEGER")
            self._ensure_column(conn, "user_vehicles", "current_odometer_km", "REAL")
            self._ensure_column(conn, "user_vehicles", "purchase_date", "TEXT")
            self._ensure_column(conn, "user_vehicles", "purchase_price_sek", "REAL")
            self._ensure_column(conn, "user_vehicles", "estimated_value_sek", "REAL")
            self._ensure_column(conn, "user_vehicles", "estimated_value_updated_at", "TEXT")
            self._ensure_column(conn, "user_vehicles", "ownership_type", "TEXT NOT NULL DEFAULT 'owned'")
            self._ensure_column(conn, "user_vehicles", "monthly_lease_sek", "REAL")
            self._ensure_column(conn, "user_vehicles", "reg_number", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "user_vehicles", "engine_label", "TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_vc_catalog_key ON vehicle_catalog(catalog_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fill_ups_vehicle ON fill_ups(vehicle_id)")
            # Backfill last_local_success_at once from existing last_success_at where missing
            conn.execute(
                "UPDATE provider_state SET last_local_success_at = last_success_at "
                "WHERE last_local_success_at IS NULL AND last_success_at IS NOT NULL"
            )

    def check_write_health(self) -> bool:
        """Verify SQLite can acquire a write lock without leaving permanent data."""
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("SELECT 1").fetchone()
                conn.rollback()
                return True
            except Exception:
                conn.rollback()
                raise

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value"])
            except Exception:
                return row["value"]

    def set_setting(self, key: str, value: Any) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def get_all_settings(self, defaults: dict[str, Any]) -> dict[str, Any]:
        result = dict(defaults)
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
            for r in rows:
                try:
                    result[r["key"]] = json.loads(r["value"])
                except Exception:
                    result[r["key"]] = r["value"]
        return result

    def list_stations(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM stations ORDER BY name").fetchall()
            return [dict(r) for r in rows]

    def get_station(self, station_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
            return dict(row) if row else None

    def upsert_station(self, data: dict[str, Any]) -> None:
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO stations (
                    id, name, brand, address, lat, lon, open_24x7,
                    google_place_id, here_id, tomtom_id, google_maps_uri, updated_at
                ) VALUES (
                    :id, :name, :brand, :address, :lat, :lon, :open_24x7,
                    :google_place_id, :here_id, :tomtom_id, :google_maps_uri, :updated_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    name = CASE WHEN length(excluded.name) > length(stations.name) THEN excluded.name ELSE stations.name END,
                    brand = COALESCE(NULLIF(excluded.brand, ''), stations.brand),
                    address = CASE WHEN length(excluded.address) > length(stations.address) THEN excluded.address ELSE stations.address END,
                    lat = excluded.lat,
                    lon = excluded.lon,
                    open_24x7 = COALESCE(excluded.open_24x7, stations.open_24x7),
                    google_place_id = COALESCE(stations.google_place_id, excluded.google_place_id),
                    here_id = COALESCE(stations.here_id, excluded.here_id),
                    tomtom_id = COALESCE(stations.tomtom_id, excluded.tomtom_id),
                    google_maps_uri = COALESCE(excluded.google_maps_uri, stations.google_maps_uri),
                    updated_at = excluded.updated_at
                """,
                {
                    "id": data["id"],
                    "name": data["name"],
                    "brand": data["brand"],
                    "address": data.get("address", ""),
                    "lat": data["lat"],
                    "lon": data["lon"],
                    "open_24x7": (1 if data["open_24x7"] else 0) if data.get("open_24x7") is not None else None,
                    "google_place_id": data.get("google_place_id"),
                    "here_id": data.get("here_id"),
                    "tomtom_id": data.get("tomtom_id"),
                    "google_maps_uri": data.get("google_maps_uri"),
                    "updated_at": now,
                },
            )

    def toggle_favourite(self, station_id: str) -> bool | None:
        with self._conn() as conn:
            row = conn.execute("SELECT is_favourite FROM stations WHERE id = ?", (station_id,)).fetchone()
            if not row:
                return None
            new_val = 0 if row["is_favourite"] else 1
            conn.execute("UPDATE stations SET is_favourite = ? WHERE id = ?", (new_val, station_id))
            return bool(new_val)

    def upsert_price(
        self,
        station_id: str,
        fuel_type: str,
        provider: str,
        price_sek: float,
        price_kind: str,
        unit: str = "l",
        updated_at: str | None = None,
        fetched_at: str | None = None,
        is_suspect: bool = False,
        history_allowed: bool = True,
        raw_fuel_code: str = "",
    ) -> None:
        if not history_allowed:
            # Guardrail: never persist non-storable provider prices in SQLite
            return
        now = fetched_at or utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO current_prices (
                    station_id, fuel_type, provider, price_sek, price_kind, unit,
                    updated_at, fetched_at, is_suspect, history_allowed, raw_fuel_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(station_id, fuel_type, provider) DO UPDATE SET
                    price_sek = excluded.price_sek,
                    price_kind = excluded.price_kind,
                    unit = excluded.unit,
                    updated_at = excluded.updated_at,
                    fetched_at = excluded.fetched_at,
                    is_suspect = excluded.is_suspect,
                    raw_fuel_code = excluded.raw_fuel_code
                """,
                (
                    station_id, fuel_type, provider, round(price_sek, 3), price_kind,
                    unit, updated_at, now, int(is_suspect), int(history_allowed), raw_fuel_code,
                ),
            )
            last = conn.execute(
                """
                SELECT price_sek, recorded_at FROM price_history
                WHERE station_id = ? AND fuel_type = ? AND provider = ?
                ORDER BY recorded_at DESC LIMIT 1
                """,
                (station_id, fuel_type, provider),
            ).fetchone()
            should_insert = True
            if last:
                same_price = abs(last["price_sek"] - round(price_sek, 3)) < 0.001
                try:
                    last_dt = datetime.fromisoformat(last["recorded_at"].replace("Z", "+00:00"))
                    recent = (datetime.now(timezone.utc) - last_dt) < timedelta(minutes=30)
                except Exception:
                    recent = False
                if same_price and recent:
                    should_insert = False
            if should_insert:
                conn.execute(
                    """
                    INSERT INTO price_history (
                        station_id, fuel_type, provider, price_sek, price_kind,
                        recorded_at, source_updated_at, is_suspect
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        station_id, fuel_type, provider, round(price_sek, 3),
                        price_kind, now, updated_at, int(is_suspect),
                    ),
                )

    def get_persisted_prices(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM current_prices").fetchall()
            return [dict(r) for r in rows]

    def upsert_chain_prices(self, provider: str, items: list[dict[str, Any]]) -> None:
        now = utcnow_iso()
        with self._conn() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO chain_prices (chain, fuel_type, price_sek, provider, updated_label, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chain, fuel_type, provider) DO UPDATE SET
                        price_sek = excluded.price_sek,
                        updated_label = excluded.updated_label,
                        fetched_at = excluded.fetched_at
                    """,
                    (item["chain"], item["fuel_type"], round(item["price_sek"], 3), provider, item.get("updated_label"), now),
                )

    def get_chain_prices(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM chain_prices ORDER BY chain, fuel_type").fetchall()
            return [dict(r) for r in rows]

    # --- Atomic Quota Reservation (cross-task & cross-process safe) ---
    def try_reserve_quota(
        self,
        provider: str,
        calls: int,
        limit: int | None,
        *,
        now_dt: datetime | None = None,
        daily_limit: int | None = None,
    ) -> tuple[bool, int, str, str]:
        """Atomically check and reserve `calls` in SQLite before outbound dispatch.

        Returns (allowed, used_before, month, day).
        """
        dt = now_dt or datetime.now(timezone.utc)
        month = dt.strftime("%Y-%m")
        day = dt.strftime("%Y-%m-%d")
        now = dt.isoformat().replace("+00:00", "Z")
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                used = int(
                    conn.execute(
                        "SELECT COALESCE(SUM(calls), 0) AS total FROM api_usage WHERE provider = ? AND month = ?",
                        (provider, month),
                    ).fetchone()["total"]
                )
                daily_used = conn.execute(
                    "SELECT COALESCE(SUM(calls), 0) FROM api_usage WHERE provider = ? AND day = ?",
                    (provider, day),
                ).fetchone()[0]
                if (limit is not None and used + calls > limit) or (
                    daily_limit is not None and daily_used + calls > daily_limit
                ):
                    conn.rollback()
                    return False, used, month, day
                if calls > 0:
                    conn.execute(
                        """
                        INSERT INTO api_usage (
                            provider, month, day, calls, errors, last_status, last_run_at
                        ) VALUES (?, ?, ?, ?, 0, 'reserved', ?)
                        ON CONFLICT(provider, day) DO UPDATE SET
                            calls = api_usage.calls + excluded.calls,
                            last_run_at = excluded.last_run_at
                        """,
                        (provider, month, day, calls, now),
                    )
                conn.commit()
                return True, used, month, day
            except Exception:
                conn.rollback()
                raise

    def release_quota(self, provider: str, calls: int, month: str, day: str) -> None:
        """Release calls demonstrably never dispatched (never call for uncertain timeouts)."""
        if calls <= 0:
            return
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE api_usage
                    SET calls = MAX(0, calls - ?)
                    WHERE provider = ? AND month = ? AND day = ?
                    """,
                    (calls, provider, month, day),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def record_provider_outcome(
        self,
        provider: str,
        *,
        latency_ms: float,
        ok: bool,
        error: str | None = None,
        stations_returned: int = 0,
        stations_with_prices: int = 0,
        scope: str = "local",
        month: str | None = None,
        day: str | None = None,
    ) -> None:
        """Record call outcome without double-counting already-reserved calls."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat().replace("+00:00", "Z")
        month_v = month or now_dt.strftime("%Y-%m")
        day_v = day or now_dt.strftime("%Y-%m-%d")
        status = "ok" if ok else "error"
        is_local = scope == "local"
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO api_usage (
                    provider, month, day, calls, errors, last_latency_ms,
                    last_status, last_error, last_run_at, last_success_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, day) DO UPDATE SET
                    errors = api_usage.errors + excluded.errors,
                    last_latency_ms = excluded.last_latency_ms,
                    last_status = excluded.last_status,
                    last_error = excluded.last_error,
                    last_run_at = excluded.last_run_at,
                    last_success_at = CASE WHEN excluded.last_status = 'ok' THEN excluded.last_run_at ELSE api_usage.last_success_at END
                """,
                (provider, month_v, day_v, 0 if ok else 1, round(latency_ms, 1), status, error, now, now if ok else None),
            )
            if is_local:
                conn.execute(
                    """
                    INSERT INTO provider_state (
                        provider, last_run_at, last_success_at, last_local_success_at,
                        last_latency_ms, last_error, stations_returned, stations_with_prices
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(provider) DO UPDATE SET
                        last_run_at = excluded.last_run_at,
                        last_success_at = CASE WHEN excluded.last_error IS NULL THEN excluded.last_run_at ELSE provider_state.last_success_at END,
                        last_local_success_at = CASE WHEN excluded.last_error IS NULL THEN excluded.last_run_at ELSE provider_state.last_local_success_at END,
                        last_latency_ms = excluded.last_latency_ms,
                        last_error = excluded.last_error,
                        stations_returned = CASE WHEN excluded.last_error IS NULL THEN excluded.stations_returned ELSE provider_state.stations_returned END,
                        stations_with_prices = CASE WHEN excluded.last_error IS NULL THEN excluded.stations_with_prices ELSE provider_state.stations_with_prices END
                    """,
                    (provider, now, now if ok else None, now if ok else None, round(latency_ms, 1), error, stations_returned, stations_with_prices),
                )
            else:
                # Remote lookups must NOT alter local Halmstad freshness state or station counts
                conn.execute(
                    """
                    INSERT INTO provider_state (
                        provider, last_run_at, last_success_at, last_latency_ms, last_error
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(provider) DO UPDATE SET
                        last_run_at = excluded.last_run_at,
                        last_latency_ms = excluded.last_latency_ms
                    """,
                    (provider, now, now if ok else None, round(latency_ms, 1), error),
                )

    def record_api_usage(
        self,
        provider: str,
        calls: int,
        latency_ms: float,
        ok: bool,
        error: str | None = None,
        stations_returned: int = 0,
        stations_with_prices: int = 0,
        scope: str = "local",
    ) -> None:
        """Legacy helper: atomically adds calls and records outcome in one step."""
        _, _, month, day = self.try_reserve_quota(provider, calls, limit=None)
        self.record_provider_outcome(
            provider,
            latency_ms=latency_ms,
            ok=ok,
            error=error,
            stations_returned=stations_returned,
            stations_with_prices=stations_with_prices,
            scope=scope,
            month=month,
            day=day,
        )

    def get_monthly_calls(self, provider: str) -> int:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(calls), 0) AS total FROM api_usage WHERE provider = ? AND month = ?",
                (provider, month),
            ).fetchone()
            return int(row["total"]) if row else 0

    def get_usage_summary(self) -> dict[str, dict[str, Any]]:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT provider,
                    SUM(calls) AS month_calls,
                    SUM(errors) AS month_errors,
                    SUM(CASE WHEN day = ? THEN calls ELSE 0 END) AS today_calls
                FROM api_usage WHERE month = ?
                GROUP BY provider
                """,
                (today, month),
            ).fetchall()
            states = {
                r["provider"]: dict(r)
                for r in conn.execute("SELECT * FROM provider_state").fetchall()
            }
            out: dict[str, dict[str, Any]] = {}
            for r in rows:
                p = r["provider"]
                out[p] = {
                    "month": month,
                    "month_calls": int(r["month_calls"] or 0),
                    "month_errors": int(r["month_errors"] or 0),
                    "today_calls": int(r["today_calls"] or 0),
                    **states.get(p, {}),
                }
            for p, st in states.items():
                out.setdefault(
                    p,
                    {
                        "month": month,
                        "month_calls": 0,
                        "month_errors": 0,
                        "today_calls": 0,
                        **st,
                    },
                )
            return out

    def get_price_history(
        self,
        fuel_type: str,
        days: int = 30,
        station_id: str | None = None,
    ) -> list[dict[str, Any]]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        with self._conn() as conn:
            if station_id:
                rows = conn.execute(
                    """
                    SELECT h.station_id, s.name AS station_name, s.brand, h.fuel_type,
                           h.provider, h.price_sek, h.price_kind, h.recorded_at, h.source_updated_at
                    FROM price_history h
                    JOIN stations s ON s.id = h.station_id
                    WHERE h.fuel_type = ? AND h.station_id = ? AND h.recorded_at >= ? AND h.is_suspect = 0
                    ORDER BY h.recorded_at ASC
                    """,
                    (fuel_type, station_id, since),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT h.station_id, s.name AS station_name, s.brand, h.fuel_type,
                           h.provider, h.price_sek, h.price_kind, h.recorded_at, h.source_updated_at
                    FROM price_history h
                    JOIN stations s ON s.id = h.station_id
                    WHERE h.fuel_type = ? AND h.recorded_at >= ? AND h.is_suspect = 0
                    ORDER BY h.recorded_at ASC
                    """,
                    (fuel_type, since),
                ).fetchall()
            return [dict(r) for r in rows]

    def list_alerts(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM alerts ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def create_alert(
        self,
        fuel_type: str,
        threshold_sek: float = 0.0,
        station_id: str | None = None,
        *,
        alert_type: str = "threshold",
        drop_sek: float | None = None,
        window_days: int | None = None,
        cooldown_hours: int = 24,
    ) -> dict[str, Any]:
        now = utcnow_iso()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts (
                    fuel_type, threshold_sek, station_id, enabled,
                    alert_type, drop_sek, window_days, cooldown_hours, created_at
                ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    fuel_type,
                    round(float(threshold_sek or 0.0), 3),
                    station_id,
                    alert_type,
                    round(float(drop_sek), 3) if drop_sek is not None else None,
                    int(window_days) if window_days is not None else None,
                    int(cooldown_hours),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_alert(self, alert_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"threshold_sek", "drop_sek", "window_days", "cooldown_hours", "enabled"}
        fields: dict[str, Any] = {}
        for k, v in updates.items():
            if k not in allowed or v is None:
                continue
            if k in ("threshold_sek", "drop_sek"):
                fields[k] = round(float(v), 3)
            elif k in ("window_days", "cooldown_hours"):
                fields[k] = int(v)
            elif k == "enabled":
                fields[k] = int(bool(v))
        if not fields:
            with self._conn() as conn:
                row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
                return dict(row) if row else None
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as conn:
            cur = conn.execute(f"UPDATE alerts SET {sets} WHERE id = ?", (*fields.values(), alert_id))
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
            return dict(row)

    def delete_alert(self, alert_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM alerts WHERE id = ?", (alert_id,))
            return cur.rowcount > 0

    def record_alert_event(
        self,
        alert_id: int,
        station_id: str,
        station_name: str,
        fuel_type: str,
        price_sek: float,
        provider: str,
        delivery_status: str = "pending",
        *,
        reference_price_sek: float | None = None,
        drop_sek: float | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                "UPDATE alerts SET last_triggered_at = ?, last_triggered_price = ? WHERE id = ?",
                (now, round(price_sek, 3), alert_id),
            )
            cur = conn.execute(
                """
                INSERT INTO alert_events (
                    alert_id, station_id, station_name, fuel_type, price_sek,
                    provider, triggered_at, delivery_status, delivery_attempts,
                    reference_price_sek, drop_sek, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    alert_id,
                    station_id,
                    station_name,
                    fuel_type,
                    round(price_sek, 3),
                    provider,
                    now,
                    delivery_status,
                    round(float(reference_price_sek), 3) if reference_price_sek is not None else None,
                    round(float(drop_sek), 3) if drop_sek is not None else None,
                    message,
                ),
            )
            row = conn.execute("SELECT * FROM alert_events WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def list_pending_alert_events(self, max_attempts: int = 5, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM alert_events
                WHERE delivery_status IN ('pending', 'failed')
                  AND delivery_attempts < ?
                ORDER BY id ASC LIMIT ?
                """,
                (max_attempts, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def record_alert_channel(
        self, event_id: int, channel: str, ok: bool, error: str | None,
        targets: tuple[str, ...],
    ) -> str:
        with self._conn() as conn:
            row = conn.execute("SELECT delivery_channels FROM alert_events WHERE id = ?", (event_id,)).fetchone()
            if row is None:
                return "skipped"
            states = json.loads(row["delivery_channels"])
            attempts = states.get(channel, {}).get("attempts", 0) + 1
            states[channel] = {"sent": ok, "attempts": attempts, "error": None if ok else error or "delivery_failed"}
            active = [states.get(target, {}) for target in targets]
            complete = all(target.get("sent") for target in active)
            status = "sent" if complete else "failed"
            retry_counts = [target.get("attempts", 0) for target in active if not target.get("sent")]
            count = min(retry_counts) if retry_counts else max(target["attempts"] for target in active)
            errors = "; ".join(f"{key}:{state['error']}" for key, state in states.items() if state.get("error"))
            conn.execute(
                """UPDATE alert_events SET delivery_channels = ?, delivery_status = ?,
                   delivery_attempts = ?, last_delivery_error = ?, delivered_at = ?
                   WHERE id = ?""",
                (json.dumps(states), status, count, errors or None, utcnow_iso() if complete else None, event_id),
            )
            return status

    def list_alert_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM alert_events ORDER BY triggered_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Discount rules ---
    def list_discount_rules(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT data_json, updated_at FROM discount_rules ORDER BY id").fetchall()
            out = []
            for r in rows:
                item = json.loads(r["data_json"])
                item["updated_at"] = r["updated_at"]
                out.append(item)
            return out

    def upsert_discount_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        clean = {k: v for k, v in rule.items() if k != "updated_at"}
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO discount_rules (id, data_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at
                """,
                (clean["id"], json.dumps(clean, ensure_ascii=False), now),
            )
        clean["updated_at"] = now
        return clean

    def delete_discount_rule(self, rule_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM discount_rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def record_discount_check(
        self, source_url: str, status_code: int | None, content_hash: str | None, error: str | None = None
    ) -> bool:
        now = utcnow_iso()
        with self._conn() as conn:
            last = conn.execute(
                "SELECT content_hash FROM discount_checks WHERE source_url = ? ORDER BY id DESC LIMIT 1",
                (source_url,),
            ).fetchone()
            changed = bool(content_hash and last and last["content_hash"] and last["content_hash"] != content_hash)
            conn.execute(
                """
                INSERT INTO discount_checks (source_url, status_code, content_hash, changed, error, checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source_url, status_code, content_hash, int(changed), error, now),
            )
            return changed

    def list_discount_checks(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM discount_checks ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Cached OSRM road distances ---
    def get_road_distances(self, origin_key: str) -> dict[str, dict[str, float]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT station_id, road_km, duration_min FROM road_distances WHERE origin_key = ?",
                (origin_key,),
            ).fetchall()
            return {
                r["station_id"]: {"road_km": float(r["road_km"]), "duration_min": float(r["duration_min"])}
                for r in rows
            }

    def upsert_road_distance(self, origin_key: str, station_id: str, road_km: float, duration_min: float) -> None:
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO road_distances (origin_key, station_id, road_km, duration_min, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(origin_key, station_id) DO UPDATE SET
                    road_km = excluded.road_km,
                    duration_min = excluded.duration_min,
                    updated_at = excluded.updated_at
                """,
                (origin_key, station_id, round(road_km, 2), round(duration_min, 1), now),
            )

    def prune_stations_outside_radius(self, center_lat: float, center_lon: float, max_km: float) -> int:
        from .matcher import haversine_km
        removed = 0
        with self._conn() as conn:
            rows = conn.execute("SELECT id, lat, lon, is_favourite FROM stations").fetchall()
            for r in rows:
                if r["is_favourite"]:
                    continue
                if haversine_km(center_lat, center_lon, r["lat"], r["lon"]) > max_km:
                    conn.execute("DELETE FROM stations WHERE id = ?", (r["id"],))
                    removed += 1
            return removed

    # --- Fuel Log (fill_ups) ---
    def list_fill_ups(self, vehicle_id: int | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if vehicle_id is not None:
                rows = conn.execute(
                    "SELECT * FROM fill_ups WHERE vehicle_id = ? ORDER BY filled_at DESC, id DESC",
                    (vehicle_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM fill_ups ORDER BY filled_at DESC, id DESC").fetchall()
            return [_row_to_fill_up(r) for r in rows]

    def get_fill_up(self, entry_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM fill_ups WHERE id = ?", (entry_id,)).fetchone()
            return _row_to_fill_up(row) if row else None

    def find_duplicate_fill_up(
        self,
        filled_at: str,
        station_name: str,
        litres: float,
        total_paid_sek: float,
        exclude_id: int | None = None,
        *,
        vehicle_id: int | None = None,
        is_sample: bool = False,
    ) -> bool:
        timestamp = parse_fill_dt(filled_at)
        if timestamp is None:
            return False
        day = timestamp.astimezone(STOCKHOLM_TZ).date()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT filled_at FROM fill_ups
                WHERE vehicle_id IS ? AND is_sample = ? AND (? IS NULL OR id != ?)
                  AND lower(station_name) = lower(?)
                  AND abs(litres - ?) < 0.02 AND abs(total_paid_sek - ?) < 0.05""",
                (vehicle_id, int(is_sample), exclude_id, exclude_id, station_name, litres, total_paid_sek),
            )
            for row in rows:
                existing = parse_fill_dt(row["filled_at"])
                if existing and existing.astimezone(STOCKHOLM_TZ).date() == day:
                    return True
            return False

    def create_fill_up(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO fill_ups (
                    filled_at, station_id, station_name, brand, fuel_type,
                    odometer_km, litres, pump_price_sek, discount_sek,
                    effective_price_sek, total_paid_sek, is_full_tank,
                    missed_previous, notes, is_sample, vehicle_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["filled_at"],
                    data.get("station_id"),
                    data.get("station_name", ""),
                    data.get("brand", ""),
                    data.get("fuel_type", "bensin_95"),
                    data.get("odometer_km"),
                    round(float(data["litres"]), 2),
                    round(float(data["pump_price_sek"]), 3),
                    round(float(data.get("discount_sek", 0.0)), 2),
                    round(float(data["effective_price_sek"]), 3),
                    round(float(data["total_paid_sek"]), 2),
                    int(bool(data.get("is_full_tank", True))),
                    int(bool(data.get("missed_previous", False))),
                    data.get("notes", ""),
                    int(bool(data.get("is_sample", False))),
                    data.get("vehicle_id"),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM fill_ups WHERE id = ?", (cur.lastrowid,)).fetchone()
            fill_up = _row_to_fill_up(row)
            if self.sync_fuel_expense is not None:
                self.sync_fuel_expense(conn, fill_up, utcnow_iso())
            return fill_up

    def update_fill_up(self, entry_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "filled_at", "station_id", "station_name", "brand", "fuel_type",
            "odometer_km", "litres", "pump_price_sek", "discount_sek",
            "effective_price_sek", "total_paid_sek", "is_full_tank",
            "missed_previous", "notes", "vehicle_id",
        }
        fields = {k: v for k, v in updates.items() if k in allowed}
        if not fields:
            return None
        for b in ("is_full_tank", "missed_previous"):
            if b in fields:
                fields[b] = int(bool(fields[b]))
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as conn:
            cur = conn.execute(f"UPDATE fill_ups SET {sets} WHERE id = ?", (*fields.values(), entry_id))
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM fill_ups WHERE id = ?", (entry_id,)).fetchone()
            fill_up = _row_to_fill_up(row)
            if self.sync_fuel_expense is not None:
                self.sync_fuel_expense(conn, fill_up, utcnow_iso())
            return fill_up

    def delete_fill_up(self, entry_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM fill_ups WHERE id = ?", (entry_id,))
            return cur.rowcount > 0

    def delete_sample_fill_ups(self) -> int:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM fill_ups WHERE is_sample = 1")
            return cur.rowcount

    def get_local_daily_avg_map(self) -> dict[tuple[str, str], float]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                WITH ranked AS (
                    SELECT substr(recorded_at, 1, 10) AS day, fuel_type, price_sek,
                           ROW_NUMBER() OVER (
                               PARTITION BY substr(recorded_at, 1, 10), fuel_type, station_id
                               ORDER BY COALESCE(source_updated_at, recorded_at) DESC, id DESC
                           ) AS rank
                    FROM price_history WHERE is_suspect = 0 AND price_kind = 'pump'
                )
                SELECT day, fuel_type, AVG(price_sek) AS avg_p
                FROM ranked WHERE rank = 1 GROUP BY day, fuel_type
                """
            ).fetchall()
            return {(r["day"], r["fuel_type"]): float(r["avg_p"]) for r in rows}

    # --- Historical Benchmarks & Macro Context ---
    def upsert_benchmark_rows(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self._conn() as conn:
            conn.executemany(
                """
                INSERT INTO benchmark_history (
                    source, series_kind, fuel_type, obs_date, price_sek,
                    price_excl_vat_sek, tax_share_pct, currency_orig,
                    fx_rate_to_sek, is_anomaly, fetched_at
                ) VALUES (
                    :source, :series_kind, :fuel_type, :obs_date, :price_sek,
                    :price_excl_vat_sek, :tax_share_pct, :currency_orig,
                    :fx_rate_to_sek, :is_anomaly, :fetched_at
                )
                ON CONFLICT(source, fuel_type, obs_date) DO UPDATE SET
                    series_kind = excluded.series_kind,
                    price_sek = excluded.price_sek,
                    price_excl_vat_sek = COALESCE(excluded.price_excl_vat_sek, benchmark_history.price_excl_vat_sek),
                    tax_share_pct = COALESCE(excluded.tax_share_pct, benchmark_history.tax_share_pct),
                    currency_orig = excluded.currency_orig,
                    fx_rate_to_sek = COALESCE(excluded.fx_rate_to_sek, benchmark_history.fx_rate_to_sek),
                    is_anomaly = excluded.is_anomaly,
                    fetched_at = excluded.fetched_at
                """,
                rows,
            )
            return len(rows)

    def update_benchmark_tax_fields(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self._conn() as conn:
            conn.executemany(
                """
                UPDATE benchmark_history
                SET price_excl_vat_sek = :price_excl_vat_sek,
                    tax_share_pct = :tax_share_pct
                WHERE source = :source AND fuel_type = :fuel_type AND obs_date = :obs_date
                """,
                rows,
            )
            return len(rows)

    def set_benchmark_anomalies(self, updates: list[tuple[int, str, str, str]]) -> None:
        """Update is_anomaly flag for (flag, source, fuel_type, obs_date) tuples."""
        if not updates:
            return
        with self._conn() as conn:
            conn.executemany(
                """
                UPDATE benchmark_history
                SET is_anomaly = ?
                WHERE source = ? AND fuel_type = ? AND obs_date = ?
                """,
                updates,
            )

    def get_benchmark_series(
        self,
        fuel_type: str,
        source: str | None = None,
        since_date: str | None = None,
        include_anomalies: bool = False,
        latest: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["fuel_type = ?"]
        params: list[Any] = [fuel_type]
        if source:
            clauses.append("source = ?")
            params.append(source)
        if since_date:
            clauses.append("obs_date >= ?")
            params.append(since_date)
        if not include_anomalies:
            clauses.append("is_anomaly = 0")
        order = "ASC" if latest is None else "DESC LIMIT ?"
        if latest is not None:
            params.append(latest)
        sql = (
            "SELECT source, series_kind, fuel_type, obs_date, price_sek, "
            "price_excl_vat_sek, tax_share_pct, currency_orig, fx_rate_to_sek, is_anomaly "
            f"FROM benchmark_history WHERE {' AND '.join(clauses)} "
            f"ORDER BY obs_date {order}"
        )
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in (rows if latest is None else reversed(rows))]

    def get_benchmark_sync_state(self, source: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if source:
                row = conn.execute("SELECT * FROM benchmark_sync_state WHERE source = ?", (source,)).fetchone()
                return [dict(row)] if row else []
            rows = conn.execute("SELECT * FROM benchmark_sync_state ORDER BY source").fetchall()
            return [dict(r) for r in rows]

    def get_benchmark_latest_date(self, source: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(obs_date) AS mx FROM benchmark_history WHERE source = ?",
                (source,),
            ).fetchone()
            return row["mx"] if row and row["mx"] else None

    def get_benchmark_row_count(self, source: str) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM benchmark_history WHERE source = ?",
                (source,),
            ).fetchone()
            return int(row["c"]) if row else 0

    def upsert_benchmark_sync_state(
        self,
        source: str,
        *,
        resolved_url: str | None = None,
        etag_or_lastmod: str | None = None,
        latest_obs_date: str | None = None,
        row_count: int | None = None,
        ok: bool = True,
        error: str | None = None,
    ) -> None:
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO benchmark_sync_state (
                    source, resolved_url, etag_or_lastmod, latest_obs_date,
                    row_count, last_checked_at, last_success_at, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    resolved_url = COALESCE(excluded.resolved_url, benchmark_sync_state.resolved_url),
                    etag_or_lastmod = COALESCE(excluded.etag_or_lastmod, benchmark_sync_state.etag_or_lastmod),
                    latest_obs_date = COALESCE(excluded.latest_obs_date, benchmark_sync_state.latest_obs_date),
                    row_count = CASE WHEN ? IS NOT NULL THEN excluded.row_count ELSE benchmark_sync_state.row_count END,
                    last_checked_at = excluded.last_checked_at,
                    last_success_at = CASE WHEN excluded.last_error IS NULL THEN excluded.last_checked_at ELSE benchmark_sync_state.last_success_at END,
                    last_error = excluded.last_error
                """,
                (
                    source,
                    resolved_url,
                    etag_or_lastmod,
                    latest_obs_date,
                    int(row_count) if row_count is not None else 0,
                    now,
                    now if ok else None,
                    error,
                    row_count,
                ),
            )

    def upsert_macro_rows(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self._conn() as conn:
            conn.executemany(
                """
                INSERT INTO macro_history (series, obs_date, value, source, fetched_at)
                VALUES (:series, :obs_date, :value, :source, :fetched_at)
                ON CONFLICT(series, obs_date) DO UPDATE SET
                    value = excluded.value,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                rows,
            )
            return len(rows)

    def get_macro_series(self, series: str, since_date: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if since_date:
                rows = conn.execute(
                    "SELECT obs_date, value, source FROM macro_history WHERE series = ? AND obs_date >= ? ORDER BY obs_date ASC",
                    (series, since_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT obs_date, value, source FROM macro_history WHERE series = ? ORDER BY obs_date ASC",
                    (series,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_local_pump_history_daily(
        self, fuel_type: str, since_date: str | None = None, station_id: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["h.fuel_type = ?", "h.is_suspect = 0", "h.price_kind = 'pump'"]
        params: list[Any] = [fuel_type]
        if since_date:
            clauses.append("substr(h.recorded_at, 1, 10) >= ?")
            params.append(since_date)
        if station_id:
            clauses.append("h.station_id = ?")
            params.append(station_id)
        sql = (
            "WITH ranked AS (SELECT substr(h.recorded_at, 1, 10) AS day, h.price_sek, "
            "ROW_NUMBER() OVER (PARTITION BY substr(h.recorded_at, 1, 10), h.station_id "
            "ORDER BY COALESCE(h.source_updated_at, h.recorded_at) DESC, h.id DESC) AS rank "
            f"FROM price_history h WHERE {' AND '.join(clauses)}) "
            "SELECT day, ROUND(AVG(price_sek), 3) AS avg_price, "
            "ROUND(MIN(price_sek), 3) AS min_price, ROUND(MAX(price_sek), 3) AS max_price, "
            "COUNT(*) AS samples FROM ranked WHERE rank = 1 GROUP BY day ORDER BY day ASC"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_fill_ups_for_chart(self, fuel_type: str, since_date: str | None = None) -> list[dict[str, Any]]:
        clauses = ["fuel_type = ?", "is_sample = 0"]
        params: list[Any] = [fuel_type]
        if since_date:
            clauses.append("substr(filled_at, 1, 10) >= ?")
            params.append(since_date)
        sql = (
            "SELECT substr(filled_at, 1, 10) AS day, station_name, brand, "
            "pump_price_sek, effective_price_sek, litres "
            f"FROM fill_ups WHERE {' AND '.join(clauses)} "
            "ORDER BY filled_at ASC"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    # ---- Vehicle catalog (strictly separate from user_vehicles) ----

    def count_vehicle_catalog(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM vehicle_catalog").fetchone()
            return int(row["c"]) if row else 0

    @staticmethod
    def _make_catalog_key(r: dict[str, Any]) -> str:
        return (
            f"{(r.get('make_slug') or '').strip().lower()}|"
            f"{(r.get('model') or '').strip().lower()}|"
            f"{(r.get('variant') or '').strip().lower()}|"
            f"{r.get('year_from') or ''}"
        )

    def replace_vehicle_catalog(self, rows: list[dict[str, Any]], *, source: str = "cardata.wiki", source_version: str = "") -> int:
        """Atomically refresh catalog rows without affecting user_vehicles or overrides."""
        with self._conn() as conn:
            conn.execute("DELETE FROM vehicle_catalog")
            if not rows:
                return 0
            payload = [
                (
                    self._make_catalog_key(r),
                    source,
                    source_version,
                    r.get("make_slug", ""),
                    r.get("make", ""),
                    r.get("model", ""),
                    r.get("variant", ""),
                    r.get("year_from"),
                    r.get("year_to"),
                    r.get("body_type", ""),
                    r.get("fuel_type", "unknown"),
                    r.get("displacement_cc"),
                    r.get("cylinders"),
                    r.get("power_kw"),
                    r.get("power_hp"),
                    r.get("torque_nm"),
                    r.get("transmission", ""),
                    r.get("gears"),
                    r.get("drivetrain", ""),
                    r.get("tank_litres"),
                    r.get("cons_combined_l100"),
                    r.get("cons_urban_l100"),
                    r.get("cons_extra_urban_l100"),
                    r.get("cons_cycle", ""),
                    r.get("co2_g_km"),
                    r.get("emissions_standard", ""),
                    r.get("battery_kwh"),
                    r.get("electric_range_km"),
                    r.get("weight_kg"),
                    r.get("boot_litres"),
                )
                for r in rows
            ]
            conn.executemany(
                """
                INSERT INTO vehicle_catalog (
                    catalog_key, source, source_version, make_slug, make, model, variant,
                    year_from, year_to, body_type, fuel_type, displacement_cc,
                    cylinders, power_kw, power_hp, torque_nm, transmission,
                    gears, drivetrain, tank_litres, cons_combined_l100,
                    cons_urban_l100, cons_extra_urban_l100, cons_cycle,
                    co2_g_km, emissions_standard, battery_kwh,
                    electric_range_km, weight_kg, boot_litres
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
            return len(payload)

    def get_vehicle_catalog_by_key(self, catalog_key: str) -> dict[str, Any] | None:
        if not catalog_key:
            return None
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM vehicle_catalog WHERE catalog_key = ? LIMIT 1", (catalog_key,)).fetchone()
            return dict(row) if row else None

    def list_vehicle_makes(self, q: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if q and q.strip():
            clauses.append("LOWER(make) LIKE ?")
            params.append(f"%{q.strip().lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT make_slug, make, COUNT(DISTINCT model) AS models, COUNT(*) AS variants "
            f"FROM vehicle_catalog {where} "
            "GROUP BY make_slug, make ORDER BY LOWER(make) ASC"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_vehicle_models(self, make_slug: str, year: int | None = None, q: str | None = None) -> list[dict[str, Any]]:
        clauses = ["make_slug = ?"]
        params: list[Any] = [make_slug.strip().lower()]
        if year is not None:
            clauses.append("(year_from IS NULL OR year_from <= ?)")
            clauses.append("(year_to IS NULL OR year_to >= ?)")
            params.extend([year, year])
        if q and q.strip():
            clauses.append("LOWER(model) LIKE ?")
            params.append(f"%{q.strip().lower()}%")
        sql = (
            "SELECT model, COUNT(*) AS variants, MIN(year_from) AS year_min, "
            "MAX(COALESCE(year_to, 2027)) AS year_max "
            f"FROM vehicle_catalog WHERE {' AND '.join(clauses)} "
            "GROUP BY model ORDER BY LOWER(model) ASC"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_vehicle_years(self, make_slug: str, model: str) -> list[int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT year_from, year_to FROM vehicle_catalog WHERE make_slug = ? AND model = ?",
                (make_slug.strip().lower(), model),
            ).fetchall()
        max_cap = datetime.now(timezone.utc).year + 1
        years: set[int] = set()
        for r in rows:
            yf = r["year_from"]
            yt = r["year_to"]
            if not yf:
                continue
            end_y = min(yt if yt else max_cap, max_cap)
            if end_y < yf:
                end_y = yf
            for y in range(int(yf), int(end_y) + 1):
                years.add(y)
        return sorted(years, reverse=True)

    def list_vehicle_variants(
        self,
        make_slug: str,
        model: str,
        *,
        year: int | None = None,
        fuel_type: str | None = None,
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        clauses = ["make_slug = ?", "model = ?"]
        params: list[Any] = [make_slug.strip().lower(), model]
        if year is not None:
            clauses.append("(year_from IS NULL OR year_from <= ?)")
            clauses.append("(year_to IS NULL OR year_to >= ?)")
            params.extend([year, year])
        if fuel_type and fuel_type != "all":
            clauses.append("fuel_type = ?")
            params.append(fuel_type)
        params.append(max(1, min(limit, 300)))
        sql = (
            f"SELECT * FROM vehicle_catalog WHERE {' AND '.join(clauses)} "
            "ORDER BY year_from DESC, LOWER(variant) ASC LIMIT ?"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def search_vehicle_catalog(self, q: str, *, fuel_type: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        tokens = [t.lower() for t in (q or "").strip().split() if t]
        if not tokens:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        for tok in tokens[:5]:
            if tok.isdigit() and len(tok) == 4:
                yr = int(tok)
                clauses.append("((year_from IS NULL OR year_from <= ?) AND (year_to IS NULL OR year_to >= ?))")
                params.extend([yr, yr])
            else:
                clauses.append("(LOWER(make) LIKE ? OR LOWER(model) LIKE ? OR LOWER(variant) LIKE ?)")
                like = f"%{tok}%"
                params.extend([like, like, like])
        if fuel_type and fuel_type != "all":
            clauses.append("fuel_type = ?")
            params.append(fuel_type)
        params.append(max(1, min(limit, 100)))
        sql = (
            f"SELECT * FROM vehicle_catalog WHERE {' AND '.join(clauses)} "
            "ORDER BY year_from DESC, (tank_litres IS NOT NULL) DESC, (cons_combined_l100 IS NOT NULL) DESC, LOWER(make) ASC "
            "LIMIT ?"
        )
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_vehicle_catalog_item(self, catalog_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM vehicle_catalog WHERE id = ?", (catalog_id,)).fetchone()
            return dict(row) if row else None

    # ---- User saved vehicles (persistent across catalog updates) ----

    @staticmethod
    def _row_to_user_vehicle(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_active"] = bool(d.get("is_active"))
        d["is_custom"] = bool(d.get("is_custom"))
        try:
            d["overrides"] = json.loads(d.pop("overrides_json") or "{}")
        except (TypeError, ValueError):
            d["overrides"] = {}
        return d

    def list_user_vehicles(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM user_vehicles ORDER BY is_active DESC, updated_at DESC, id ASC"
            ).fetchall()
            return [self._row_to_user_vehicle(r) for r in rows]

    def get_user_vehicle(self, vehicle_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM user_vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            return self._row_to_user_vehicle(row) if row else None

    def create_user_vehicle(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        make_active = 1 if data.get("is_active") else 0
        with self._conn() as conn:
            existing_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM user_vehicles").fetchone()["c"])
            if existing_cnt == 0:
                make_active = 1
            if make_active:
                conn.execute("UPDATE user_vehicles SET is_active = 0")
            cur = conn.execute(
                """
                INSERT INTO user_vehicles (
                    nickname, catalog_id, catalog_key, is_active, is_custom, make, model, year, variant,
                    body_type, fuel_type, tank_litres, tank_source, cons_combined_l100,
                    cons_combined_source, cons_urban_l100, cons_extra_urban_l100,
                    cons_real_l100, cons_real_source, cons_cycle, co2_g_km,
                    emissions_standard, displacement_cc, cylinders, power_kw, power_hp,
                    torque_nm, transmission, gears, drivetrain, battery_kwh,
                    electric_range_km, weight_kg, boot_litres, annual_distance_km,
                    current_fuel_level_pct, desired_fill_l, overrides_json, notes,
                    current_odometer_km, purchase_date, purchase_price_sek,
                    estimated_value_sek, estimated_value_updated_at,
                    ownership_type, monthly_lease_sek, reg_number, engine_label,
                    created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    data.get("nickname", ""),
                    data.get("catalog_id"),
                    data.get("catalog_key", ""),
                    make_active,
                    1 if data.get("is_custom") else 0,
                    data["make"],
                    data["model"],
                    data.get("year"),
                    data.get("variant", ""),
                    data.get("body_type", ""),
                    data.get("fuel_type", "petrol"),
                    data.get("tank_litres"),
                    data.get("tank_source", "missing"),
                    data.get("cons_combined_l100"),
                    data.get("cons_combined_source", "missing"),
                    data.get("cons_urban_l100"),
                    data.get("cons_extra_urban_l100"),
                    data.get("cons_real_l100"),
                    data.get("cons_real_source", ""),
                    data.get("cons_cycle", ""),
                    data.get("co2_g_km"),
                    data.get("emissions_standard", ""),
                    data.get("displacement_cc"),
                    data.get("cylinders"),
                    data.get("power_kw"),
                    data.get("power_hp"),
                    data.get("torque_nm"),
                    data.get("transmission", ""),
                    data.get("gears"),
                    data.get("drivetrain", ""),
                    data.get("battery_kwh"),
                    data.get("electric_range_km"),
                    data.get("weight_kg"),
                    data.get("boot_litres"),
                    float(data.get("annual_distance_km", 15000.0)),
                    float(data.get("current_fuel_level_pct", 25.0)),
                    data.get("desired_fill_l"),
                    json.dumps(data.get("overrides") or {}, ensure_ascii=False),
                    data.get("notes", ""),
                    data.get("current_odometer_km"),
                    data.get("purchase_date"),
                    data.get("purchase_price_sek"),
                    data.get("estimated_value_sek"),
                    data.get("estimated_value_updated_at"),
                    data.get("ownership_type") or "owned",
                    data.get("monthly_lease_sek"),
                    data.get("reg_number") or "",
                    data.get("engine_label") or "",
                    now,
                    now,
                ),
            )
            vid = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM user_vehicles WHERE id = ?", (vid,)).fetchone()
            return self._row_to_user_vehicle(row)

    def update_user_vehicle(self, vehicle_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "nickname", "make", "model", "year", "variant", "body_type", "fuel_type",
            "tank_litres", "tank_source", "cons_combined_l100", "cons_combined_source",
            "cons_urban_l100", "cons_extra_urban_l100", "cons_real_l100", "cons_real_source",
            "cons_cycle", "co2_g_km", "emissions_standard", "displacement_cc", "cylinders",
            "power_kw", "power_hp", "torque_nm", "transmission", "gears", "drivetrain",
            "battery_kwh", "electric_range_km", "weight_kg", "boot_litres",
            "annual_distance_km", "current_fuel_level_pct", "desired_fill_l", "notes",
            "current_odometer_km", "purchase_date", "purchase_price_sek",
            "estimated_value_sek", "estimated_value_updated_at",
            "ownership_type", "monthly_lease_sek", "reg_number", "engine_label",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k == "overrides":
                sets.append("overrides_json = ?")
                params.append(json.dumps(v or {}, ensure_ascii=False))
            elif k in allowed:
                sets.append(f"{k} = ?")
                params.append(v)
        if not sets:
            return self.get_user_vehicle(vehicle_id)
        sets.append("updated_at = ?")
        params.append(utcnow_iso())
        params.append(vehicle_id)
        with self._conn() as conn:
            cur = conn.execute(f"UPDATE user_vehicles SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM user_vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            return self._row_to_user_vehicle(row) if row else None

    def set_active_user_vehicle(self, vehicle_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM user_vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            if not row:
                return None
            conn.execute("UPDATE user_vehicles SET is_active = 0")
            conn.execute("UPDATE user_vehicles SET is_active = 1, updated_at = ? WHERE id = ?", (utcnow_iso(), vehicle_id))
            updated = conn.execute("SELECT * FROM user_vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            return self._row_to_user_vehicle(updated) if updated else None

    def delete_user_vehicle(self, vehicle_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT is_active FROM user_vehicles WHERE id = ?", (vehicle_id,)).fetchone()
            if not row:
                return False
            if conn.execute("SELECT 1 FROM fill_ups WHERE vehicle_id = ? LIMIT 1", (vehicle_id,)).fetchone():
                raise VehicleHasFillUps("This vehicle has fuel history. Keep it to preserve your records.")
            was_active = bool(row["is_active"])
            conn.execute("DELETE FROM user_vehicles WHERE id = ?", (vehicle_id,))
            if was_active:
                nxt = conn.execute("SELECT id FROM user_vehicles ORDER BY updated_at DESC, id ASC LIMIT 1").fetchone()
                if nxt:
                    conn.execute("UPDATE user_vehicles SET is_active = 1 WHERE id = ?", (nxt["id"],))
            return True
