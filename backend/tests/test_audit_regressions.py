from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.db import Database
from app.discounts import DEFAULT_DISCOUNT_PROFILE, evaluate_station_discount, infer_station_type
from app.fuel_log import compute_fuel_analytics, filter_entries_by_period, solve_two_of_three
from app.main import create_app, parse_receipt_payload
from app.matcher import match_existing_station
from app.models import PriceObservation, ProviderFetchResult, StationCandidate
from app.net import OutboundPolicyError, validate_outbound_url
from app.providers.google_places import GooglePlacesProvider, parse_google_place_prices
from app.providers.here_fuel import HereFuelProvider
from app.providers.tomtom_places import TomTomPlacesProvider
from app.service import DISCOUNTS_SEED_PATH, FuelTrackerService, _sample_route_points_by_distance

STHLM = ZoneInfo("Europe/Stockholm")


# --- H01: Mixed naive/aware timestamps ---
def test_mixed_naive_and_aware_fill_dates():
    entries = [
        {"id": 1, "filled_at": "2026-10-01", "station_name": "INGO", "brand": "INGO",
         "fuel_type": "bensin_95", "odometer_km": 10000, "litres": 40.0,
         "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True},
        {"id": 2, "filled_at": "2026-10-15T14:30", "station_name": "Preem", "brand": "Preem",
         "fuel_type": "bensin_95", "odometer_km": 10500, "litres": 35.0,
         "effective_price_sek": 18.2, "total_paid_sek": 637.0, "is_full_tank": True},
        {"id": 3, "filled_at": "2026-10-30T10:00:00Z", "station_name": "OKQ8", "brand": "OKQ8",
         "fuel_type": "bensin_95", "odometer_km": 11000, "litres": 40.0,
         "effective_price_sek": 18.1, "total_paid_sek": 724.0, "is_full_tank": True},
    ]
    res = compute_fuel_analytics(entries)
    assert res["count"] == 3
    assert res["distance_km"] == 1000.0
    assert res["avg_consumption_l_per_10km"] == 0.75
    assert res["estimated_annual_spend_sek"] is not None


def test_stockholm_midnight_period_boundaries():
    entries = [
        {"id": 1, "filled_at": "2026-11-30T23:30:00Z"},  # 2026-12-01 00:30 CET -> December in Stockholm!
        {"id": 2, "filled_at": "2026-11-30T22:30:00Z"},  # 2026-11-30 23:30 CET -> November in Stockholm
    ]
    dec = filter_entries_by_period(entries, "month", now=datetime(2026, 12, 15, 12, 0, tzinfo=STHLM))
    assert [e["id"] for e in dec] == [1]


# --- M01, M02, M03: Fuel Log math & baseline ---
def test_inconsistent_three_values_and_rounded_zero_rejected():
    with pytest.raises(ValueError, match="Inconsistent"):
        solve_two_of_three(40, 20, 900)
    with pytest.raises(ValueError, match="greater than zero"):
        solve_two_of_three(None, 20, 0.01)


def test_decreasing_odo_resets_baseline():
    entries = [
        {"id": 1, "filled_at": "2026-10-01T10:00:00Z", "station_name": "A", "odometer_km": 10000,
         "litres": 40.0, "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True},
        # Invalid decreasing reading: must NOT become the baseline for id=3
        {"id": 2, "filled_at": "2026-10-10T10:00:00Z", "station_name": "A", "odometer_km": 9500,
         "litres": 40.0, "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True},
        {"id": 3, "filled_at": "2026-10-20T10:00:00Z", "station_name": "A", "odometer_km": 10500,
         "litres": 40.0, "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True},
    ]
    res = compute_fuel_analytics(entries)
    assert res["distance_km"] == 0.0
    assert res["avg_consumption_l_per_10km"] is None
    assert any(a["type"] == "odometer_decrease" for a in res["anomalies"])


def test_period_filtering_preserves_consumption_baseline():
    entries = [
        {"id": 1, "filled_at": "2026-11-25T10:00:00Z", "station_name": "A", "odometer_km": 10000,
         "litres": 40.0, "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True},
        {"id": 2, "filled_at": "2026-12-05T10:00:00Z", "station_name": "A", "odometer_km": 10500,
         "litres": 35.0, "effective_price_sek": 18.0, "total_paid_sek": 630.0, "is_full_tank": True},
    ]
    res = compute_fuel_analytics(entries, period="month", now=datetime(2026, 12, 10, 12, 0, tzinfo=STHLM))
    assert res["count"] == 1
    assert res["distance_km"] == 500.0
    assert res["avg_consumption_l_per_10km"] == 0.7


# --- H04: PATCH validation & calculations ---
def test_patch_recalculates_and_rejects_invalid(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(cfg, db=Database(tmp_path / "patch.db"))
    with TestClient(app) as client:
        r = client.post("/api/fuel-log", json={
            "filled_at": "2026-12-01T12:00",
            "station_name": "INGO",
            "litres": 40.0,
            "effective_price_sek": 20.0,
            "total_paid_sek": 800.0,
        })
        assert r.status_code == 200
        eid = r.json()["id"]

        # Changing only effective_price_sek must recalculate total_paid_sek to 760.0
        p = client.patch(f"/api/fuel-log/{eid}", json={"effective_price_sek": 19.0})
        assert p.status_code == 200
        body = p.json()
        assert body["total_paid_sek"] == 760.0
        assert body["effective_price_sek"] == 19.0

        # Contradictory 3-value patch rejected
        bad = client.patch(f"/api/fuel-log/{eid}", json={
            "litres": 40.0, "effective_price_sek": 20.0, "total_paid_sek": 900.0,
        })
        assert bad.status_code == 400


# --- H02: Atomic quota reservation ---
def test_quota_concurrent_last_call(tmp_path: Path):
    db = Database(tmp_path / "quota.db")
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, here_enabled=True, here_api_key="dummy-here", here_monthly_limit=25)
    svc = FuelTrackerService(cfg, db=db)
    # Seed 24 calls against both the daily and monthly cap
    db.try_reserve_quota("here_fuel", 24, limit=25)

    async def fake_fetch(lat, lon, radius_m, client=None):
        await asyncio.sleep(0.05)
        return ProviderFetchResult(provider="here_fuel", ok=True, api_calls=1, api_calls_dispatched=1)

    svc.providers["here_fuel"].fetch = fake_fetch  # type: ignore[method-assign]

    async def run_both():
        return await asyncio.gather(
            svc.refresh_provider("here_fuel"),
            svc.refresh_provider("here_fuel"),
        )

    r1, r2 = asyncio.run(run_both())
    assert db.get_monthly_calls("here_fuel") == 25
    assert sum(1 for r in (r1, r2) if r.ok) == 1
    assert sum(1 for r in (r1, r2) if r.skipped_reason) == 1


def test_google_four_circle_reservation(tmp_path: Path):
    db = Database(tmp_path / "gquota.db")
    db.try_reserve_quota("google_places", 798, limit=800)
    allowed, used, _, _ = db.try_reserve_quota("google_places", 4, limit=800)
    assert allowed is False
    assert used == 798
    assert db.get_monthly_calls("google_places") == 798


# --- H03: Discount seed tracked & readable ---
def test_seed_exists_and_readable():
    assert DISCOUNTS_SEED_PATH.is_file()
    rules = json.loads(DISCOUNTS_SEED_PATH.read_text(encoding="utf-8"))
    assert len(rules) >= 10


# --- H05: Scheduler survives provider exception ---
def test_scheduler_survives_provider_exception(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False)
    svc = FuelTrackerService(cfg, db=Database(tmp_path / "sched.db"))
    ran = []

    async def boom():
        raise RuntimeError("sqlite boom")

    async def healthy():
        ran.append("google_places")

    async def run():
        await svc._run_scheduled_job("here_fuel", boom)
        await svc._run_scheduled_job("google_places", healthy)

    asyncio.run(run())
    assert ran == ["google_places"]
    assert svc.get_scheduler_status()["consecutive_failures"]["here_fuel"] == 1


# --- H06: Webhook delivery & HTTP failure check ---
def test_webhook_real_alert_and_http_failure(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, strict_outbound_urls=False)
    db = Database(tmp_path / "wh.db")
    svc = FuelTrackerService(cfg, db=db)
    db.set_setting("webhook_url", "https://example.com/hook")
    db.upsert_station({"id": "s1", "name": "INGO Test", "brand": "INGO", "address": "Gatan 1", "lat": 56.67, "lon": 12.85})
    db.create_alert("bensin_95", 19.0)
    svc.submit_manual_report("s1", "bensin_95", 18.0)

    pending = db.list_pending_alert_events()
    assert len(pending) == 1

    # Mock HTTP 500 -> must fail, NOT report sent!
    mock_500 = httpx.Response(500, request=httpx.Request("POST", "https://example.com/hook"))
    with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock_500)):
        sent_fail = asyncio.run(svc.dispatch_pending_alerts())
    assert sent_fail == 0
    assert db.list_alert_events()[0]["delivery_status"] == "failed"

    # Mock HTTP 200 -> succeeds and marks sent
    mock_200 = httpx.Response(200, request=httpx.Request("POST", "https://example.com/hook"))
    with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock_200)):
        sent_ok = asyncio.run(svc.dispatch_pending_alerts())
    assert sent_ok == 1
    assert db.list_alert_events()[0]["delivery_status"] == "sent"


# --- M04: CSV validation & error reporting ---
def test_csv_import_validation_and_semicolon(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(cfg, db=Database(tmp_path / "csv.db"))
    with TestClient(app) as client:
        csv_body = (
            "filled_at;station_name;brand;fuel_type;litres;effective_price_sek;total_paid_sek\n"
            "2026-12-01;INGO;INGO;bensin_95;40,0;18,50;740,00\n"
            "bad-date;Preem;Preem;bensin_95;40,0;18,50;740,00\n"
        ).encode("utf-8-sig")
        r = client.post("/api/fuel-log/import.csv", files={"file": ("log.csv", csv_body, "text/csv")})
        assert r.status_code == 200
        j = r.json()
        assert j["imported"] == 1
        assert j["skipped"] == 1
        assert len(j["errors"]) == 1

        # Missing required headers rejected
        bad_r = client.post("/api/fuel-log/import.csv", files={"file": ("bad.csv", b"foo,bar\n1,2\n", "text/csv")})
        assert bad_r.status_code == 400


# --- M05: Receipt parser prefers labeled totals ---
def test_receipt_parser_prefers_labeled_total():
    txt = (
        "2026.12.21 17:11 INGO\n"
        "Bensin 95  38,6 L x 18,14\n"
        "Delsumma: 750,20 SEK\n"
        "Rabatt: 50,00 SEK\n"
        "Att betala: 700,20 SEK\n"
    )
    res = parse_receipt_payload(txt)
    assert res["total_paid_sek"] == 700.20
    assert res["brand"] == "INGO"
    assert res["warnings"] == []


# --- M06 & M07: SQLite boolean station type & Circle K welcome date ---
def test_sqlite_boolean_station_type_and_ck_welcome():
    assert infer_station_type({"brand": "Preem", "name": "Preem", "open_24x7": 1}) == "unmanned"
    assert infer_station_type({"brand": "Preem", "name": "Preem", "open_24x7": True}) == "unmanned"
    assert infer_station_type({"brand": "Preem", "name": "Preem", "open_24x7": 0}) == "staffed"

    rules = json.loads(DISCOUNTS_SEED_PATH.read_text(encoding="utf-8"))
    prof_no_date = json.loads(json.dumps(DEFAULT_DISCOUNT_PROFILE))
    prof_no_date["memberships"]["circlek_extra"] = True
    prof_no_date["circlek_welcome_remaining"] = 3
    prof_no_date["circlek_registered_date"] = None
    d = evaluate_station_discount(
        {"id": "ck1", "brand": "Circle K", "name": "Circle K", "open_24x7": 0},
        "bensin_95", 18.5, 40.0, rules, prof_no_date, datetime(2026, 12, 28, 12, 0, tzinfo=STHLM),
    )
    # Without registration date, welcome offer (0.50) must NOT apply indefinitely
    assert d["discount_per_litre_sek"] < 0.50


# --- M08: Conflicting brands & IDs never merge ---
def test_conflicting_brands_and_ids_not_merged():
    existing = [
        {"id": "ingo-1", "brand": "INGO", "name": "INGO", "address": "Storgatan 2, Halmstad",
         "lat": 56.6700, "lon": 12.8400, "here_id": "h-ingo-1", "google_place_id": None, "tomtom_id": None}
    ]
    # Different brand 22m away -> MUST NOT merge
    m1 = match_existing_station(existing, "here_fuel", "h-st1-2", "St1", "St1", "Storgatan 2, Halmstad", 56.6702, 12.8400)
    assert m1 is None
    # Same brand, conflicting HERE ID -> MUST NOT merge
    m2 = match_existing_station(existing, "here_fuel", "h-ingo-OTHER", "INGO", "INGO", "Storgatan 2, Halmstad", 56.6700, 12.8400)
    assert m2 is None
    # Street number substring check: Storgatan 2 vs Storgatan 20
    m3 = match_existing_station(existing, "tomtom_places", "t1", "", "Station", "Storgatan 20, Halmstad", 56.6701, 12.8400)
    assert m3 is None


# --- M09: Remote Google sanity bounds ---
def test_remote_google_suspect_price():
    place = {
        "fuelOptions": {
            "fuelPrices": [
                {"type": "SP95", "price": {"units": 2, "nanos": 0, "currencyCode": "SEK"}},
                {"type": "DIESEL", "price": {"units": 21, "nanos": 500000000}},  # missing currency -> assumed
            ]
        }
    }
    obs = parse_google_place_prices(place, "2026-12-28T12:00:00Z")
    b95 = next(o for o in obs if o.fuel_type == "bensin_95")
    dsl = next(o for o in obs if o.fuel_type == "diesel")
    assert b95.is_suspect is True
    assert dsl.is_suspect is False
    assert dsl.currency_assumed is True


# --- M11: Remote lookup does not alter local freshness ---
def test_remote_lookup_leaves_local_freshness_unchanged(tmp_path: Path):
    db = Database(tmp_path / "scope.db")
    db.record_provider_outcome("here_fuel", latency_ms=100, ok=True, scope="local", stations_returned=20, stations_with_prices=18)
    before = db.get_usage_summary()["here_fuel"]["last_local_success_at"]
    db.record_provider_outcome("here_fuel", latency_ms=200, ok=True, scope="remote", stations_returned=5, stations_with_prices=5)
    after = db.get_usage_summary()["here_fuel"]
    assert after["last_local_success_at"] == before
    assert after["stations_returned"] == 20


# --- M15, M16, M17: Outbound policy, write-only webhook, optional admin token ---
def test_outbound_url_policy_and_write_only_webhook(tmp_path: Path):
    with pytest.raises(OutboundPolicyError):
        validate_outbound_url("http://example.com/hook", require_https=True, resolve_dns=False)
    with pytest.raises(OutboundPolicyError):
        validate_outbound_url("https://127.0.0.1/hook", require_https=True, resolve_dns=False)
    with pytest.raises(OutboundPolicyError):
        validate_outbound_url("https://169.254.169.254/latest/meta-data", require_https=True, resolve_dns=False)

    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, strict_outbound_urls=False, admin_token="secret-tok")
    app = create_app(cfg, db=Database(tmp_path / "sec.db"))
    with TestClient(app) as client:
        # Mutation without token -> 401
        assert client.patch("/api/settings", json={"origin_label": "X"}).status_code == 401
        # With token -> allowed; GET returns webhook_configured, NOT raw webhook_url
        r = client.patch(
            "/api/settings",
            json={"webhook_url": "https://ntfy.sh/my-secret-topic"},
            headers={"X-TankKoll-Token": "secret-tok"},
        )
        assert r.status_code == 200
        body = r.json()
        assert "webhook_url" not in body
        assert body["webhook_configured"] is True
        assert body["webhook_host"] == "ntfy.sh"


# --- L05: Distance-based corridor sampling ---
def test_corridor_sampling_by_distance():
    # First half dense, second half sparse long jump
    coords = [[12.0, 56.0], [12.01, 56.0], [12.02, 56.0], [12.03, 56.0], [14.0, 56.0]]
    pts = _sample_route_points_by_distance(coords, max_points=3)
    assert len(pts) == 3
    assert pts[0] == (56.0, 12.0)
    assert pts[-1] == (56.0, 14.0)


# --- Provider robustness: HERE malformed rows & TomTom search-only ---
def test_here_skips_malformed_price_and_tomtom_search_only():
    here_payload = {
        "stations": [
            {
                "id": "h1",
                "name": "INGO TEST",
                "brand": "INGO",
                "position": {"lat": 56.67, "lng": 12.85},
                "address": {"label": "Gatan 1"},
                "prices": [
                    {"fuelType": "54", "price": "not-a-number", "currency": "SEK"},
                    {"fuelType": "1", "price": 21.50},  # missing currency -> assumed
                    {"fuelType": "54", "price": 1.85, "currency": "EUR"},  # non-SEK -> rejected
                ],
            }
        ]
    }
    mock_here = httpx.Response(200, json=here_payload)
    p_here = HereFuelProvider("dummy-here", enabled=True)
    with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=mock_here)):
        res = asyncio.run(p_here.fetch(56.67, 12.85, 5000))
    assert res.ok is True
    assert len(res.stations) == 1
    assert len(res.stations[0].prices) == 1
    assert res.stations[0].prices[0].fuel_type == "diesel"
    assert res.stations[0].prices[0].currency_assumed is True

    captured_urls: list[str] = []

    async def fake_tt_get(self, url, params=None, **kwargs):
        captured_urls.append(str(url))
        assert (params or {}).get("categorySet") == "7311"
        return httpx.Response(200, json={"results": []})

    p_tt = TomTomPlacesProvider("dummy-tt")
    with patch.object(httpx.AsyncClient, "get", new=fake_tt_get):
        tt_res = asyncio.run(p_tt.fetch(56.67, 12.85, 5000))
    assert tt_res.ok is True
    assert captured_urls and "categorySearch" in captured_urls[0]
    assert "fuelPrice" not in captured_urls[0]


