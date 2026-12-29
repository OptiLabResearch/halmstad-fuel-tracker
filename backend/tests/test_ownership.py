"""Comprehensive tests for TankKoll Ownership Costs, Expenses, Maintenance, Insurance & Reminders."""
from __future__ import annotations

import io
import zipfile
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.ownership import (
    DEFAULT_CATEGORIES,
    compute_ownership_overview,
    evaluate_maintenance_tasks,
    evaluate_reminders,
    load_insurance_benchmarks,
    normalize_expense,
    parse_expense_receipt_text,
    validate_receipt_bytes,
)


def _make_client(tmp_path: Path) -> TestClient:
    cfg = Settings(
        data_dir=tmp_path,
        db_path=tmp_path / "test_ownership.db",
        enable_scheduler=False,
        seed_sample_data=False,
        strict_outbound_urls=False,
    )
    db = Database(cfg.db_path)
    app = create_app(app_settings=cfg, db=db)
    return TestClient(app)


def test_default_categories_and_fuel_sync_zero_duplicates(tmp_path: Path):
    client = _make_client(tmp_path)
    # Seed a vehicle
    vr = client.post("/api/my-vehicles", json={
        "make": "Toyota",
        "model": "Avensis",
        "year": 2009,
        "fuel_type": "petrol",
        "tank_litres": 60,
        "cons_combined_l100": 7.5,
        "annual_distance_km": 15000,
        "current_odometer_km": 280000,
        "purchase_date": "2024-01-01",
        "purchase_price_sek": 75000,
        "estimated_value_sek": 55000,
        "ownership_type": "owned",
        "is_active": True,
    })
    assert vr.status_code == 200, vr.text
    vid = vr.json()["id"]

    # Create two fill-ups (must auto-sync into unified expenses exactly once each)
    f1 = client.post("/api/fuel-log", json={
        "filled_at": "2026-11-01T10:00",
        "station_name": "INGO · Halmstad",
        "fuel_type": "bensin_95",
        "odometer_km": 280000,
        "litres": 40.0,
        "effective_price_sek": 18.00,
        "is_full_tank": True,
    })
    assert f1.status_code == 200, f1.text
    f2 = client.post("/api/fuel-log", json={
        "filled_at": "2026-12-01T10:00",
        "station_name": "Preem · Halmstad",
        "fuel_type": "bensin_95",
        "odometer_km": 281000,
        "litres": 45.0,
        "effective_price_sek": 17.50,
        "is_full_tank": True,
    })
    assert f2.status_code == 200, f2.text

    exps = client.get("/api/ownership/expenses").json()
    fuel_exps = [e for e in exps["expenses"] if e["source_type"] == "fuel_log"]
    assert len(fuel_exps) == 2
    assert exps["total_sek"] == pytest.approx(720.0 + 787.5, abs=0.01)

    # Attempting to delete a fuel_log-linked expense directly from Expenses is rejected
    bad_del = client.delete(f"/api/ownership/expenses/{fuel_exps[0]['id']}")
    assert bad_del.status_code == 400

    # Updating fill-up updates linked expense in place (still 2 entries, no duplicate!)
    upd = client.patch(f"/api/fuel-log/{f1.json()['id']}", json={"litres": 50.0, "effective_price_sek": 18.00})
    assert upd.status_code == 200
    exps2 = client.get("/api/ownership/expenses").json()
    assert len([e for e in exps2["expenses"] if e["source_type"] == "fuel_log"]) == 2
    assert exps2["total_sek"] == pytest.approx(900.0 + 787.5, abs=0.01)

    # Deleting fill-up removes linked expense automatically
    dr = client.delete(f"/api/fuel-log/{f1.json()['id']}")
    assert dr.status_code == 200
    exps3 = client.get("/api/ownership/expenses").json()
    assert len([e for e in exps3["expenses"] if e["source_type"] == "fuel_log"]) == 1
    assert exps3["total_sek"] == pytest.approx(787.5, abs=0.01)


def test_recurring_expenses_duplicate_prevention(tmp_path: Path):
    client = _make_client(tmp_path)
    r = client.post("/api/ownership/recurring", json={
        "category": "parking_garage",
        "amount": 500.0,
        "merchant": "Aimo Park",
        "description": "Garage spot",
        "recurrence_freq": "monthly",
        "start_date": "2026-10-01",
    })
    assert r.status_code == 200, r.text
    first_count = client.get("/api/ownership/expenses").json()["count"]
    assert first_count >= 1

    # Re-running generator must produce 0 duplicates
    g2 = client.post("/api/ownership/recurring/generate").json()
    assert g2["generated"] == 0
    second_count = client.get("/api/ownership/expenses").json()["count"]
    assert second_count == first_count


