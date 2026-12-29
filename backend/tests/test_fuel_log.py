from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Database
from app.fuel_log import compute_fuel_analytics, filter_entries_by_period, solve_two_of_three


def test_solve_two_of_three():
    assert solve_two_of_three(50.0, 18.0, None) == (50.0, 18.0, 900.0)
    assert solve_two_of_three(50.0, None, 900.0) == (50.0, 18.0, 900.0)
    assert solve_two_of_three(None, 18.0, 900.0) == (50.0, 18.0, 900.0)


def test_partial_fill_folding_and_weighted_avg():
    entries = [
        {"id": 1, "filled_at": "2026-10-01T10:00:00Z", "station_name": "INGO", "brand": "INGO",
         "fuel_type": "bensin_95", "odometer_km": 10000, "litres": 50.0, "pump_price_sek": 18.0,
         "effective_price_sek": 18.0, "total_paid_sek": 900.0, "is_full_tank": True, "missed_previous": False},
        # Partial top-up: 20L at 20 kr/l
        {"id": 2, "filled_at": "2026-10-10T10:00:00Z", "station_name": "Preem", "brand": "Preem",
         "fuel_type": "bensin_95", "odometer_km": 10300, "litres": 20.0, "pump_price_sek": 20.0,
         "effective_price_sek": 20.0, "total_paid_sek": 400.0, "is_full_tank": False, "missed_previous": False},
        # Full fill closes span: 10000 -> 10800 (800 km), litres = 20 + 40 = 60L -> 7.50 L/100km!
        {"id": 3, "filled_at": "2026-10-20T10:00:00Z", "station_name": "INGO", "brand": "INGO",
         "fuel_type": "bensin_95", "odometer_km": 10800, "litres": 40.0, "pump_price_sek": 18.0,
         "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True, "missed_previous": False},
    ]
    res = compute_fuel_analytics(entries)
    assert res["distance_km"] == 800.0
    assert res["avg_consumption_l_per_100km"] == 7.5
    # Volume-weighted avg: (900+400+720)/110 = 18.364 (simple avg would be 18.67)
    assert abs(res["weighted_avg_price_sek"] - round(2020.0 / 110.0, 3)) < 0.002
    assert res["cost_per_mil_sek"] == round((res["avg_consumption_l_per_100km"] / 10.0) * res["weighted_avg_price_sek"], 2)


def test_missed_previous_and_decreasing_odometer():
    entries = [
        {"id": 1, "filled_at": "2026-10-01T10:00:00Z", "station_name": "A", "odometer_km": 10000,
         "litres": 50.0, "effective_price_sek": 18.0, "total_paid_sek": 900.0, "is_full_tank": True, "missed_previous": False},
        # Missed previous breaks interval -> no consumption calculated
        {"id": 2, "filled_at": "2026-10-15T10:00:00Z", "station_name": "A", "odometer_km": 11500,
         "litres": 40.0, "effective_price_sek": 18.0, "total_paid_sek": 720.0, "is_full_tank": True, "missed_previous": True},
        # Decreasing odometer -> anomaly flagged, excluded from distance
        {"id": 3, "filled_at": "2026-10-20T10:00:00Z", "station_name": "A", "odometer_km": 11400,
         "litres": 30.0, "effective_price_sek": 18.0, "total_paid_sek": 540.0, "is_full_tank": True, "missed_previous": False},
    ]
    res = compute_fuel_analytics(entries)
    assert res["distance_km"] == 0.0
    assert res["avg_consumption_l_per_100km"] is None
    assert any(a["type"] == "odometer_decrease" for a in res["anomalies"])


def test_db_duplicate_detection_and_sample_clear(tmp_path: Path):
    db = Database(tmp_path / "fl.db")
    db.create_fill_up({
        "filled_at": "2026-12-01T12:00:00Z", "station_name": "INGO", "brand": "INGO",
        "litres": 50.0, "pump_price_sek": 18.09, "effective_price_sek": 18.09,
        "total_paid_sek": 904.50, "is_sample": True,
    })
    assert db.find_duplicate_fill_up("2026-12-01T15:00:00Z", "ingo", 50.0, 904.50, is_sample=True) is True
    assert db.find_duplicate_fill_up("2026-12-01T15:00:00Z", "ingo", 50.0, 904.50) is False
    assert db.find_duplicate_fill_up("2026-12-02T12:00:00Z", "ingo", 50.0, 904.50) is False
    assert db.delete_sample_fill_ups() == 1
    assert db.list_fill_ups() == []


def test_period_filter():
    entries = [
        {"filled_at": "2025-12-01T10:00:00Z"},
        {"filled_at": "2026-12-10T10:00:00Z"},
    ]
    assert len(filter_entries_by_period(entries, "custom", "2026-01-01", "2026-12-31")) == 1