# --- M14: Backup temp file cleanup ---
def test_backup_endpoint_cleans_temp_file(tmp_path: Path):
    import glob, tempfile
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(cfg, db=Database(tmp_path / "bk.db"))
    before = set(glob.glob(f"{tempfile.gettempdir()}/tmp*.db"))
    with TestClient(app) as client:
        r = client.get("/api/backup/db")
        assert r.status_code == 200
        assert r.content.startswith(b"SQLite format 3\x00")
    after = set(glob.glob(f"{tempfile.gettempdir()}/tmp*.db"))
    assert after - before == set()


# --- M10: Remote lookup computes per-fuel discounts ---
def test_remote_lookup_per_fuel_discounts(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, here_enabled=True, here_api_key="dummy", google_maps_api_key="")
    db = Database(tmp_path / "rem.db")
    svc = FuelTrackerService(cfg, db=db)
    st = StationCandidate(
        provider="here_fuel",
        provider_id="h-rem-1",
        name="INGO Remote",
        brand="INGO",
        address="Testgatan 1",
        lat=57.7,
        lon=11.97,
        open_24x7=True,
        prices=[
            PriceObservation(fuel_type="bensin_95", price_sek=18.50, provider="here_fuel", price_kind="pump"),
            PriceObservation(fuel_type="diesel", price_sek=22.00, provider="here_fuel", price_kind="pump"),
        ],
    )
    svc.providers["here_fuel"].fetch = AsyncMock(  # type: ignore[method-assign]
        return_value=ProviderFetchResult(provider="here_fuel", ok=True, stations=[st], api_calls=1, api_calls_dispatched=1)
    )
    out = asyncio.run(svc.lookup_remote_location(57.7, 11.97, "Göteborg", use_google=False))
    assert out["count"] == 1
    dbf = out["stations"][0]["discounts_by_fuel"]
    assert "bensin_95" in dbf and "diesel" in dbf
    assert dbf["bensin_95"]["original_price_sek"] == 18.50
    assert dbf["diesel"]["original_price_sek"] == 22.00


