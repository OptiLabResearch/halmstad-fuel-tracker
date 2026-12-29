from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.vehicles import (
    CATALOG_CSV_GZ,
    CATALOG_META_JSON,
    compute_detour_check,
    compute_vehicle_metrics,
    get_catalog_meta,
    load_catalog_rows,
    normalize_cardata_row,
)


def _make_client(tmp_path: Path) -> TestClient:
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        seed_sample_data=False,
        here_api_key="",
        google_maps_api_key="",
        tomtom_api_key="",
    )
    db = Database(tmp_path / "test.db")
    app = create_app(cfg, db=db)
    return TestClient(app)


def test_bundled_catalog_integrity_and_license():
    assert CATALOG_CSV_GZ.is_file()
    assert CATALOG_META_JSON.is_file()
    meta = get_catalog_meta()
    assert meta["source"] == "cardata.wiki"
    assert meta["license"] == "CC BY 4.0"
    assert meta["kept_rows"] > 20000
    assert meta["file_size_bytes"] < 2_000_000

    rows = load_catalog_rows()
    assert len(rows) == meta["kept_rows"]
    # Verify outlier scrubbing guarantees
    for r in rows:
        if r["tank_litres"] is not None:
            assert 20.0 <= r["tank_litres"] <= 150.0
        if r["cons_combined_l100"] is not None:
            assert 0.5 <= r["cons_combined_l100"] <= 30.0
        if r["year_from"] is not None and r["year_to"] is not None:
            assert r["year_to"] >= r["year_from"]


def test_normalize_cardata_row_scrubs_outliers():
    drops: dict[str, int] = {}
    row = normalize_cardata_row(
        "volvo",
        {
            "make": "VOLVO",
            "model": "V60",
            "variant": "T8 Twin Engine",
            "yearFrom": "2020",
            "yearTo": "2018",  # invalid < yearFrom
            "engineFuelType": "PLUG_IN_HYBRID",
            "fuelTankLitres": "600",  # outlier
            "fuelEconomyCombinedL100": "112",  # mpg confusion outlier
            "fuelEconomyUrbanL100": "6.5",
            "co2Gkm": "42",
            "emissionsStandard": "Euro 6d",
        },
        drop_stats=drops,
    )
    assert row is not None
    assert row["year_to"] is None
    assert row["tank_litres"] is None
    assert row["cons_combined_l100"] is None
    assert row["cons_urban_l100"] == 6.5
    assert row["co2_g_km"] == 42
    assert row["fuel_type"] == "phev_petrol"
    assert drops["tank"] == 1
    assert drops["comb"] == 1


def test_compute_vehicle_metrics():
    m = compute_vehicle_metrics(
        tank_litres=60.0,
        cons_l_per_100km=6.0,
        fuel_price_sek=18.0,
        annual_distance_km=15000.0,
        current_fuel_level_pct=25.0,
        local_avg_sek=18.50,
        local_cheapest_sek=18.00,
        national_avg_sek=18.80,
        weekday_spread_sek=0.04,
        weekday_practical=False,
    )
    assert m["fill_litres"] == 45.0
    assert m["full_tank_cost_sek"] == 1080.0
    assert m["cost_per_mil_sek"] == 10.8
    assert m["cons_l_per_mil"] == 0.6
    assert m["est_range_km"] == 1000.0
    assert m["annual_litres"] == 900.0
    assert m["annual_cost_sek"] == 16200.0
    assert m["monthly_cost_sek"] == 1350.0
    assert m["annual_savings_per_1kr_sek"] == 900.0
    assert m["comparisons"]["fill_vs_local_avg_sek"] == 22.5
    assert m["comparisons"]["fill_vs_national_avg_sek"] == 36.0
    assert m["weekday_timing"]["practical"] is False


