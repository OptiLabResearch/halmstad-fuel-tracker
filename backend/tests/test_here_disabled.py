"""Regression tests proving zero HERE API calls occur while FUEL_HERE_ENABLED=false."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.models import PriceObservation, ProviderFetchResult, StationCandidate
from app.providers.here_fuel import HereFuelProvider
from app.service import FuelTrackerService


def _make_disabled_service(tmp_path: Path, *, google_key: str = "dummy-google") -> FuelTrackerService:
    cfg = Settings(
        data_dir=tmp_path,
        db_path=tmp_path / "disabled_here.db",
        enable_scheduler=False,
        seed_sample_data=False,
        strict_outbound_urls=False,
        here_enabled=False,
        here_api_key="valid-looking-here-key",
        google_maps_api_key=google_key,
        google_monthly_limit=800,
    )
    return FuelTrackerService(cfg, db=Database(cfg.db_path))


def test_here_disabled_by_default_even_with_api_key(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, here_api_key="valid-looking-here-key")
    assert cfg.here_enabled is False
    prov = HereFuelProvider("valid-looking-here-key")
    assert prov.enabled is False
    assert prov.is_configured() is False


def test_here_provider_methods_never_hit_network_when_disabled():
    prov = HereFuelProvider("valid-looking-here-key", enabled=False)
    mock_client = AsyncMock(spec=httpx.AsyncClient)

    r1 = asyncio.run(prov.fetch(56.67, 12.85, 15000, client=mock_client))
    r2 = asyncio.run(prov.fetch_bbox(11.0, 55.0, 14.0, 58.0, client=mock_client))

    assert r1.ok is False and r1.skipped_reason
    assert r2.ok is False and r2.skipped_reason
    assert mock_client.get.await_count == 0


def test_service_all_paths_make_zero_here_calls_when_disabled(tmp_path: Path):
    svc = _make_disabled_service(tmp_path)
    here_mock = AsyncMock(side_effect=AssertionError("HERE fetch must never be called when disabled"))
    here_bbox_mock = AsyncMock(side_effect=AssertionError("HERE fetch_bbox must never be called when disabled"))
    svc.providers["here_fuel"].fetch = here_mock  # type: ignore[method-assign]
    svc.providers["here_fuel"].fetch_bbox = here_bbox_mock  # type: ignore[method-assign]

    google_st = StationCandidate(
        provider="google_places",
        provider_id="g-rem-1",
        name="INGO Halmstad",
        brand="INGO",
        address="Testvägen 1",
        lat=56.67,
        lon=12.86,
        prices=[
            PriceObservation(
                fuel_type="bensin_95",
                price_sek=18.29,
                provider="google_places",
                price_kind="pump",
            )
        ],
    )
    google_mock = AsyncMock(
        return_value=ProviderFetchResult(
            provider="google_places",
            ok=True,
            stations=[google_st],
            api_calls=1,
            api_calls_dispatched=1,
        )
    )
    svc.providers["google_places"].fetch_circles = google_mock  # type: ignore[method-assign]

    # 1. Explicit refresh_provider("here_fuel")
    res_single = asyncio.run(svc.refresh_provider("here_fuel"))
    assert res_single.ok is False and res_single.skipped_reason

    # 2. refresh_all(manual=True) excludes here_fuel
    svc.providers["bensinstation_nu"].fetch = AsyncMock(  # type: ignore[method-assign]
        return_value=ProviderFetchResult(provider="bensinstation_nu", ok=True, api_calls=1, api_calls_dispatched=1)
    )
    svc.providers["tomtom_places"].fetch = AsyncMock(  # type: ignore[method-assign]
        return_value=ProviderFetchResult(provider="tomtom_places", ok=True, api_calls=1, api_calls_dispatched=1)
    )
    svc.ensure_road_distances = AsyncMock(return_value=0)  # type: ignore[method-assign]
    res_all = asyncio.run(svc.refresh_all(manual=True))
    assert "here_fuel" not in res_all["results"]
    assert "google_places" in res_all["results"]

    # 3. lookup_remote_location skips HERE, uses Google Places
    rem = asyncio.run(svc.lookup_remote_location(56.67, 12.86, "Halmstad", use_google=True))
    assert "here_fuel" not in rem["calls_used"]
    assert rem["calls_used"]["google_places"] == 1
    assert rem["count"] == 1

    # 4. lookup_corridor skips HERE cleanly
    svc.search_sweden_locations = AsyncMock(  # type: ignore[method-assign]
        return_value=[{"label": "Halmstad", "lat": 56.67, "lon": 12.86}]
    )
    corr = asyncio.run(svc.lookup_corridor("Halmstad", "Trollhättan"))
    assert corr["ok"] is True
    assert corr["here_enabled"] is False
    assert corr["here_calls"] == 0
    assert corr["stations"] == []

    # 5. Zero HERE calls and zero quota consumed
    assert here_mock.await_count == 0
    assert here_bbox_mock.await_count == 0
    assert svc.db.get_monthly_calls("here_fuel") == 0


def test_api_hides_here_when_disabled_and_restores_when_enabled(tmp_path: Path):
    # Disabled state
    svc_off = _make_disabled_service(tmp_path / "off")
    svc_off.providers["here_fuel"].fetch_bbox = AsyncMock(  # type: ignore[method-assign]
        side_effect=AssertionError("HERE bbox must never be called when disabled")
    )
    client_off = TestClient(create_app(app_settings=svc_off.settings, db=svc_off.db))

    provs_off = client_off.get("/api/providers").json()
    assert provs_off["here_enabled"] is False
    assert all(p["name"] != "here_fuel" for p in provs_off["providers"])
    assert any(p["name"] == "google_places" for p in provs_off["providers"])

    ds_off = client_off.get("/api/data-sources/settings").json()
    assert ds_off["here_enabled"] is False
    assert all(s["id"] != "here_fuel" for s in ds_off["sources"])

    ov_off = client_off.get("/api/sweden/overview").json()
    assert ov_off["here_enabled"] is False
    assert ov_off["here_budget"]["enabled"] is False

    ref_off = client_off.post("/api/sweden/refresh-region", json={"region_code": "13"}).json()
    assert ref_off["ok"] is False
    assert ref_off["disabled"] is True

    assert client_off.get("/api/settings").json()["here_enabled"] is False

    # Re-enabled state restores controls without code changes
    cfg_on = Settings(
        data_dir=tmp_path / "on",
        db_path=tmp_path / "on" / "enabled.db",
        enable_scheduler=False,
        here_enabled=True,
        here_api_key="valid-looking-here-key",
    )
    client_on = TestClient(create_app(app_settings=cfg_on, db=Database(cfg_on.db_path)))
    provs_on = client_on.get("/api/providers").json()
    assert provs_on["here_enabled"] is True
    assert any(p["name"] == "here_fuel" and p["configured"] is True for p in provs_on["providers"])
    ds_on = client_on.get("/api/data-sources/settings").json()
    assert ds_on["here_enabled"] is True
    assert any(s["id"] == "here_fuel" for s in ds_on["sources"])