# --- M15: CORS absent by default & optional header ---
def test_cors_disabled_by_default(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, seed_sample_data=False)
    app = create_app(cfg, db=Database(tmp_path / "cors.db"))
    with TestClient(app) as client:
        r = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers.keys()}


# --- H02: Refresh endpoint always enforces cooldown ---
def test_refresh_endpoint_enforces_cooldown(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False, manual_refresh_cooldown_s=120)
    app = create_app(cfg, db=Database(tmp_path / "cd.db"))
    svc = app.state.service
    for prov in svc.providers.values():
        prov.fetch = AsyncMock(return_value=ProviderFetchResult(provider=prov.name, ok=True))  # type: ignore[method-assign]
    with TestClient(app) as client:
        r1 = client.post("/api/refresh?manual=false")
        assert r1.status_code == 200
        assert r1.json()["ok"] is True
        r2 = client.post("/api/refresh?manual=false")
        assert r2.status_code == 200
        assert r2.json()["ok"] is False
        assert r2.json().get("cooldown_s", 0) > 0



def test_vehicle_with_history_cannot_be_deleted_and_invalid_fill_rolls_back(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False)
    app = create_app(cfg)
    client = TestClient(app)
    vehicle = client.post("/api/my-vehicles", json={"nickname": "Test", "make": "Volvo", "model": "V70", "fuel_type": "bensin_95"}).json()
    vid = vehicle["id"]
    fill = {"filled_at": "2025-12-31T23:30:00Z", "litres": 40, "total_paid_sek": 720}
    assert client.post("/api/fuel-log", json={**fill, "vehicle_id": vid + 1}).status_code == 400
    assert app.state.service.db.list_fill_ups() == []
    entered = client.post("/api/fuel-log", json={**fill, "vehicle_id": vid})
    assert entered.status_code == 200
    assert client.delete(f"/api/my-vehicles/{vid}").status_code == 409
    restarted = create_app(cfg)
    assert restarted.state.service.db.list_fill_ups()[0]["vehicle_id"] == vid
    assert restarted.state.service.ownership_db.list_expenses()[0]["expense_date"] == "2026-01-01"


