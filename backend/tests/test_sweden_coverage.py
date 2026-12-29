"""Tests for nationwide Swedish fuel price coverage (Option A — strict $0 extra cost)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.providers.here_fuel import HereFuelProvider
from app.sweden_coverage import (
    SWEDEN_HERE_TILES,
    parse_overpass_elements,
    resolve_station_price,
)
from app.sweden_geo import SwedenGeoIndex


def _make_client(tmp_path: Path, *, here_enabled: bool = True) -> TestClient:
    cfg = Settings(
        data_dir=tmp_path,
        db_path=tmp_path / "test_sweden.db",
        enable_scheduler=False,
        seed_sample_data=False,
        strict_outbound_urls=False,
        here_enabled=here_enabled,
        here_api_key="test-key",
    )
    db = Database(cfg.db_path)
    return TestClient(create_app(app_settings=cfg, db=db))


def test_geojson_boundaries_and_point_in_polygon():
    geo = SwedenGeoIndex()
    assert len(geo.regions) == 21
    assert len(geo.municipalities) == 290

    # Halmstad, Stockholm, Göteborg, Malmö, Kiruna
    r, m = geo.locate(56.6745, 12.8578)
    assert r == "13" and m == "1380"
    r, m = geo.locate(59.3293, 18.0686)
    assert r == "01" and m == "0180"
    r, m = geo.locate(57.7089, 11.9746)
    assert r == "14" and m == "1480"
    r, m = geo.locate(55.6050, 13.0038)
    assert r == "12" and m == "1280"
    r, m = geo.locate(67.8558, 20.2253)
    assert r == "25" and m == "2584"


def test_here_bbox_sweden_only_and_new_fuel_codes():
    prov = HereFuelProvider("dummy")
    payload = {
        "stations": [
            {
                "id": "swe-1",
                "name": "OKQ8 HALMSTAD",
                "brand": "OKQ8",
                "address": {"label": "Testgatan 1", "countryCode": "SWE"},
                "position": {"lat": 56.67, "lng": 12.86},
                "prices": [
                    {"fuelType": "53", "price": 18.29, "currency": "SEK"},
                    {"fuelType": "55", "price": 22.99, "currency": "SEK"},
                    {"fuelType": "71", "price": 12.50, "currency": "SEK"},
                ],
            },
            {
                "id": "dnk-1",
                "name": "Danish Station",
                "brand": "Circle K",
                "address": {"label": "Copenhagen", "countryCode": "DNK"},
                "position": {"lat": 55.67, "lng": 12.56},
                "prices": [{"fuelType": "54", "price": 14.50, "currency": "DKK"}],
            },
        ]
    }
    parsed = prov._parse_stations(payload, sweden_only=True)
    assert len(parsed) == 1
    assert parsed[0].provider_id == "swe-1"
    fuels = {p.fuel_type for p in parsed[0].prices}
    assert fuels == {"bensin_95", "diesel_plus", "adblue"}


def test_six_tier_honest_price_resolution():
    now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    fresh_ts = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    stale_ts = (now - timedelta(hours=40)).isoformat().replace("+00:00", "Z")

    r1 = resolve_station_price(
        live_price={"price_sek": 18.19, "provider": "here_fuel", "price_kind": "pump", "source_updated_at": fresh_ts, "is_suspect": False},
        chain_price=18.34, national_price=18.24, national_date="2026-12-21", now=now,
    )
    assert r1["quality"] == "reported" and r1["price_sek"] == 18.19

    r2 = resolve_station_price(
        live_price={"price_sek": 18.19, "provider": "here_fuel", "price_kind": "pump", "source_updated_at": stale_ts, "is_suspect": False},
        chain_price=18.34, national_price=18.24, national_date="2026-12-21", now=now,
    )
    assert r2["quality"] == "last_known"

    r3 = resolve_station_price(live_price=None, chain_price=18.34, national_price=18.24, national_date="2026-12-21", now=now)
    assert r3["quality"] == "chain_reference"

    r4 = resolve_station_price(live_price=None, chain_price=None, national_price=18.24, national_date="2026-12-21", now=now)
    assert r4["quality"] == "national_reference"

    r5 = resolve_station_price(live_price=None, chain_price=None, national_price=None, national_date=None, now=now)
    assert r5["quality"] == "unavailable"


def test_overpass_parsing_and_honest_regional_aggregation(tmp_path: Path):
    client = _make_client(tmp_path)
    sw = client.app.state.service.sweden_db
    elements = [
        {"type": "node", "id": 1001, "lat": 56.6745, "lon": 12.8578, "tags": {"amenity": "fuel", "brand": "INGO", "addr:street": "Olofdalsvägen", "addr:housenumber": "12", "fuel:octane_95": "yes", "fuel:diesel": "yes"}},
        {"type": "way", "id": 2002, "center": {"lat": 56.6750, "lon": 12.8600}, "tags": {"amenity": "fuel", "name": "Preem Halmstad", "fuel:e10": "yes", "opening_hours": "24/7"}},
    ]
    rows = parse_overpass_elements(elements, sw.geo)
    assert len(rows) == 2
    assert rows[0]["municipality_code"] == "1380"
    sw.upsert_osm_stations(rows)

    # Without enough live observations, municipal overview MUST NOT fabricate differences
    munis = client.get("/api/sweden/municipalities?fuel=bensin_95&q=Halmstad").json()["municipalities"]
    assert len(munis) == 1
    assert munis[0]["station_count"] == 2
    assert munis[0]["sample_stations"] == 0
    assert munis[0]["quality"] in ("national_reference", "chain_reference", "unavailable")

    # Enriched GeoJSON has all 21 counties
    geo = client.get("/api/sweden/geojson/regions?fuel=bensin_95").json()
    assert len(geo["features"]) == 21
    assert len(SWEDEN_HERE_TILES) == 9


def test_here_daily_budget_auto_suspension_and_settings(tmp_path: Path):
    client = _make_client(tmp_path)
    # Default daily sweep must be OFF for zero-cost safety
    ds = client.get("/api/data-sources/settings").json()
    assert ds["settings"]["sweden_daily_sweep_enabled"] is False
    assert ds["sweden_tile_count"] == 9
    assert ds["sweden_daily_sweep_monthly_calls"] == 270

    # Set daily limit to 0 -> refresh MUST auto-suspend cleanly without network call
    client.patch("/api/data-sources/settings", json={"here_daily_limit": 0})
    r = client.post("/api/sweden/refresh-region", json={"region_code": "13"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["quota_exhausted"] is True