def test_tco_owned_vs_leased_and_loan_principal_exclusion():
    today = date(2026, 12, 29)
    cats = DEFAULT_CATEGORIES
    expenses = [
        {"expense_date": "2026-06-01", "amount_sek": 1000.0, "category": "fuel_charging", "is_loan_principal": False},
        {"expense_date": "2026-06-05", "amount_sek": 500.0, "category": "insurance", "is_loan_principal": False},
        {"expense_date": "2026-06-10", "amount_sek": 300.0, "category": "financing_leasing", "is_loan_principal": False},
        {"expense_date": "2026-06-10", "amount_sek": 2500.0, "category": "financing_leasing", "is_loan_principal": True},
    ]
    owned_v = [{
        "id": 1, "make": "Volvo", "model": "V60", "ownership_type": "owned",
        "purchase_date": "2025-12-29", "purchase_price_sek": 200000, "estimated_value_sek": 163500,
        "annual_distance_km": 15000,
    }]
    ov = compute_ownership_overview(
        expenses=expenses, categories=cats, vehicles=owned_v,
        recurring_rules=[], budgets=[], fill_ups=[], maintenance_records=[],
        range_key="current_year", today=today,
    )
    assert ov["summary"]["actual_cash_expenses_sek"] == pytest.approx(1800.0, abs=0.01)
    assert ov["summary"]["loan_principal_excluded_sek"] == pytest.approx(2500.0, abs=0.01)
    assert ov["summary"]["fixed_costs_sek"] == pytest.approx(500.0, abs=0.01)
    assert ov["summary"]["variable_costs_sek"] == pytest.approx(1000.0, abs=0.01)
    assert ov["summary"]["financing_costs_sek"] == pytest.approx(300.0, abs=0.01)
    assert ov["summary"]["depreciation_sek"] > 30000
    assert ov["summary"]["total_economic_cost_sek"] == pytest.approx(
        1800.0 + ov["summary"]["depreciation_sek"], abs=0.1
    )
    assert ov["distance"]["basis"] == "estimated_annual"

    # Leased vehicle reports 0 depreciation and labels leased cleanly
    leased_v = [{
        "id": 2, "make": "VW", "model": "ID.4", "ownership_type": "leased",
        "purchase_price_sek": 500000, "estimated_value_sek": 350000, "annual_distance_km": 15000,
    }]
    ov_l = compute_ownership_overview(
        expenses=expenses, categories=cats, vehicles=leased_v,
        recurring_rules=[], budgets=[], fill_ups=[], maintenance_records=[],
        range_key="current_year", today=today,
    )
    assert ov_l["summary"]["depreciation_sek"] == 0.0
    assert ov_l["summary"]["has_leased_vehicle"] is True


def test_maintenance_sync_and_task_completion(tmp_path: Path):
    client = _make_client(tmp_path)
    vr = client.post("/api/my-vehicles", json={"make": "Skoda", "model": "Octavia", "year": 2019, "current_odometer_km": 100000})
    vid = vr.json()["id"]

    tr = client.post("/api/ownership/maintenance/tasks", json={
        "vehicle_id": vid,
        "title": "Oil & filter change",
        "interval_months": 12,
        "interval_km": 15000,
        "last_completed_date": "2025-11-01",
        "last_completed_odometer_km": 84000,
        "estimated_cost_sek": 2500,
    })
    assert tr.status_code == 200
    tid = tr.json()["id"]

    m1 = client.get("/api/ownership/maintenance").json()
    assert m1["summary"]["overdue_tasks"] == 1

    # Complete task -> creates 1 maintenance record AND exactly 1 linked expense
    comp = client.post(f"/api/ownership/maintenance/tasks/{tid}/complete", json={
        "service_date": "2026-12-29",
        "odometer_km": 100000,
        "cost_sek": 2800.0,
        "provider": "Mekonomen",
    })
    assert comp.status_code == 200
    rec_id = comp.json()["id"]
    assert comp.json()["expense_id"] is not None

    exps = client.get("/api/ownership/expenses").json()["expenses"]
    maint_exps = [e for e in exps if e["source_type"] == "maintenance"]
    assert len(maint_exps) == 1
    assert maint_exps[0]["amount_sek"] == 2800.0

    # Deleting maintenance record deletes linked expense
    client.delete(f"/api/ownership/maintenance/{rec_id}")
    exps_after = client.get("/api/ownership/expenses").json()["expenses"]
    assert len([e for e in exps_after if e["source_type"] == "maintenance"]) == 0