def test_owner_auth_covers_private_reads_and_downloads(tmp_path: Path):
    client = TestClient(create_app(Settings(data_dir=tmp_path, enable_scheduler=False, admin_token="fixture-secret")))
    for path in ("/", "/api/my-vehicles", "/api/ownership/expenses", "/api/fuel-log/export.csv", "/api/backup/full.zip"):
        assert client.get(path).status_code == 401
    assert client.get("/api/health/ready").status_code == 200
    response = client.get("/api/my-vehicles", auth=("tankkoll", "fixture-secret"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/my-vehicles", headers={"Authorization": "Bearer fixture-secret"}).status_code == 200


def test_csv_preserves_metadata_and_settled_amount(tmp_path: Path):
    client = TestClient(create_app(Settings(data_dir=tmp_path, enable_scheduler=False)))
    vehicle = client.post("/api/my-vehicles", json={"nickname": "Test", "make": "Volvo", "model": "V70", "fuel_type": "bensin_95"}).json()
    vid = vehicle["id"]
    expense = {
        "vehicle_id": vid, "expense_date": "2025-01-02", "amount": 100,
        "currency": "EUR", "amount_sek": 1111.25, "notes": "=literal",
    }
    created = client.post("/api/ownership/expenses", json=expense).json()["expense"]
    exported = client.get("/api/ownership/expenses/export.csv").content
    assert b"'=literal" in exported
    path = "/api/ownership/expenses/import.csv"
    assert client.delete(f"/api/ownership/expenses/{created['id']}").status_code == 200
    files = {"file": ("expenses.csv", exported, "text/csv")}
    assert client.post(path + "?dry_run=true", files=files).json()["valid"] == 1
    assert client.app.state.service.ownership_db.list_expenses() == []
    assert client.post(path, files=files).json()["imported"] == 1
    restored = client.app.state.service.ownership_db.list_expenses()[0]
    assert restored["amount_sek"] == 1111.25
    assert restored["notes"] == "=literal"
    assert restored["vehicle_id"] == vid

    payload = "tankkoll_csv_version,filled_at,vehicle_id,litres,total_paid_sek,is_sample,notes\n"
    payload += f"1,2025-01-03,{vid},40,720,true,'@literal\n"
    imported = client.post("/api/fuel-log/import.csv", files={"file": ("fuel.csv", payload)})
    assert imported.json()["imported"] == 1
    row = client.app.state.service.db.list_fill_ups()[0]
    assert (row["vehicle_id"], row["is_sample"], row["notes"]) == (vid, True, "@literal")
    assert len(client.app.state.service.ownership_db.list_expenses()) == 1


def test_alert_retry_keeps_channel_acknowledgement_after_restart(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False)
    svc = FuelTrackerService(cfg)
    svc.db.set_setting("webhook_url", "https://example.com/hook")
    svc.db.upsert_station({"id": "st", "name": "Test", "brand": "INGO", "lat": 56.67, "lon": 12.85})
    svc.db.create_alert("bensin_95", 19.0)
    svc.submit_manual_report("st", "bensin_95", 18.0)
    with (
        patch.object(svc, "is_telegram_configured", return_value=True),
        patch.object(svc, "send_telegram_result", new=AsyncMock(return_value=(True, None))) as telegram,
        patch.object(svc, "send_webhook_result", new=AsyncMock(return_value=(False, "temporary"))),
    ):
        assert asyncio.run(svc.dispatch_pending_alerts()) == 0
        telegram.assert_awaited_once()

    restarted = FuelTrackerService(cfg)
    with (
        patch.object(restarted, "is_telegram_configured", return_value=True),
        patch.object(restarted, "send_telegram_result", new=AsyncMock()) as telegram,
        patch.object(restarted, "send_webhook_result", new=AsyncMock(return_value=(True, None))) as webhook,
    ):
        assert asyncio.run(restarted.dispatch_pending_alerts()) == 1
        telegram.assert_not_awaited()
        webhook.assert_awaited_once()
    assert restarted.db.list_alert_events()[0]["delivery_status"] == "sent"


def test_api_body_limit(tmp_path: Path):
    client = TestClient(create_app(Settings(data_dir=tmp_path, enable_scheduler=False)))
    assert client.post("/api/fuel-log", content=b" " * (1024 * 1024 + 1)).status_code == 413
    assert client.post("/api/fuel-log", content=iter((b" " * 700000, b" " * 700000))).status_code == 413
