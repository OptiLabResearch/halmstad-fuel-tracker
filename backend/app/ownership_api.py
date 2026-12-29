"""FastAPI router for Ownership Costs, Expenses, Maintenance, Insurance, Reminders & Full Backup."""
from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .ownership import (
    ALLOWED_FREQUENCIES,
    MAX_RECEIPT_BYTES,
    compute_ownership_overview,
    evaluate_maintenance_tasks,
    evaluate_reminders,
    load_insurance_benchmarks,
    normalize_expense,
    parse_date_safe,
    parse_expense_receipt_text,
    round_sek,
    stockholm_today,
    validate_receipt_bytes,
)

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 5000


class CategoryIn(BaseModel):
    key: str = Field(..., min_length=2, max_length=48)
    label: str = Field(..., min_length=2, max_length=60)
    cost_type: str = Field("variable", pattern="^(fixed|variable|financing)$")
    color: str = Field("#64748b", max_length=20)
    subcategories: list[str] = Field(default_factory=list)


class ExpenseIn(BaseModel):
    vehicle_id: Optional[int] = None
    expense_date: str
    amount: float = Field(..., ge=0, le=5_000_000)
    currency: str = Field("SEK", max_length=6)
    category: str = Field("other", max_length=60)
    subcategory: str = Field("", max_length=80)
    merchant: str = Field("", max_length=120)
    description: str = Field("", max_length=240)
    notes: str = Field("", max_length=1000)
    odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    is_recurring: bool = False
    recurrence_freq: Optional[str] = None
    is_loan_principal: bool = False
    create_recurring_rule: bool = False


class ExpensePatch(BaseModel):
    vehicle_id: Optional[int] = None
    expense_date: Optional[str] = None
    amount: Optional[float] = Field(None, ge=0, le=5_000_000)
    currency: Optional[str] = Field(None, max_length=6)
    category: Optional[str] = Field(None, max_length=60)
    subcategory: Optional[str] = Field(None, max_length=80)
    merchant: Optional[str] = Field(None, max_length=120)
    description: Optional[str] = Field(None, max_length=240)
    notes: Optional[str] = Field(None, max_length=1000)
    odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    is_recurring: Optional[bool] = None
    recurrence_freq: Optional[str] = None
    is_loan_principal: Optional[bool] = None


class RecurringRuleIn(BaseModel):
    vehicle_id: Optional[int] = None
    category: str = Field(..., max_length=60)
    subcategory: str = Field("", max_length=80)
    amount: float = Field(..., gt=0, le=5_000_000)
    currency: str = Field("SEK", max_length=6)
    merchant: str = Field("", max_length=120)
    description: str = Field("", max_length=240)
    notes: str = Field("", max_length=1000)
    recurrence_freq: str = Field("monthly", pattern="^(weekly|monthly|quarterly|semi_annual|annual)$")
    start_date: str
    end_date: Optional[str] = None
    is_loan_principal: bool = False
    enabled: bool = True


class RecurringRulePatch(BaseModel):
    amount: Optional[float] = Field(None, gt=0, le=5_000_000)
    merchant: Optional[str] = Field(None, max_length=120)
    description: Optional[str] = Field(None, max_length=240)
    recurrence_freq: Optional[str] = Field(None, pattern="^(weekly|monthly|quarterly|semi_annual|annual)$")
    end_date: Optional[str] = None
    next_due_date: Optional[str] = None
    enabled: Optional[bool] = None


class BudgetIn(BaseModel):
    vehicle_id: Optional[int] = None
    category: str = Field("all", max_length=60)
    period: str = Field("monthly", pattern="^(monthly|annual)$")
    amount_sek: float = Field(..., gt=0, le=5_000_000)
    alert_threshold_pct: float = Field(80.0, ge=10.0, le=100.0)


class MaintenanceRecordIn(BaseModel):
    vehicle_id: Optional[int] = None
    service_date: str
    record_type: str = Field("workshop", pattern="^(scheduled_service|oil_filter|workshop|diy|parts|tyres|tyre_swap|inspection|other)$")
    title: str = Field(..., min_length=2, max_length=160)
    provider: str = Field("", max_length=120)
    odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    parts_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    labour_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    status: str = Field("completed", pattern="^(scheduled|completed)$")
    next_service_date: Optional[str] = None
    next_service_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    notes: str = Field("", max_length=1000)
    task_id: Optional[int] = None
    sync_expense: bool = True


class MaintenanceRecordPatch(BaseModel):
    vehicle_id: Optional[int] = None
    service_date: Optional[str] = None
    record_type: Optional[str] = Field(None, pattern="^(scheduled_service|oil_filter|workshop|diy|parts|tyres|tyre_swap|inspection|other)$")
    title: Optional[str] = Field(None, min_length=2, max_length=160)
    provider: Optional[str] = Field(None, max_length=120)
    odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    parts_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    labour_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    status: Optional[str] = Field(None, pattern="^(scheduled|completed)$")
    next_service_date: Optional[str] = None
    next_service_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    notes: Optional[str] = Field(None, max_length=1000)


