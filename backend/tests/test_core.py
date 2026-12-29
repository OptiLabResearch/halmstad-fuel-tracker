from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.db import Database
from app.matcher import haversine_km, match_existing_station, normalize_brand
from app.models import PriceObservation, is_price_suspect
from app.service import FuelTrackerService


def test_brand_normalization_and_distance():
    assert normalize_brand("CIRCLE K") == "Circle K"
    assert normalize_brand("", "St1 Halmstad") == "St1"
    assert normalize_brand("", "OKQ8 Frennarpsvägen") == "OKQ8"
    # Frösakull to Halmstad centrum ~7.4 km
    d = haversine_km(56.6525, 12.7422, 56.6745, 12.8578)
    assert 6.5 < d < 8.5


def test_station_matching_dedup():
    existing = [
        {
            "id": "circle-k-sondrum",
            "brand": "Circle K",
            "name": "Circle K Järnvägsleden",
            "address": "Söndrumsvägen 25, Halmstad",
            "lat": 56.6700,
            "lon": 12.8400,
            "google_place_id": "g1",
            "here_id": None,
            "tomtom_id": None,
        }
    ]
    m = match_existing_station(
        existing, "here_fuel", "h1", "Circle K", "CIRCLE K",
        "Söndrumsvägen 25, Halmstad, 302 37", 56.6702, 12.8401,
    )
    assert m is not None and m["id"] == "circle-k-sondrum"


def test_sanity_bounds_flag_mistagged_prices():
    assert is_price_suspect("bensin_95", 15.24) is True   # mis-tagged E85 in HERE feed
    assert is_price_suspect("bensin_95", 18.34) is False
    assert is_price_suspect("diesel", 22.29) is False
    assert is_price_suspect("e85", 15.59) is False
    assert is_price_suspect("hvo100", 31.11) is False


def test_google_tos_guardrail_no_persistence(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.upsert_station({
        "id": "s1", "name": "Test", "brand": "Tanka",
        "address": "Gatan 1", "lat": 56.67, "lon": 12.85,
    })
    db.upsert_price(
        station_id="s1",
        fuel_type="bensin_95",
        provider="google_places",
        price_sek=18.19,
        price_kind="pump",
        history_allowed=False,
    )
    assert db.get_persisted_prices() == []
    assert db.get_price_history("bensin_95") == []


def test_manual_report_savings_and_alerts(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        origin_lat=56.6525,
        origin_lon=12.7422,
        origin_label="Frösakull",
    )
    svc = FuelTrackerService(settings, Database(tmp_path / "svc.db"))
    svc.db.upsert_station({
        "id": "near", "name": "Nära Mack", "brand": "OKQ8",
        "address": "Frösakullsvägen 1", "lat": 56.6530, "lon": 12.7430,
    })
    svc.db.upsert_station({
        "id": "cheap", "name": "Billig Mack", "brand": "Tanka",
        "address": "Kristinehedsvägen 1", "lat": 56.6740, "lon": 12.8450,
    })
    svc.db.create_alert("bensin_95", 18.25)
    svc.submit_manual_report("near", "bensin_95", 18.80)
    svc.submit_manual_report("cheap", "bensin_95", 18.10)

    sav = svc.calculate_savings("bensin_95", tank_size_l=50, consumption_l_per_100km=6.5)
    assert sav["nearest_baseline"]["station_id"] == "near"
    assert sav["best_net"]["station_id"] == "cheap"
    assert sav["best_net"]["net_saving_vs_nearest_sek"] > 0

    events = svc.db.list_alert_events()
    assert len(events) == 1
    assert events[0]["station_id"] == "cheap"


def test_fastapi_endpoints(tmp_path: Path):
    from app.main import create_app
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(cfg, db=Database(tmp_path / "api.db"))
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health/ready").status_code == 200
        assert client.get("/api/dashboard").status_code == 200
        assert client.get("/api/providers").status_code == 200
        assert client.get("/api/openapi.json").status_code == 200


def test_tomtom_adapter_metadata_only():
    from app.providers.tomtom_places import TomTomPlacesProvider
    p = TomTomPlacesProvider(api_key="dummy-key", monthly_limit=200)
    assert p.is_configured() is True
    assert p.provides_prices is False
    assert p.price_endpoint_enabled is False
    assert "separate TomTom approval" in p.tos_note
    assert "commercial vehicles only" not in p.tos_note.lower()