def test_compute_detour_check_verdicts():
    worth = compute_detour_check(
        baseline_price_sek=18.80,
        target_price_sek=18.00,
        fill_litres=50.0,
        cons_l_per_100km=6.0,
        extra_one_way_km=2.0,
        total_one_way_km=5.0,
        baseline_one_way_km=3.0,
    )
    assert worth["extra_round_trip_km"] == 4.0
    assert worth["gross_saving_sek"] == 40.0
    assert worth["detour_fuel_cost_sek"] == 4.32
    assert worth["net_saving_sek"] == 35.68
    assert worth["verdict"] == "worth_it"
    assert worth["breakeven_extra_one_way_km"] > 15.0

    bad = compute_detour_check(
        baseline_price_sek=18.20,
        target_price_sek=18.00,
        fill_litres=40.0,
        cons_l_per_100km=8.0,
        extra_one_way_km=10.0,
    )
    assert bad["gross_saving_sek"] == 8.0
    assert bad["net_saving_sek"] < 0
    assert bad["verdict"] == "not_worth_it"

    worse = compute_detour_check(
        baseline_price_sek=18.00,
        target_price_sek=18.50,
        fill_litres=40.0,
        cons_l_per_100km=7.0,
        extra_one_way_km=2.0,
    )
    assert worse["verdict"] == "more_expensive"


def test_vehicle_api_crud_and_catalog_reload_preserves_overrides(tmp_path: Path):
    client = _make_client(tmp_path)

    meta = client.get("/api/vehicles/meta").json()
    assert meta["db_rows"] > 20000
    assert meta["license"] == "CC BY 4.0"

    makes = client.get("/api/vehicles/makes").json()["makes"]
    slugs = {m["make_slug"] for m in makes}
    assert {"volvo", "volkswagen", "toyota", "skoda"}.issubset(slugs)

    models = client.get("/api/vehicles/models?make=volvo").json()["models"]
    assert any(m["model"] == "V60" for m in models)

    years = client.get("/api/vehicles/years?make=volvo&model=V60").json()["years"]
    assert 2019 in years

    hits = client.get("/api/vehicles/search?q=Volvo+V60&limit=10").json()["results"]
    assert len(hits) >= 1
    cat_item = next((h for h in hits if h["tank_litres"] is not None), hits[0])

    # Create from catalog with manual tank override
    created = client.post(
        "/api/my-vehicles",
        json={
            "catalog_id": cat_item["id"],
            "nickname": "Family V60",
            "tank_litres": 63.0,
            "annual_distance_km": 18000,
        },
    )
    assert created.status_code == 200
    vid = created.json()["id"]
    assert created.json()["is_active"] is True
    assert created.json()["tank_litres"] == 63.0
    assert created.json()["tank_source"] == "user"

    # Reload catalog — must NOT delete or overwrite saved user vehicle
    reloaded = client.post("/api/vehicles/import?remote=false")
    assert reloaded.status_code == 200
    assert reloaded.json()["loaded"] == meta["db_rows"]

    dash = client.get("/api/my-vehicles").json()
    assert len(dash["vehicles"]) == 1
    assert dash["active_vehicle"]["nickname"] == "Family V60"
    assert dash["active_vehicle"]["tank_litres"] == 63.0
    assert dash["active_vehicle"]["tank_source"] == "user"

    # Reset overrides back to catalog
    rst = client.patch(f"/api/my-vehicles/{vid}", json={"reset_to_catalog": True})
    assert rst.status_code == 200
    assert rst.json()["tank_litres"] == cat_item["tank_litres"]

    # Create second manual vehicle & check comparison + activate switch
    manual = client.post(
        "/api/my-vehicles",
        json={
            "make": "Saab",
            "model": "9-3",
            "year": 2009,
            "fuel_type": "e85",
            "tank_litres": 58,
            "cons_combined_l100": 9.5,
            "annual_distance_km": 10000,
        },
    )
    assert manual.status_code == 200
    mid = manual.json()["id"]
    assert manual.json()["is_custom"] is True

    dash2 = client.get("/api/my-vehicles").json()
    assert len(dash2["comparison"]) == 2

    act = client.post(f"/api/my-vehicles/{mid}/activate")
    assert act.status_code == 200
    assert act.json()["is_active"] is True

    # Detour check endpoint
    det = client.get(
        "/api/my-vehicles/detour-check",
        params={
            "baseline_price": 18.9,
            "target_price": 18.2,
            "litres": 50,
            "cons_l_per_100km": 6.5,
            "extra_one_way_km": 3,
        },
    )
    assert det.status_code == 200
    assert det.json()["extra_round_trip_km"] == 6.0
    assert det.json()["verdict"] == "worth_it"

    # Delete active vehicle promotes remaining vehicle
    assert client.delete(f"/api/my-vehicles/{mid}").status_code == 200
    dash3 = client.get("/api/my-vehicles").json()
    assert len(dash3["vehicles"]) == 1
    assert dash3["active_vehicle"]["id"] == vid