class MaintenanceTaskIn(BaseModel):
    vehicle_id: Optional[int] = None
    title: str = Field(..., min_length=2, max_length=160)
    task_type: str = Field("scheduled_maintenance", max_length=40)
    interval_months: Optional[int] = Field(None, ge=1, le=240)
    interval_km: Optional[float] = Field(None, ge=500, le=500_000)
    last_completed_date: Optional[str] = None
    last_completed_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    next_due_date: Optional[str] = None
    next_due_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    estimated_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    notes: str = Field("", max_length=500)


class MaintenanceTaskPatch(BaseModel):
    title: Optional[str] = Field(None, min_length=2, max_length=160)
    interval_months: Optional[int] = Field(None, ge=1, le=240)
    interval_km: Optional[float] = Field(None, ge=500, le=500_000)
    last_completed_date: Optional[str] = None
    last_completed_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    next_due_date: Optional[str] = None
    next_due_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    estimated_cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    notes: Optional[str] = Field(None, max_length=500)
    enabled: Optional[bool] = None


class TaskCompleteIn(BaseModel):
    service_date: str
    odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    cost_sek: Optional[float] = Field(None, ge=0, le=500_000)
    provider: str = Field("", max_length=120)
    notes: str = Field("", max_length=1000)


class InsurancePolicyIn(BaseModel):
    vehicle_id: Optional[int] = None
    provider: str = Field(..., min_length=2, max_length=100)
    policy_number: str = Field("", max_length=60)
    coverage_type: str = Field("comprehensive", pattern="^(traffic|partial|comprehensive)$")
    monthly_premium_sek: Optional[float] = Field(None, ge=0, le=50_000)
    annual_premium_sek: Optional[float] = Field(None, ge=0, le=600_000)
    annual_insured_km: Optional[float] = Field(None, ge=100, le=300_000)
    deductible_sek: Optional[float] = Field(None, ge=0, le=100_000)
    start_date: str
    renewal_date: Optional[str] = None
    end_date: Optional[str] = None
    is_active: bool = True
    notes: str = Field("", max_length=800)


class InsurancePolicyPatch(BaseModel):
    provider: Optional[str] = Field(None, min_length=2, max_length=100)
    policy_number: Optional[str] = Field(None, max_length=60)
    coverage_type: Optional[str] = Field(None, pattern="^(traffic|partial|comprehensive)$")
    monthly_premium_sek: Optional[float] = Field(None, ge=0, le=50_000)
    annual_premium_sek: Optional[float] = Field(None, ge=0, le=600_000)
    annual_insured_km: Optional[float] = Field(None, ge=100, le=300_000)
    deductible_sek: Optional[float] = Field(None, ge=0, le=100_000)
    start_date: Optional[str] = None
    renewal_date: Optional[str] = None
    end_date: Optional[str] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = Field(None, max_length=800)


class InsurancePaymentIn(BaseModel):
    expense_date: str
    amount_sek: Optional[float] = Field(None, gt=0, le=600_000)
    period_label: str = Field("Monthly premium", max_length=80)
    notes: str = Field("", max_length=500)


class ReminderIn(BaseModel):
    vehicle_id: Optional[int] = None
    reminder_type: str = Field(
        "custom",
        pattern="^(insurance_renewal|vehicle_tax|inspection|scheduled_maintenance|mileage_maintenance|tyre_change|budget_threshold|custom)$",
    )
    title: str = Field(..., min_length=2, max_length=160)
    description: str = Field("", max_length=600)
    due_date: Optional[str] = None
    due_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    lead_days: int = Field(14, ge=0, le=365)
    recurrence_freq: Optional[str] = Field(None, pattern="^(weekly|monthly|quarterly|semi_annual|annual)$")


class ReminderPatch(BaseModel):
    vehicle_id: Optional[int] = None
    title: Optional[str] = Field(None, min_length=2, max_length=160)
    description: Optional[str] = Field(None, max_length=600)
    due_date: Optional[str] = None
    due_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    lead_days: Optional[int] = Field(None, ge=0, le=365)
    recurrence_freq: Optional[str] = None
    status: Optional[str] = Field(None, pattern="^(active|completed|dismissed)$")


class ExpenseReceiptParseIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=15000)