def test_insurance_policy_and_benchmarks(tmp_path: Path):
    client = _make_client(tmp_path)
    vr = client.post("/api/my-vehicles", json={"make": "Volvo", "model": "XC60", "year": 2021, "annual_distance_km": 15000})
    vid = vr.json()["id"]

    pr = client.post("/api/ownership/insurance", json={
        "vehicle_id": vid,
        "provider": "Folksam",
        "coverage_type": "comprehensive",
        "monthly_premium_sek": 500,
        "deductible_sek": 3000,
        "start_date": "2026-01-01",
        "renewal_date": "2027-01-05",
    })
    assert pr.status_code == 200
    pol = pr.json()
    assert pol["annual_premium_sek"] == 6000.0

    ins = client.get("/api/ownership/insurance").json()
    assert ins["active_policy"]["cost_per_mil_sek"] == 4.0
    assert any(c["id"] == "compricer" for c in ins["comparison_services"])
    assert len(ins["benchmarks"]) >= 8

    # Auto-created renewal reminder exists
    rems = client.get("/api/reminders").json()["reminders"]
    assert any(r["reminder_type"] == "insurance_renewal" for r in rems)

    # Log payment adds 1 insurance expense
    lp = client.post(f"/api/ownership/insurance/{pol['id']}/log-payment", json={
        "expense_date": "2026-12-01",
        "amount_sek": 500,
        "period_label": "Dec 2026",
    })
    assert lp.status_code == 200
    assert len([e for e in client.get("/api/ownership/expenses").json()["expenses"] if e["category"] == "insurance"]) == 1


def test_receipt_upload_security_and_full_backup_zip(tmp_path: Path):
    client = _make_client(tmp_path)
    er = client.post("/api/ownership/expenses", json={
        "expense_date": "2026-12-20",
        "amount": 350.0,
        "category": "wash_detailing",
        "merchant": "Circle K Tvätt",
    })
    eid = er.json()["expense"]["id"]

    # Reject fake executable/text disguised as PNG
    bad = client.post(
        f"/api/ownership/expenses/{eid}/receipt",
        files={"file": ("evil.png", b"not-an-image", "image/png")},
    )
    assert bad.status_code == 400

    # Accept valid PNG magic bytes
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    ok = client.post(
        f"/api/ownership/expenses/{eid}/receipt",
        files={"file": ("wash_receipt.png", png_bytes, "image/png")},
    )
    assert ok.status_code == 200
    assert ok.json()["has_receipt"] is True

    dl = client.get(f"/api/ownership/expenses/{eid}/receipt")
    assert dl.status_code == 200
    assert dl.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in dl.headers.get("content-disposition", "")

    # Full backup ZIP contains SQLite DB + uploaded receipt
    zres = client.get("/api/backup/full.zip")
    assert zres.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zres.content)) as zf:
        names = zf.namelist()
        assert "fuel_tracker.db" in names
        assert any(n.startswith("receipts/") for n in names)


def test_expense_receipt_parser_and_csv_roundtrip(tmp_path: Path):
    parsed = parse_expense_receipt_text("Mekonomen Bilverkstad\n2026-11-18\nService och oljebyte\nMätarställning: 142 500\nTotalt att betala: 3 450,00 SEK")
    assert parsed["expense_date"] == "2026-11-18"
    assert parsed["amount"] == 3450.0
    assert parsed["category"] == "scheduled_maintenance"
    assert parsed["odometer_km"] == 142500.0
    assert parsed["requires_confirmation"] is True

    client = _make_client(tmp_path)
    client.post("/api/ownership/expenses", json={"expense_date": "2026-12-01", "amount": 250.0, "category": "parking_garage", "merchant": "EasyPark"})
    csv_txt = client.get("/api/ownership/expenses/export.csv").text
    assert "EasyPark" in csv_txt

    # Re-importing same CSV skips duplicate
    imp = client.post("/api/ownership/expenses/import.csv", files={"file": ("exp.csv", csv_txt.encode("utf-8"), "text/csv")}).json()
    assert imp["imported"] == 0
    assert imp["skipped"] == 1
    assert load_insurance_benchmarks()["metadata"]["no_invented_coefficients"] is True