def _safe_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def build_ownership_router(svc: Any, require_admin: Callable[..., None]) -> APIRouter:
    router = APIRouter()
    odb = svc.ownership_db

    def _valid_cat_keys() -> set[str]:
        return {c["key"] for c in odb.list_categories()}

    def _default_vehicle_id(vid: int | None) -> int | None:
        if vid is not None:
            return vid
        vehicles = svc.db.list_user_vehicles()
        active = next((v for v in vehicles if v["is_active"]), vehicles[0] if vehicles else None)
        return int(active["id"]) if active else None

    # ---- Compact Overview Summary (no duplication of sub-pages) ----
    @router.get("/api/overview/summary", tags=["overview"])
    async def overview_summary():
        vehicles = svc.db.list_user_vehicles()
        active = next((v for v in vehicles if v["is_active"]), vehicles[0] if vehicles else None)
        active_vid = active["id"] if active else None
        # Generate any due recurring expenses lazily & idempotently
        odb.generate_due_recurring_expenses()
        fuel_log = svc.get_fuel_log_analytics(period="rolling_12m" if False else "year", vehicle_id=active_vid)
        own = compute_ownership_overview(
            expenses=odb.list_expenses(limit=5000),
            categories=odb.list_categories(),
            vehicles=vehicles,
            recurring_rules=odb.list_recurring_rules(),
            budgets=odb.list_budgets(),
            fill_ups=svc.db.list_fill_ups(),
            maintenance_records=odb.list_maintenance_records(),
            range_key="current_month",
            vehicle_id=active_vid,
        )
        own_ytd = compute_ownership_overview(
            expenses=odb.list_expenses(limit=5000),
            categories=odb.list_categories(),
            vehicles=vehicles,
            recurring_rules=odb.list_recurring_rules(),
            budgets=odb.list_budgets(),
            fill_ups=svc.db.list_fill_ups(),
            maintenance_records=odb.list_maintenance_records(),
            range_key="current_year",
            vehicle_id=active_vid,
        )
        odos = odb.get_latest_odometers()
        reminders = evaluate_reminders(odb.list_reminders(vehicle_id=active_vid), odos)
        maint_tasks = evaluate_maintenance_tasks(odb.list_maintenance_tasks(vehicle_id=active_vid), odos)
        attention_rem = [r for r in reminders if r["computed_state"] in ("overdue", "upcoming")]
        attention_maint = [t for t in maint_tasks if t["status"] in ("overdue", "due_soon")]
        return {
            "active_vehicle": (
                {
                    "id": active["id"],
                    "name": active.get("nickname") or f"{active['make']} {active['model']}".strip(),
                    "year": active.get("year"),
                    "fuel_type": active.get("fuel_type"),
                    "latest_odometer_km": odos.get(active["id"]),
                }
                if active
                else None
            ),
            "fuel_summary": {
                "avg_consumption_l_per_10km": fuel_log.get("avg_consumption_l_per_10km"),
                "cost_per_mil_sek": fuel_log.get("cost_per_mil_sek"),
                "weighted_avg_price_sek": fuel_log.get("weighted_avg_price_sek"),
                "ytd_spend_sek": fuel_log.get("spend_total_sek"),
                "ytd_distance_km": fuel_log.get("distance_km"),
            },
            "ownership_summary": {
                "month_cash_sek": own["summary"]["actual_cash_expenses_sek"],
                "ytd_cash_sek": own_ytd["summary"]["actual_cash_expenses_sek"],
                "est_annual_economic_sek": own_ytd["summary"]["estimated_annual_economic_sek"],
                "cost_per_mil_cash_sek": own_ytd["summary"]["cost_per_mil_cash_sek"],
                "distance_basis": own_ytd["distance"]["basis"],
            },
            "upcoming_count": len(attention_rem) + len(attention_maint),
            "overdue_count": sum(1 for r in reminders if r["computed_state"] == "overdue")
            + sum(1 for t in maint_tasks if t["status"] == "overdue"),
            "next_item": (attention_rem[0]["title"] if attention_rem else (attention_maint[0]["title"] if attention_maint else None)),
        }

    # ---- Ownership Overview (TCO Dashboard) ----
    @router.get("/api/ownership/overview", tags=["ownership"])
    async def ownership_overview(
        range: str = Query("rolling_12m", pattern="^(current_month|current_year|previous_year|rolling_12m|all_time|custom)$"),
        start_date: Optional[str] = Query(None),
        end_date: Optional[str] = Query(None),
        vehicle_id: Optional[int] = Query(None),
        category: Optional[str] = Query(None),
    ):
        odb.generate_due_recurring_expenses()
        try:
            data = compute_ownership_overview(
                expenses=odb.list_expenses(limit=5000),
                categories=odb.list_categories(),
                vehicles=svc.db.list_user_vehicles(),
                recurring_rules=odb.list_recurring_rules(),
                budgets=odb.list_budgets(),
                fill_ups=svc.db.list_fill_ups(),
                maintenance_records=odb.list_maintenance_records(),
                range_key=range,
                start_date=start_date,
                end_date=end_date,
                vehicle_id=vehicle_id,
                category_filter=category,
            )
            data["categories"] = odb.list_categories()
            data["vehicles"] = [
                {
                    "id": v["id"],
                    "name": v.get("nickname") or f"{v['make']} {v['model']}".strip(),
                    "year": v.get("year"),
                    "ownership_type": v.get("ownership_type", "owned"),
                    "is_active": v["is_active"],
                }
                for v in svc.db.list_user_vehicles()
            ]
            return data
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---- Categories ----
    @router.get("/api/ownership/categories", tags=["ownership"])
    async def list_categories():
        return {"categories": odb.list_categories()}

    @router.post("/api/ownership/categories", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_category(payload: CategoryIn):
        safe_key = re.sub(r"[^a-z0-9_]", "_", payload.key.strip().lower()).strip("_")
        if len(safe_key) < 2:
            raise HTTPException(status_code=400, detail="Category key must contain at least 2 alphanumeric characters.")
        if safe_key in _valid_cat_keys():
            raise HTTPException(status_code=409, detail="Category key already exists.")
        return odb.create_custom_category(safe_key, payload.label, payload.cost_type, payload.color, payload.subcategories)

    @router.delete("/api/ownership/categories/{key}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_category(key: str):
        if not odb.delete_custom_category(key):
            raise HTTPException(status_code=404, detail="Custom category not found (built-in categories cannot be deleted).")
        return {"deleted": key}

    # ---- Expenses ----
    @router.get("/api/ownership/expenses", tags=["ownership"])
    async def list_expenses(
        vehicle_id: Optional[int] = Query(None),
        category: Optional[str] = Query(None),
        start_date: Optional[str] = Query(None),
        end_date: Optional[str] = Query(None),
        search: Optional[str] = Query(None),
        sort: str = Query("date_desc", pattern="^(date_desc|date_asc|amount_desc|amount_asc|category)$"),
        limit: int = Query(500, ge=1, le=5000),
    ):
        odb.generate_due_recurring_expenses()
        items = odb.list_expenses(
            vehicle_id=vehicle_id,
            category=category,
            start_date=start_date,
            end_date=end_date,
            search=search,
            sort=sort,
            limit=limit,
        )
        total = round_sek(sum(float(x.get("amount_sek") or 0) for x in items if not x.get("is_loan_principal")))
        return {
            "count": len(items),
            "total_sek": total,
            "expenses": items,
            "categories": odb.list_categories(),
            "recurring_rules": odb.list_recurring_rules(),
        }

    @router.post("/api/ownership/expenses", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_expense(payload: ExpenseIn):
        raw = payload.model_dump()
        create_rule = bool(raw.pop("create_recurring_rule", False))
        raw["vehicle_id"] = _default_vehicle_id(raw.get("vehicle_id"))
        try:
            norm = normalize_expense(raw, valid_categories=_valid_cat_keys())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # Optional recurring rule auto-creation
        rule = None
        if norm["is_recurring"] and create_rule:
            from .ownership import next_occurrence, period_key_for_date
            ed = parse_date_safe(norm["expense_date"])
            rule = odb.create_recurring_rule({
                **norm,
                "start_date": norm["expense_date"],
                "next_due_date": next_occurrence(ed, norm["recurrence_freq"]).isoformat(),
            })
            norm["recurring_rule_id"] = rule["id"]
            norm["recurring_period_key"] = period_key_for_date(ed, norm["recurrence_freq"])

        created = odb.create_expense(norm)
        return {"expense": created, "recurring_rule": rule}

    @router.patch("/api/ownership/expenses/{expense_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def update_expense(expense_id: int, payload: ExpensePatch):
        cur = odb.get_expense(expense_id)
        if not cur:
            raise HTTPException(status_code=404, detail="Expense not found")
        if cur.get("source_type") == "fuel_log":
            raise HTTPException(status_code=400, detail="Edit Fuel Log entries on the Fuel Log page to prevent data drift.")
        merged = {**cur, **payload.model_dump(exclude_unset=True)}
        try:
            norm = normalize_expense(merged, valid_categories=_valid_cat_keys())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        updated = odb.update_expense(expense_id, norm)
        # Keep linked maintenance record cost/date aligned if edited here
        if updated and updated.get("source_type") == "maintenance" and updated.get("source_id"):
            odb.update_maintenance_record(
                int(updated["source_id"]),
                {
                    "cost_sek": updated["amount_sek"],
                    "service_date": updated["expense_date"],
                    "provider": updated["merchant"],
                },
            )
        return updated

    @router.delete("/api/ownership/expenses/{expense_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_expense(expense_id: int):
        try:
            deleted = odb.delete_expense(expense_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not deleted:
            raise HTTPException(status_code=404, detail="Expense not found")
        return {"deleted": expense_id}

    @router.post("/api/ownership/expenses/parse-receipt", tags=["ownership"])
    async def parse_expense_receipt(payload: ExpenseReceiptParseIn):
        return parse_expense_receipt_text(payload.text)

    @router.post("/api/ownership/expenses/{expense_id}/receipt", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def upload_expense_receipt(expense_id: int, file: UploadFile = File(...)):
        if not odb.get_expense(expense_id):
            raise HTTPException(status_code=404, detail="Expense not found")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RECEIPT_BYTES:
                raise HTTPException(status_code=413, detail="Receipt exceeds 8 MB limit.")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            mime, ext = validate_receipt_bytes(raw, file.content_type, file.filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        updated = odb.save_receipt(expense_id, raw, file.filename or f"receipt{ext}", mime, ext)
        return updated

    @router.get("/api/ownership/expenses/{expense_id}/receipt", tags=["ownership"])
    async def download_expense_receipt(expense_id: int):
        found = odb.get_receipt_file(expense_id)
        if not found:
            raise HTTPException(status_code=404, detail="Receipt not found")
        path, mime, orig_name = found
        safe_name = re.sub(r'[^a-zA-Z0-9._\- ]', "_", orig_name).strip() or f"receipt{path.suffix}"
        return FileResponse(
            str(path),
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.delete("/api/ownership/expenses/{expense_id}/receipt", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def remove_expense_receipt(expense_id: int):
        updated = odb.delete_receipt(expense_id)
        if not updated:
            raise HTTPException(status_code=404, detail="Expense not found")
        return updated

    @router.get("/api/ownership/expenses/export.csv", tags=["ownership"])
    async def export_expenses_csv(vehicle_id: Optional[int] = Query(None)):
        cols = [
            "expense_date", "vehicle_id", "amount", "currency", "amount_sek",
            "category", "subcategory", "merchant", "description", "odometer_km",
            "is_recurring", "recurrence_freq", "is_loan_principal", "source_type", "notes",
        ]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        for row in odb.list_expenses(vehicle_id=vehicle_id, limit=5000):
            w.writerow({k: row.get(k, "") for k in cols})
        return PlainTextResponse(
            buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="tankkoll-expenses.csv"'},
        )

    @router.post("/api/ownership/expenses/import.csv", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def import_expenses_csv(file: UploadFile = File(...)):
        chunks: list[bytes] = []
        total_bytes = 0
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > MAX_CSV_BYTES:
                raise HTTPException(status_code=413, detail="CSV file exceeds 2 MB limit.")
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
        try:
            text = raw_bytes.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            raise HTTPException(status_code=400, detail="CSV file must be valid UTF-8.")
        if not text.strip():
            raise HTTPException(status_code=400, detail="CSV file is empty.")
        first_line = text.splitlines()[0]
        delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        headers = {h.strip() for h in (reader.fieldnames or []) if h}
        if not ({"expense_date", "date"} & headers) or "amount" not in headers:
            raise HTTPException(status_code=400, detail="CSV must include 'expense_date' (or 'date') and 'amount'.")
        valid_cats = _valid_cat_keys()
        default_vid = _default_vehicle_id(None)
        imported = 0
        skipped = 0
        errors: list[dict[str, Any]] = []
        for idx, r in enumerate(reader, start=2):
            if idx - 1 > MAX_CSV_ROWS:
                errors.append({"row": idx, "error": f"Row limit exceeded ({MAX_CSV_ROWS})."})
                break
            if (r.get("source_type") or "").strip().lower() == "fuel_log":
                skipped += 1
                continue
            try:
                norm = normalize_expense(
                    {
                        "vehicle_id": r.get("vehicle_id") or default_vid,
                        "expense_date": r.get("expense_date") or r.get("date"),
                        "amount": r.get("amount"),
                        "currency": r.get("currency") or "SEK",
                        "category": (r.get("category") or "other").strip().lower() if (r.get("category") or "").strip().lower() in valid_cats else "other",
                        "subcategory": r.get("subcategory") or "",
                        "merchant": r.get("merchant") or "",
                        "description": r.get("description") or "",
                        "notes": r.get("notes") or "",
                        "odometer_km": r.get("odometer_km") or None,
                        "is_recurring": str(r.get("is_recurring") or "").lower() in ("true", "1", "yes"),
                        "recurrence_freq": r.get("recurrence_freq") or None,
                        "is_loan_principal": str(r.get("is_loan_principal") or "").lower() in ("true", "1", "yes"),
                    },
                    valid_categories=valid_cats,
                )
                if odb.find_duplicate_expense(norm["expense_date"], norm["amount_sek"], norm["category"], norm["merchant"]):
                    skipped += 1
                    continue
                odb.create_expense(norm)
                imported += 1
            except ValueError as exc:
                skipped += 1
                if len(errors) < 40:
                    errors.append({"row": idx, "error": str(exc)})
        return {"imported": imported, "skipped": skipped, "errors": errors}

    # ---- Recurring Expense Rules ----
    @router.get("/api/ownership/recurring", tags=["ownership"])
    async def list_recurring():
        return {"rules": odb.list_recurring_rules()}

    @router.post("/api/ownership/recurring", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_recurring(payload: RecurringRuleIn):
        raw = payload.model_dump()
        raw["vehicle_id"] = _default_vehicle_id(raw.get("vehicle_id"))
        if raw["category"] not in _valid_cat_keys():
            raise HTTPException(status_code=400, detail=f"Unknown category: {raw['category']}")
        if not parse_date_safe(raw["start_date"]):
            raise HTTPException(status_code=400, detail="Valid start_date is required.")
        raw["amount_sek"] = round_sek(raw["amount"])
        rule = odb.create_recurring_rule(raw)
        generated = odb.generate_due_recurring_expenses()
        return {"rule": rule, "generated_count": generated}

    @router.patch("/api/ownership/recurring/{rule_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def update_recurring(rule_id: int, payload: RecurringRulePatch):
        updates = payload.model_dump(exclude_unset=True)
        if "amount" in updates and updates["amount"] is not None:
            updates["amount_sek"] = round_sek(updates["amount"])
        updated = odb.update_recurring_rule(rule_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail="Recurring rule not found")
        return updated

    @router.delete("/api/ownership/recurring/{rule_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_recurring(rule_id: int):
        if not odb.delete_recurring_rule(rule_id):
            raise HTTPException(status_code=404, detail="Recurring rule not found")
        return {"deleted": rule_id}

    @router.post("/api/ownership/recurring/generate", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def trigger_recurring_generation():
        count = odb.generate_due_recurring_expenses()
        return {"generated": count}

    # ---- Budgets ----
    @router.get("/api/ownership/budgets", tags=["ownership"])
    async def list_budgets():
        return {"budgets": odb.list_budgets()}

    @router.post("/api/ownership/budgets", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def upsert_budget(payload: BudgetIn):
        if payload.category != "all" and payload.category not in _valid_cat_keys():
            raise HTTPException(status_code=400, detail=f"Unknown category: {payload.category}")
        vid = _default_vehicle_id(payload.vehicle_id) if payload.vehicle_id is not None else None
        return odb.upsert_budget(vid, payload.category, payload.period, payload.amount_sek, payload.alert_threshold_pct)

    @router.delete("/api/ownership/budgets/{budget_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_budget(budget_id: int):
        if not odb.delete_budget(budget_id):
            raise HTTPException(status_code=404, detail="Budget not found")
        return {"deleted": budget_id}

    # ---- Service & Maintenance ----
    @router.get("/api/ownership/maintenance", tags=["ownership"])
    async def get_maintenance(vehicle_id: Optional[int] = Query(None)):
        records = odb.list_maintenance_records(vehicle_id=vehicle_id)
        odos = odb.get_latest_odometers()
        tasks = evaluate_maintenance_tasks(odb.list_maintenance_tasks(vehicle_id=vehicle_id), odos)
        total_cost = round_sek(sum(float(r["cost_sek"]) for r in records if r.get("cost_sek") is not None))
        return {
            "records": records,
            "tasks": tasks,
            "summary": {
                "record_count": len(records),
                "total_cost_sek": total_cost,
                "overdue_tasks": sum(1 for t in tasks if t["status"] == "overdue"),
                "due_soon_tasks": sum(1 for t in tasks if t["status"] == "due_soon"),
            },
            "odometers": odos,
        }

    @router.post("/api/ownership/maintenance", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_maintenance(payload: MaintenanceRecordIn):
        if not parse_date_safe(payload.service_date):
            raise HTTPException(status_code=400, detail="Valid service_date (YYYY-MM-DD) is required.")
        raw = payload.model_dump()
        sync_exp = bool(raw.pop("sync_expense", True))
        raw["vehicle_id"] = _default_vehicle_id(raw.get("vehicle_id"))
        return odb.create_maintenance_record(raw, sync_expense=sync_exp)

    @router.patch("/api/ownership/maintenance/{rec_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def update_maintenance(rec_id: int, payload: MaintenanceRecordPatch):
        updated = odb.update_maintenance_record(rec_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Maintenance record not found")
        return updated

    @router.delete("/api/ownership/maintenance/{rec_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_maintenance(rec_id: int):
        if not odb.delete_maintenance_record(rec_id):
            raise HTTPException(status_code=404, detail="Maintenance record not found")
        return {"deleted": rec_id}

    @router.post("/api/ownership/maintenance/tasks", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_maintenance_task(payload: MaintenanceTaskIn):
        raw = payload.model_dump()
        raw["vehicle_id"] = _default_vehicle_id(raw.get("vehicle_id"))
        return odb.create_maintenance_task(raw)

    @router.patch("/api/ownership/maintenance/tasks/{task_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def update_maintenance_task(task_id: int, payload: MaintenanceTaskPatch):
        updated = odb.update_maintenance_task(task_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Maintenance task not found")
        return updated

    @router.post("/api/ownership/maintenance/tasks/{task_id}/complete", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def complete_maintenance_task(task_id: int, payload: TaskCompleteIn):
        tasks = odb.list_maintenance_tasks()
        task = next((t for t in tasks if t["id"] == task_id), None)
        if not task:
            raise HTTPException(status_code=404, detail="Maintenance task not found")
        if not parse_date_safe(payload.service_date):
            raise HTTPException(status_code=400, detail="Valid service_date is required.")
        rec_type = "tyre_swap" if "tyre" in task.get("task_type", "") else (
            "inspection" if "inspection" in task.get("task_type", "") else "scheduled_service"
        )
        return odb.create_maintenance_record({
            "vehicle_id": task.get("vehicle_id"),
            "service_date": payload.service_date,
            "record_type": rec_type,
            "title": task["title"],
            "provider": payload.provider,
            "odometer_km": payload.odometer_km,
            "cost_sek": payload.cost_sek,
            "status": "completed",
            "notes": payload.notes,
            "task_id": task_id,
        }, sync_expense=True)

    @router.delete("/api/ownership/maintenance/tasks/{task_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_maintenance_task(task_id: int):
        if not odb.delete_maintenance_task(task_id):
            raise HTTPException(status_code=404, detail="Maintenance task not found")
        return {"deleted": task_id}

    # ---- Insurance & Benchmarks ----
    @router.get("/api/ownership/insurance", tags=["ownership"])
    async def get_insurance(vehicle_id: Optional[int] = Query(None)):
        policies = odb.list_insurance_policies(vehicle_id=vehicle_id)
        vehicles = svc.db.list_user_vehicles()
        v_map = {v["id"]: v for v in vehicles}
        today = stockholm_today()
        enriched = []
        for p in policies:
            v = v_map.get(p.get("vehicle_id"))
            annual_km = float(p.get("annual_insured_km") or (v.get("annual_distance_km") if v else 15000.0) or 15000.0)
            ann_prem = float(p.get("annual_premium_sek") or ((p.get("monthly_premium_sek") or 0) * 12))
            ren_d = parse_date_safe(p.get("renewal_date"))
            days_to_ren = (ren_d - today).days if ren_d else None
            enriched.append({
                **p,
                "vehicle_name": (v.get("nickname") or f"{v['make']} {v['model']}") if v else "All / Unassigned",
                "cost_per_km_sek": round(ann_prem / annual_km, 2) if (ann_prem > 0 and annual_km > 0) else None,
                "cost_per_mil_sek": round(ann_prem / (annual_km / 10.0), 2) if (ann_prem > 0 and annual_km > 0) else None,
                "days_to_renewal": days_to_ren,
            })
        bench = load_insurance_benchmarks()
        return {
            "policies": enriched,
            "active_policy": next((p for p in enriched if p["is_active"]), None),
            "comparison_services": bench.get("comparison_services", []),
            "benchmarks_meta": bench.get("metadata", {}),
            "benchmarks": bench.get("benchmarks", []),
        }

    @router.get("/api/ownership/insurance/benchmarks", tags=["ownership"])
    async def get_insurance_benchmarks(
        coverage: Optional[str] = Query(None),
        region: Optional[str] = Query(None),
    ):
        data = load_insurance_benchmarks()
        items = data.get("benchmarks", [])
        if coverage and coverage != "all":
            items = [b for b in items if b.get("coverage") == coverage]
        if region and region.strip():
            rq = region.strip().lower()
            items = [b for b in items if rq in (b.get("region") or "").lower()]
        return {
            "metadata": data.get("metadata", {}),
            "comparison_services": data.get("comparison_services", []),
            "benchmarks": items,
        }

    @router.post("/api/ownership/insurance", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def create_insurance(payload: InsurancePolicyIn):
        if not parse_date_safe(payload.start_date):
            raise HTTPException(status_code=400, detail="Valid start_date is required.")
        if payload.monthly_premium_sek is None and payload.annual_premium_sek is None:
            raise HTTPException(status_code=400, detail="Provide either monthly_premium_sek or annual_premium_sek.")
        raw = payload.model_dump()
        raw["vehicle_id"] = _default_vehicle_id(raw.get("vehicle_id"))
        return odb.create_insurance_policy(raw)

    @router.patch("/api/ownership/insurance/{policy_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def update_insurance(policy_id: int, payload: InsurancePolicyPatch):
        updated = odb.update_insurance_policy(policy_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Insurance policy not found")
        return updated

    @router.delete("/api/ownership/insurance/{policy_id}", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def delete_insurance(policy_id: int):
        if not odb.delete_insurance_policy(policy_id):
            raise HTTPException(status_code=404, detail="Insurance policy not found")
        return {"deleted": policy_id}

    @router.post("/api/ownership/insurance/{policy_id}/log-payment", tags=["ownership"], dependencies=[Depends(require_admin)])
    async def log_insurance_payment(policy_id: int, payload: InsurancePaymentIn):
        pol = odb.get_insurance_policy(policy_id)
        if not pol:
            raise HTTPException(status_code=404, detail="Insurance policy not found")
        if not parse_date_safe(payload.expense_date):
            raise HTTPException(status_code=400, detail="Valid expense_date is required.")
        amt = payload.amount_sek if payload.amount_sek is not None else (pol.get("monthly_premium_sek") or pol.get("annual_premium_sek"))
        if not amt or float(amt) <= 0:
            raise HTTPException(status_code=400, detail="Provide a valid payment amount.")
        sub_map = {
            "comprehensive": "Comprehensive (Helförsäkring)",
            "partial": "Partial (Halvförsäkring)",
            "traffic": "Traffic (Trafikförsäkring)",
        }
        return odb.create_expense(
            {
                "vehicle_id": pol.get("vehicle_id"),
                "expense_date": payload.expense_date,
                "amount": round_sek(amt),
                "currency": "SEK",
                "amount_sek": round_sek(amt),
                "category": "insurance",
                "subcategory": sub_map.get(pol.get("coverage_type", "comprehensive"), ""),
                "merchant": pol["provider"],
                "description": f"{pol['provider']} — {payload.period_label}",
                "notes": payload.notes,
                "is_recurring": False,
                "is_loan_principal": False,
            },
            source_type=None,
            source_id=None,
        )

    # ---- Unified Reminders ----
    @router.get("/api/reminders", tags=["reminders"])
    async def list_reminders(vehicle_id: Optional[int] = Query(None)):
        odos = odb.get_latest_odometers()
        evaluated = evaluate_reminders(odb.list_reminders(vehicle_id=vehicle_id), odos)
        maint_due = [
            t for t in evaluate_maintenance_tasks(odb.list_maintenance_tasks(vehicle_id=vehicle_id), odos)
            if t["status"] in ("overdue", "due_soon")
        ]
        # Budget threshold reminders computed live
        budget_alerts = []
        ov = compute_ownership_overview(
            expenses=odb.list_expenses(limit=5000),
            categories=odb.list_categories(),
            vehicles=svc.db.list_user_vehicles(),
            recurring_rules=odb.list_recurring_rules(),
            budgets=odb.list_budgets(),
            fill_ups=svc.db.list_fill_ups(),
            maintenance_records=odb.list_maintenance_records(),
            range_key="current_month",
            vehicle_id=vehicle_id,
        )
        for b in ov.get("budgets", []):
            if b["status"] in ("warning", "exceeded"):
                budget_alerts.append(b)
        return {
            "reminders": evaluated,
            "maintenance_alerts": maint_due,
            "budget_alerts": budget_alerts,
            "counts": {
                "overdue": sum(1 for r in evaluated if r["computed_state"] == "overdue"),
                "upcoming": sum(1 for r in evaluated if r["computed_state"] == "upcoming"),
                "active": sum(1 for r in evaluated if r["computed_state"] == "active"),
                "completed": sum(1 for r in evaluated if r["computed_state"] == "completed"),
                "maintenance_due": len(maint_due),
                "budget_alerts": len(budget_alerts),
            },
        }

    @router.post("/api/reminders", tags=["reminders"], dependencies=[Depends(require_admin)])
    async def create_reminder(payload: ReminderIn):
        raw = payload.model_dump()
        if not raw.get("due_date") and raw.get("due_odometer_km") is None:
            raise HTTPException(status_code=400, detail="Provide at least a due_date or due_odometer_km.")
        if raw.get("due_date") and not parse_date_safe(raw["due_date"]):
            raise HTTPException(status_code=400, detail="Invalid due_date (YYYY-MM-DD).")
        if raw.get("vehicle_id") is None and raw.get("reminder_type") != "custom":
            raw["vehicle_id"] = _default_vehicle_id(None)
        return odb.create_reminder(raw)

    @router.patch("/api/reminders/{rem_id}", tags=["reminders"], dependencies=[Depends(require_admin)])
    async def update_reminder(rem_id: int, payload: ReminderPatch):
        updated = odb.update_reminder(rem_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="Reminder not found")
        return updated

    @router.post("/api/reminders/{rem_id}/complete", tags=["reminders"], dependencies=[Depends(require_admin)])
    async def complete_reminder(rem_id: int):
        updated = odb.complete_reminder(rem_id)
        if not updated:
            raise HTTPException(status_code=404, detail="Reminder not found")
        return updated

    @router.delete("/api/reminders/{rem_id}", tags=["reminders"], dependencies=[Depends(require_admin)])
    async def delete_reminder(rem_id: int):
        if not odb.delete_reminder(rem_id):
            raise HTTPException(status_code=404, detail="Reminder not found")
        return {"deleted": rem_id}

    # ---- Full Backup ZIP (SQLite online backup + receipt attachments) ----
    @router.get("/api/backup/full.zip", tags=["system"], dependencies=[Depends(require_admin)])
    async def backup_full_zip():
        fd_db, tmp_db = tempfile.mkstemp(suffix=".db")
        os.close(fd_db)
        fd_zip, tmp_zip = tempfile.mkstemp(suffix=".zip")
        os.close(fd_zip)
        try:
            with closing(sqlite3.connect(str(svc.db.db_path))) as src, closing(sqlite3.connect(tmp_db)) as dst:
                src.backup(dst)
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(tmp_db, arcname="fuel_tracker.db")
                rdir = odb.receipts_dir
                if rdir.exists():
                    for p in rdir.iterdir():
                        if p.is_file():
                            zf.write(p, arcname=f"receipts/{p.name}")
        except Exception:
            _safe_unlink(tmp_db)
            _safe_unlink(tmp_zip)
            raise
        _safe_unlink(tmp_db)
        return FileResponse(
            tmp_zip,
            media_type="application/zip",
            filename="tankkoll-full-backup.zip",
            background=BackgroundTask(_safe_unlink, tmp_zip),
        )

    return router
