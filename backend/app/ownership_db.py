"""SQLite schema extensions, safe migrations, and CRUD for unified vehicle ownership."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import utcnow_iso
from .fuel_log import parse_fill_dt, STOCKHOLM_TZ
from .ownership import (
    DEFAULT_CATEGORIES,
    add_months,
    annual_multiplier,
    next_occurrence,
    parse_date_safe,
    period_key_for_date,
    round_sek,
    stockholm_today,
)

OWNERSHIP_SCHEMA = """
CREATE TABLE IF NOT EXISTS expense_categories (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    cost_type TEXT NOT NULL DEFAULT 'variable',
    icon TEXT NOT NULL DEFAULT 'dots',
    color TEXT NOT NULL DEFAULT '#64748b',
    subcategories_json TEXT NOT NULL DEFAULT '[]',
    is_custom INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 100
);

CREATE TABLE IF NOT EXISTS recurring_expense_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'SEK',
    amount_sek REAL NOT NULL,
    merchant TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    recurrence_freq TEXT NOT NULL DEFAULT 'monthly',
    start_date TEXT NOT NULL,
    end_date TEXT,
    next_due_date TEXT NOT NULL,
    is_loan_principal INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    source_type TEXT,
    source_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    expense_date TEXT NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'SEK',
    amount_sek REAL NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL DEFAULT '',
    merchant TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    odometer_km REAL,
    receipt_path TEXT,
    receipt_name TEXT,
    receipt_mime TEXT,
    is_recurring INTEGER NOT NULL DEFAULT 0,
    recurrence_freq TEXT,
    recurring_rule_id INTEGER,
    recurring_period_key TEXT,
    is_loan_principal INTEGER NOT NULL DEFAULT 0,
    source_type TEXT,
    source_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE SET NULL,
    FOREIGN KEY (recurring_rule_id) REFERENCES recurring_expense_rules(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_vehicle_date ON expenses(vehicle_id, expense_date DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category);
CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_unique_source
    ON expenses(source_type, source_id)
    WHERE source_type IS NOT NULL AND source_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_expenses_unique_recurring_period
    ON expenses(recurring_rule_id, recurring_period_key)
    WHERE recurring_rule_id IS NOT NULL AND recurring_period_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS expense_budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    category TEXT NOT NULL DEFAULT 'all',
    period TEXT NOT NULL DEFAULT 'monthly',
    amount_sek REAL NOT NULL,
    alert_threshold_pct REAL NOT NULL DEFAULT 80.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS maintenance_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    service_date TEXT NOT NULL,
    record_type TEXT NOT NULL DEFAULT 'workshop',
    title TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    odometer_km REAL,
    cost_sek REAL,
    parts_cost_sek REAL,
    labour_cost_sek REAL,
    status TEXT NOT NULL DEFAULT 'completed',
    next_service_date TEXT,
    next_service_odometer_km REAL,
    notes TEXT NOT NULL DEFAULT '',
    task_id INTEGER,
    expense_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_maint_vehicle_date ON maintenance_records(vehicle_id, service_date DESC);

CREATE TABLE IF NOT EXISTS maintenance_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'scheduled_maintenance',
    interval_months INTEGER,
    interval_km REAL,
    last_completed_date TEXT,
    last_completed_odometer_km REAL,
    next_due_date TEXT,
    next_due_odometer_km REAL,
    estimated_cost_sek REAL,
    notes TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS insurance_policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    provider TEXT NOT NULL,
    policy_number TEXT NOT NULL DEFAULT '',
    coverage_type TEXT NOT NULL DEFAULT 'comprehensive',
    monthly_premium_sek REAL,
    annual_premium_sek REAL,
    annual_insured_km REAL,
    deductible_sek REAL,
    start_date TEXT NOT NULL,
    renewal_date TEXT,
    end_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER,
    reminder_type TEXT NOT NULL DEFAULT 'custom',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    due_date TEXT,
    due_odometer_km REAL,
    lead_days INTEGER NOT NULL DEFAULT 14,
    recurrence_freq TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    completed_at TEXT,
    last_notified_at TEXT,
    source_type TEXT,
    source_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (vehicle_id) REFERENCES user_vehicles(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_reminders_status ON reminders(status, due_date);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reminders_unique_source
    ON reminders(source_type, source_id, reminder_type)
    WHERE source_type IS NOT NULL AND source_id IS NOT NULL;
"""


def _row_to_category(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_custom"] = bool(d.get("is_custom"))
    try:
        d["subcategories"] = json.loads(d.pop("subcategories_json") or "[]")
    except (TypeError, ValueError):
        d["subcategories"] = []
    return d


def _row_to_expense(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_recurring"] = bool(d.get("is_recurring"))
    d["is_loan_principal"] = bool(d.get("is_loan_principal"))
    d["has_receipt"] = bool(d.get("receipt_path"))
    d["is_linked"] = d.get("source_type") in ("fuel_log", "maintenance", "insurance")
    return d


def _row_to_recurring(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    d["is_loan_principal"] = bool(d.get("is_loan_principal"))
    return d


def _row_to_policy(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["is_active"] = bool(d.get("is_active"))
    return d


def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    return d


def init_ownership_schema(db: Any) -> None:
    """Run idempotent schema setup, additive column migrations, category seeding & fuel backfill."""
    with db._conn() as conn:
        # Additive columns on existing tables (safe for live production DBs)
        db._ensure_column(conn, "fill_ups", "vehicle_id", "INTEGER")
        db._ensure_column(conn, "user_vehicles", "current_odometer_km", "REAL")
        db._ensure_column(conn, "user_vehicles", "purchase_date", "TEXT")
        db._ensure_column(conn, "user_vehicles", "purchase_price_sek", "REAL")
        db._ensure_column(conn, "user_vehicles", "estimated_value_sek", "REAL")
        db._ensure_column(conn, "user_vehicles", "estimated_value_updated_at", "TEXT")
        db._ensure_column(conn, "user_vehicles", "ownership_type", "TEXT NOT NULL DEFAULT 'owned'")
        db._ensure_column(conn, "user_vehicles", "monthly_lease_sek", "REAL")
        db._ensure_column(conn, "user_vehicles", "reg_number", "TEXT NOT NULL DEFAULT ''")
        db._ensure_column(conn, "user_vehicles", "engine_label", "TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fill_ups_vehicle ON fill_ups(vehicle_id)")

        conn.executescript(OWNERSHIP_SCHEMA)

        # Seed built-in expense categories (insert-or-ignore so custom edits remain)
        for idx, cat in enumerate(DEFAULT_CATEGORIES):
            conn.execute(
                """
                INSERT OR IGNORE INTO expense_categories
                    (key, label, cost_type, icon, color, subcategories_json, is_custom, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    cat["key"],
                    cat["label"],
                    cat["cost_type"],
                    cat["icon"],
                    cat["color"],
                    json.dumps(cat["subcategories"], ensure_ascii=False),
                    idx + 1,
                ),
            )

        # Retain the original ID for review when repairing legacy orphan references.
        conn.execute("""CREATE TABLE IF NOT EXISTS orphaned_fill_up_vehicles (
            fill_up_id INTEGER PRIMARY KEY, former_vehicle_id INTEGER NOT NULL
        )""")
        conn.execute("""INSERT OR IGNORE INTO orphaned_fill_up_vehicles
            SELECT id, vehicle_id FROM fill_ups WHERE vehicle_id IS NOT NULL
              AND vehicle_id NOT IN (SELECT id FROM user_vehicles)""")
        conn.execute("""UPDATE fill_ups SET vehicle_id = NULL WHERE vehicle_id IS NOT NULL
              AND vehicle_id NOT IN (SELECT id FROM user_vehicles)""")
        for event, operation in (("insert", "INSERT"), ("update", "UPDATE OF vehicle_id")):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS fill_up_vehicle_{event}
                BEFORE {operation} ON fill_ups
                WHEN NEW.vehicle_id IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM user_vehicles WHERE id = NEW.vehicle_id)
                BEGIN SELECT RAISE(ABORT, 'Unknown fill-up vehicle'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS vehicle_with_fill_ups
            BEFORE DELETE ON user_vehicles
            WHEN EXISTS (SELECT 1 FROM fill_ups WHERE vehicle_id = OLD.id)
            BEGIN SELECT RAISE(ABORT, 'Vehicle has fill-ups'); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS delete_linked_fuel_expense
            AFTER DELETE ON fill_ups BEGIN
                DELETE FROM expenses WHERE source_type = 'fuel_log' AND source_id = OLD.id;
            END""")

        # Sync all existing non-sample fill_ups into unified expenses (single source of truth)
        now = utcnow_iso()
        fuel_rows = conn.execute("SELECT * FROM fill_ups WHERE is_sample = 0").fetchall()
        for f in fuel_rows:
            _upsert_fuel_expense_tx(conn, dict(f), now)


def _fuel_subcategory(fuel_type: str) -> str:
    return {
        "bensin_95": "Petrol 95/98",
        "bensin_98": "Petrol 95/98",
        "diesel": "Diesel",
        "diesel_plus": "Diesel",
        "e85": "E85",
        "hvo100": "HVO100",
        "biogas": "Biogas",
        "adblue": "AdBlue",
    }.get(fuel_type, "Petrol 95/98")


def _upsert_fuel_expense_tx(conn: sqlite3.Connection, f: dict[str, Any], now: str) -> None:
    if f.get("is_sample"):
        conn.execute("DELETE FROM expenses WHERE source_type = 'fuel_log' AND source_id = ?", (f["id"],))
        return
    filled_at = parse_fill_dt(f.get("filled_at"))
    if filled_at is None:
        return
    exp_date = filled_at.astimezone(STOCKHOLM_TZ).date().isoformat()
    amt = round_sek(f.get("total_paid_sek") or 0)
    lit = f.get("litres")
    eff_p = f.get("effective_price_sek")
    desc = f"Refuel {float(lit):.1f} L @ {float(eff_p):.2f} kr/l" if (lit and eff_p) else "Fuel fill-up"
    subcat = _fuel_subcategory(f.get("fuel_type") or "bensin_95")
    merchant = (f.get("station_name") or f.get("brand") or "").strip()[:120]
    conn.execute(
        """
        INSERT INTO expenses (
            vehicle_id, expense_date, amount, currency, amount_sek,
            category, subcategory, merchant, description, notes,
            odometer_km, is_recurring, source_type, source_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, 'SEK', ?, 'fuel_charging', ?, ?, ?, ?, ?, 0, 'fuel_log', ?, ?, ?)
        ON CONFLICT(source_type, source_id) WHERE source_type IS NOT NULL AND source_id IS NOT NULL
        DO UPDATE SET
            vehicle_id = excluded.vehicle_id,
            expense_date = excluded.expense_date,
            amount = excluded.amount,
            amount_sek = excluded.amount_sek,
            subcategory = excluded.subcategory,
            merchant = excluded.merchant,
            description = excluded.description,
            notes = excluded.notes,
            odometer_km = excluded.odometer_km,
            updated_at = excluded.updated_at
        """,
        (
            f.get("vehicle_id"),
            exp_date,
            amt,
            amt,
            subcat,
            merchant,
            desc,
            str(f.get("notes") or "")[:1000],
            f.get("odometer_km"),
            int(f["id"]),
            now,
            now,
        ),
    )


class OwnershipDB:
    """Repository wrapping the existing Database instance (reuses its lock & WAL connection)."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.receipts_dir = Path(db.db_path).parent / "receipts"
        self.receipts_dir.mkdir(parents=True, exist_ok=True)
        init_ownership_schema(db)
        db.sync_fuel_expense = _upsert_fuel_expense_tx

    # ---- Fuel Log <-> Expenses Sync ----
    def delete_fill_up(self, fill_up_id: int) -> bool:
        with self.db._lock:
            with self.db._conn() as conn:
                receipt = conn.execute(
                    "SELECT receipt_path FROM expenses WHERE source_type = 'fuel_log' AND source_id = ?",
                    (fill_up_id,),
                ).fetchone()
            deleted = self.db.delete_fill_up(fill_up_id)
            if deleted and receipt:
                self._safe_delete_receipt_file(receipt["receipt_path"])
            return deleted

    def delete_sample_fuel_expenses(self) -> None:
        with self.db._conn() as conn:
            conn.execute(
                """
                DELETE FROM expenses
                WHERE source_type = 'fuel_log'
                  AND source_id NOT IN (SELECT id FROM fill_ups WHERE is_sample = 0)
                """
            )

    def resync_all_fuel_expenses(self) -> int:
        now = utcnow_iso()
        with self.db._conn() as conn:
            conn.execute(
                """
                DELETE FROM expenses
                WHERE source_type = 'fuel_log'
                  AND source_id NOT IN (SELECT id FROM fill_ups WHERE is_sample = 0)
                """
            )
            rows = conn.execute("SELECT * FROM fill_ups WHERE is_sample = 0").fetchall()
            for r in rows:
                _upsert_fuel_expense_tx(conn, dict(r), now)
            return len(rows)

    # ---- Vehicle Odometer Helper ----
    def get_latest_odometers(self) -> dict[int, float | None]:
        """Return latest known odometer reading per vehicle from vehicles, fill_ups, maintenance & expenses."""
        out: dict[int, float | None] = {}
        with self.db._conn() as conn:
            for r in conn.execute("SELECT id, current_odometer_km FROM user_vehicles").fetchall():
                out[int(r["id"])] = float(r["current_odometer_km"]) if r["current_odometer_km"] is not None else None
            for r in conn.execute(
                "SELECT vehicle_id, MAX(odometer_km) AS mx FROM fill_ups WHERE is_sample = 0 AND vehicle_id IS NOT NULL AND odometer_km IS NOT NULL GROUP BY vehicle_id"
            ).fetchall():
                vid = int(r["vehicle_id"])
                mx = float(r["mx"])
                if out.get(vid) is None or mx > out[vid]:
                    out[vid] = mx
            for r in conn.execute(
                "SELECT vehicle_id, MAX(odometer_km) AS mx FROM maintenance_records WHERE vehicle_id IS NOT NULL AND odometer_km IS NOT NULL GROUP BY vehicle_id"
            ).fetchall():
                vid = int(r["vehicle_id"])
                mx = float(r["mx"])
                if out.get(vid) is None or mx > out[vid]:
                    out[vid] = mx
            for r in conn.execute(
                "SELECT vehicle_id, MAX(odometer_km) AS mx FROM expenses WHERE vehicle_id IS NOT NULL AND odometer_km IS NOT NULL GROUP BY vehicle_id"
            ).fetchall():
                vid = int(r["vehicle_id"])
                mx = float(r["mx"])
                if out.get(vid) is None or mx > out[vid]:
                    out[vid] = mx
        return out

    # ---- Categories ----
    def list_categories(self) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM expense_categories ORDER BY is_custom ASC, sort_order ASC, label ASC"
            ).fetchall()
            return [_row_to_category(r) for r in rows]

    def create_custom_category(self, key: str, label: str, cost_type: str = "variable", color: str = "#64748b", subcategories: list[str] | None = None) -> dict[str, Any]:
        clean_key = key.strip().lower().replace(" ", "_")[:48]
        if cost_type not in ("fixed", "variable", "financing"):
            cost_type = "variable"
        with self.db._conn() as conn:
            conn.execute(
                """
                INSERT INTO expense_categories (key, label, cost_type, icon, color, subcategories_json, is_custom, sort_order)
                VALUES (?, ?, ?, 'tag', ?, ?, 1, 200)
                """,
                (clean_key, label.strip()[:60], cost_type, color[:20], json.dumps(subcategories or [], ensure_ascii=False)),
            )
            row = conn.execute("SELECT * FROM expense_categories WHERE key = ?", (clean_key,)).fetchone()
            return _row_to_category(row)

    def delete_custom_category(self, key: str) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM expense_categories WHERE key = ? AND is_custom = 1", (key,))
            return cur.rowcount > 0

    # ---- Expenses ----
    def list_expenses(
        self,
        *,
        vehicle_id: int | None = None,
        category: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
        sort: str = "date_desc",
        limit: int | None = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if vehicle_id is not None:
            clauses.append("vehicle_id = ?")
            params.append(vehicle_id)
        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)
        if start_date:
            clauses.append("expense_date >= ?")
            params.append(start_date[:10])
        if end_date:
            clauses.append("expense_date <= ?")
            params.append(end_date[:10])
        if search and search.strip():
            like = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(merchant) LIKE ? OR LOWER(description) LIKE ? OR LOWER(notes) LIKE ? OR LOWER(subcategory) LIKE ?)")
            params.extend([like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_map = {
            "date_desc": "expense_date DESC, id DESC",
            "date_asc": "expense_date ASC, id ASC",
            "amount_desc": "amount_sek DESC, expense_date DESC",
            "amount_asc": "amount_sek ASC, expense_date DESC",
            "category": "category ASC, expense_date DESC",
        }
        order_sql = order_map.get(sort, "expense_date DESC, id DESC")
        page = ""
        if limit is not None:
            page = " LIMIT ?"
            params.append(max(1, min(limit, 5000)))
        with self.db._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM expenses {where} ORDER BY {order_sql}{page}",
                params,
            ).fetchall()
            return [_row_to_expense(r) for r in rows]

    def get_expense(self, expense_id: int) -> dict[str, Any] | None:
        with self.db._conn() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
            return _row_to_expense(row) if row else None

    def iter_expenses_for_export(self, vehicle_id: int | None) -> Iterator[dict[str, Any]]:
        # A separate read connection gives the download a consistent SQLite snapshot.
        with closing(self.db._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM expenses WHERE (? IS NULL OR vehicle_id = ?) ORDER BY expense_date DESC, id DESC",
                (vehicle_id, vehicle_id),
            )
            for row in rows:
                yield _row_to_expense(row)

    def find_duplicate_expense(self, expense_date: str, amount_sek: float, category: str, merchant: str, *, vehicle_id: int | None = None) -> bool:
        with self.db._conn() as conn:
            row = conn.execute(
                """
                SELECT id FROM expenses
                WHERE expense_date = ?
                  AND vehicle_id IS ?
                  AND category = ?
                  AND abs(amount_sek - ?) < 0.05
                  AND lower(merchant) = lower(?)
                LIMIT 1
                """,
                (expense_date, vehicle_id, category, amount_sek, merchant),
            ).fetchone()
            return row is not None

    def create_expense(self, data: dict[str, Any], *, source_type: str | None = None, source_id: int | None = None) -> dict[str, Any]:
        now = utcnow_iso()
        with self.db._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO expenses (
                    vehicle_id, expense_date, amount, currency, amount_sek,
                    category, subcategory, merchant, description, notes,
                    odometer_km, is_recurring, recurrence_freq, recurring_rule_id,
                    recurring_period_key, is_loan_principal, source_type, source_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data["expense_date"],
                    round_sek(data["amount"]),
                    data.get("currency", "SEK"),
                    round_sek(data["amount_sek"]),
                    data["category"],
                    data.get("subcategory", ""),
                    data.get("merchant", ""),
                    data.get("description", ""),
                    data.get("notes", ""),
                    data.get("odometer_km"),
                    int(bool(data.get("is_recurring", False))),
                    data.get("recurrence_freq"),
                    data.get("recurring_rule_id"),
                    data.get("recurring_period_key"),
                    int(bool(data.get("is_loan_principal", False))),
                    source_type,
                    source_id,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _row_to_expense(row)

    def update_expense(self, expense_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "vehicle_id", "expense_date", "amount", "currency", "amount_sek",
            "category", "subcategory", "merchant", "description", "notes",
            "odometer_km", "is_recurring", "recurrence_freq", "is_loan_principal",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k in ("is_recurring", "is_loan_principal"):
                v = int(bool(v))
            elif k in ("amount", "amount_sek"):
                v = round_sek(v)
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return self.get_expense(expense_id)
        sets.append("updated_at = ?")
        params.append(utcnow_iso())
        params.append(expense_id)
        with self.db._conn() as conn:
            cur = conn.execute(f"UPDATE expenses SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
            return _row_to_expense(row) if row else None

    def delete_expense(self, expense_id: int) -> dict[str, Any] | None:
        with self.db._conn() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
            if not row:
                return None
            exp = _row_to_expense(row)
            if exp.get("source_type") == "fuel_log":
                raise ValueError("Fuel Log expenses must be deleted from the Fuel Log page to stay in sync.")
            conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
            if exp.get("source_type") == "maintenance" and exp.get("source_id"):
                conn.execute("UPDATE maintenance_records SET expense_id = NULL WHERE id = ?", (exp["source_id"],))
        if exp.get("receipt_path"):
            self._safe_delete_receipt_file(exp["receipt_path"])
        return exp

    # ---- Receipt Storage (safe UUID names + traversal protection) ----
    def _safe_delete_receipt_file(self, rel_name: str | None) -> None:
        if not rel_name:
            return
        try:
            target = (self.receipts_dir / Path(rel_name).name).resolve()
            if target.is_relative_to(self.receipts_dir.resolve()) and target.is_file():
                target.unlink()
        except OSError:
            pass

    def save_receipt(self, expense_id: int, raw: bytes, original_name: str, mime_type: str, ext: str) -> dict[str, Any] | None:
        with self.db._lock:
            existing = self.get_expense(expense_id)
            if not existing:
                return None
            stored_name = f"{uuid.uuid4().hex}{ext}"
            target = (self.receipts_dir / stored_name).resolve()
            if not target.is_relative_to(self.receipts_dir.resolve()):
                raise ValueError("Invalid receipt path.")
            target.write_bytes(raw)
            old_path = existing.get("receipt_path")
            clean_orig = Path(original_name or "receipt").name[:120]
            try:
                with self.db._conn() as conn:
                    conn.execute(
                        "UPDATE expenses SET receipt_path = ?, receipt_name = ?, receipt_mime = ?, updated_at = ? WHERE id = ?",
                        (stored_name, clean_orig, mime_type, utcnow_iso(), expense_id),
                    )
                    row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
            except Exception:
                self._safe_delete_receipt_file(stored_name)
                raise
            if old_path:
                self._safe_delete_receipt_file(old_path)
            return _row_to_expense(row) if row else None

    def get_receipt_file(self, expense_id: int) -> tuple[Path, str, str] | None:
        exp = self.get_expense(expense_id)
        if not exp or not exp.get("receipt_path"):
            return None
        target = (self.receipts_dir / Path(exp["receipt_path"]).name).resolve()
        if not target.is_relative_to(self.receipts_dir.resolve()) or not target.is_file():
            return None
        return target, (exp.get("receipt_mime") or "application/octet-stream"), (exp.get("receipt_name") or target.name)

    def delete_receipt(self, expense_id: int) -> dict[str, Any] | None:
        exp = self.get_expense(expense_id)
        if not exp:
            return None
        old_path = exp.get("receipt_path")
        with self.db._conn() as conn:
            conn.execute(
                "UPDATE expenses SET receipt_path = NULL, receipt_name = NULL, receipt_mime = NULL, updated_at = ? WHERE id = ?",
                (utcnow_iso(), expense_id),
            )
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if old_path:
            self._safe_delete_receipt_file(old_path)
        return _row_to_expense(row) if row else None

    # ---- Recurring Expense Rules ----
    def list_recurring_rules(self) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            rows = conn.execute("SELECT * FROM recurring_expense_rules ORDER BY enabled DESC, next_due_date ASC").fetchall()
            return [_row_to_recurring(r) for r in rows]

    def create_recurring_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        start_d = parse_date_safe(data.get("start_date") or data.get("expense_date")) or stockholm_today()
        with self.db._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO recurring_expense_rules (
                    vehicle_id, category, subcategory, amount, currency, amount_sek,
                    merchant, description, notes, recurrence_freq, start_date, end_date,
                    next_due_date, is_loan_principal, enabled, source_type, source_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data["category"],
                    data.get("subcategory", ""),
                    round_sek(data["amount"]),
                    data.get("currency", "SEK"),
                    round_sek(data["amount_sek"]),
                    data.get("merchant", ""),
                    data.get("description", ""),
                    data.get("notes", ""),
                    data.get("recurrence_freq", "monthly"),
                    start_d.isoformat(),
                    data.get("end_date"),
                    data.get("next_due_date") or start_d.isoformat(),
                    int(bool(data.get("is_loan_principal", False))),
                    int(bool(data.get("enabled", True))),
                    data.get("source_type"),
                    data.get("source_id"),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM recurring_expense_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _row_to_recurring(row)

    def update_recurring_rule(self, rule_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "vehicle_id", "category", "subcategory", "amount", "currency", "amount_sek",
            "merchant", "description", "notes", "recurrence_freq", "start_date", "end_date",
            "next_due_date", "is_loan_principal", "enabled",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k in ("is_loan_principal", "enabled"):
                v = int(bool(v))
            elif k in ("amount", "amount_sek"):
                v = round_sek(v)
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return None
        sets.append("updated_at = ?")
        params.append(utcnow_iso())
        params.append(rule_id)
        with self.db._conn() as conn:
            cur = conn.execute(f"UPDATE recurring_expense_rules SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM recurring_expense_rules WHERE id = ?", (rule_id,)).fetchone()
            return _row_to_recurring(row) if row else None

    def delete_recurring_rule(self, rule_id: int) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM recurring_expense_rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def generate_due_recurring_expenses(self, today: date | None = None) -> int:
        """Idempotently generate due expenses for enabled recurring rules with duplicate protection."""
        t = today or stockholm_today()
        generated = 0
        now = utcnow_iso()
        with self.db._conn() as conn:
            rules = conn.execute("SELECT * FROM recurring_expense_rules WHERE enabled = 1").fetchall()
            for r_row in rules:
                r = dict(r_row)
                freq = r.get("recurrence_freq") or "monthly"
                due = parse_date_safe(r.get("next_due_date")) or parse_date_safe(r.get("start_date"))
                end_d = parse_date_safe(r.get("end_date"))
                if not due:
                    continue
                guard = 0
                while due <= t and guard < 60:
                    if end_d and due > end_d:
                        break
                    pkey = period_key_for_date(due, freq)
                    exists = conn.execute(
                        "SELECT id FROM expenses WHERE recurring_rule_id = ? AND recurring_period_key = ?",
                        (r["id"], pkey),
                    ).fetchone()
                    if not exists:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO expenses (
                                vehicle_id, expense_date, amount, currency, amount_sek,
                                category, subcategory, merchant, description, notes,
                                is_recurring, recurrence_freq, recurring_rule_id, recurring_period_key,
                                is_loan_principal, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                r.get("vehicle_id"),
                                due.isoformat(),
                                round_sek(r["amount"]),
                                r.get("currency", "SEK"),
                                round_sek(r["amount_sek"]),
                                r["category"],
                                r.get("subcategory", ""),
                                r.get("merchant", ""),
                                r.get("description") or f"Recurring ({freq})",
                                r.get("notes", ""),
                                freq,
                                r["id"],
                                pkey,
                                int(bool(r.get("is_loan_principal"))),
                                now,
                                now,
                            ),
                        )
                        generated += 1
                    following = next_occurrence(due, freq)
                    anchor = parse_date_safe(r.get("start_date"))
                    if anchor and freq != "weekly":
                        first_of_month = following.replace(day=1)
                        following = add_months(anchor, (first_of_month.year - anchor.year) * 12 + first_of_month.month - anchor.month)
                    due = following
                    guard += 1
                conn.execute(
                    "UPDATE recurring_expense_rules SET next_due_date = ?, updated_at = ? WHERE id = ?",
                    (due.isoformat(), now, r["id"]),
                )
        return generated

    # ---- Budgets ----
    def list_budgets(self) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            rows = conn.execute("SELECT * FROM expense_budgets ORDER BY period ASC, category ASC").fetchall()
            return [dict(r) for r in rows]

    def upsert_budget(self, vehicle_id: int | None, category: str, period: str, amount_sek: float, alert_threshold_pct: float = 80.0) -> dict[str, Any]:
        now = utcnow_iso()
        cat = (category or "all").strip().lower()
        per = "annual" if period == "annual" else "monthly"
        with self.db._conn() as conn:
            existing = conn.execute(
                "SELECT id FROM expense_budgets WHERE COALESCE(vehicle_id, -1) = COALESCE(?, -1) AND category = ? AND period = ?",
                (vehicle_id, cat, per),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE expense_budgets SET amount_sek = ?, alert_threshold_pct = ?, updated_at = ? WHERE id = ?",
                    (round_sek(amount_sek), float(alert_threshold_pct), now, existing["id"]),
                )
                row = conn.execute("SELECT * FROM expense_budgets WHERE id = ?", (existing["id"],)).fetchone()
            else:
                cur = conn.execute(
                    "INSERT INTO expense_budgets (vehicle_id, category, period, amount_sek, alert_threshold_pct, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (vehicle_id, cat, per, round_sek(amount_sek), float(alert_threshold_pct), now, now),
                )
                row = conn.execute("SELECT * FROM expense_budgets WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def delete_budget(self, budget_id: int) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM expense_budgets WHERE id = ?", (budget_id,))
            return cur.rowcount > 0

    # ---- Maintenance Records & Tasks ----
    def list_maintenance_records(self, vehicle_id: int | None = None) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            if vehicle_id is not None:
                rows = conn.execute(
                    "SELECT * FROM maintenance_records WHERE vehicle_id = ? ORDER BY service_date DESC, id DESC",
                    (vehicle_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM maintenance_records ORDER BY service_date DESC, id DESC").fetchall()
            return [dict(r) for r in rows]

    def _expense_category_for_maintenance(self, record_type: str) -> str:
        return {
            "scheduled_service": "scheduled_maintenance",
            "oil_filter": "scheduled_maintenance",
            "workshop": "workshop_repairs",
            "diy": "spare_parts_diy",
            "parts": "spare_parts_diy",
            "tyres": "tyres",
            "tyre_swap": "tyres",
            "inspection": "inspection",
        }.get(record_type, "scheduled_maintenance")

    def create_maintenance_record(self, data: dict[str, Any], *, sync_expense: bool = True) -> dict[str, Any]:
        now = utcnow_iso()
        cost = round_sek(data["cost_sek"]) if data.get("cost_sek") not in (None, "") else None
        with self.db._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO maintenance_records (
                    vehicle_id, service_date, record_type, title, provider,
                    odometer_km, cost_sek, parts_cost_sek, labour_cost_sek,
                    status, next_service_date, next_service_odometer_km,
                    notes, task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data["service_date"],
                    data.get("record_type", "workshop"),
                    data["title"].strip()[:160],
                    str(data.get("provider") or "")[:120],
                    data.get("odometer_km"),
                    cost,
                    round_sek(data["parts_cost_sek"]) if data.get("parts_cost_sek") not in (None, "") else None,
                    round_sek(data["labour_cost_sek"]) if data.get("labour_cost_sek") not in (None, "") else None,
                    data.get("status", "completed"),
                    data.get("next_service_date"),
                    data.get("next_service_odometer_km"),
                    str(data.get("notes") or "")[:1000],
                    data.get("task_id"),
                    now,
                    now,
                ),
            )
            rec_id = int(cur.lastrowid)
            expense_id = None
            if sync_expense and cost is not None and cost > 0 and data.get("status", "completed") == "completed":
                cat = self._expense_category_for_maintenance(data.get("record_type", "workshop"))
                ecur = conn.execute(
                    """
                    INSERT INTO expenses (
                        vehicle_id, expense_date, amount, currency, amount_sek,
                        category, subcategory, merchant, description, notes,
                        odometer_km, is_recurring, source_type, source_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'SEK', ?, ?, ?, ?, ?, ?, ?, 0, 'maintenance', ?, ?, ?)
                    """,
                    (
                        data.get("vehicle_id"),
                        data["service_date"],
                        cost,
                        cost,
                        cat,
                        data.get("record_type", "workshop").replace("_", " ").title(),
                        str(data.get("provider") or "")[:120],
                        data["title"].strip()[:240],
                        str(data.get("notes") or "")[:1000],
                        data.get("odometer_km"),
                        rec_id,
                        now,
                        now,
                    ),
                )
                expense_id = int(ecur.lastrowid)
                conn.execute("UPDATE maintenance_records SET expense_id = ? WHERE id = ?", (expense_id, rec_id))

            # If linked to a maintenance task and completed, advance task baseline
            if data.get("task_id") and data.get("status", "completed") == "completed":
                trow = conn.execute("SELECT * FROM maintenance_tasks WHERE id = ?", (data["task_id"],)).fetchone()
                if trow:
                    t = dict(trow)
                    svc_d = parse_date_safe(data["service_date"])
                    nxt_d = add_months(svc_d, int(t["interval_months"])).isoformat() if (svc_d and t.get("interval_months")) else data.get("next_service_date")
                    nxt_o = (float(data["odometer_km"]) + float(t["interval_km"])) if (data.get("odometer_km") is not None and t.get("interval_km")) else data.get("next_service_odometer_km")
                    conn.execute(
                        """
                        UPDATE maintenance_tasks
                        SET last_completed_date = ?, last_completed_odometer_km = ?,
                            next_due_date = ?, next_due_odometer_km = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (data["service_date"], data.get("odometer_km"), nxt_d, nxt_o, now, t["id"]),
                    )

            row = conn.execute("SELECT * FROM maintenance_records WHERE id = ?", (rec_id,)).fetchone()
            return dict(row)

    def update_maintenance_record(self, rec_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        now = utcnow_iso()
        allowed = {
            "vehicle_id", "service_date", "record_type", "title", "provider",
            "odometer_km", "cost_sek", "parts_cost_sek", "labour_cost_sek",
            "status", "next_service_date", "next_service_odometer_km", "notes",
        }
        receipt = None
        with self.db._conn() as conn:
            cur_row = conn.execute("SELECT * FROM maintenance_records WHERE id = ?", (rec_id,)).fetchone()
            if not cur_row:
                return None
            sets: list[str] = []
            params: list[Any] = []
            for k, v in updates.items():
                if k not in allowed:
                    continue
                if k in ("cost_sek", "parts_cost_sek", "labour_cost_sek") and v is not None:
                    v = round_sek(v)
                sets.append(f"{k} = ?")
                params.append(v)
            if sets:
                sets.append("updated_at = ?")
                params.append(now)
                params.append(rec_id)
                conn.execute(f"UPDATE maintenance_records SET {', '.join(sets)} WHERE id = ?", params)
            updated = dict(conn.execute("SELECT * FROM maintenance_records WHERE id = ?", (rec_id,)).fetchone())
            # Keep linked expense strictly synchronized (zero duplicates)
            cost = updated.get("cost_sek")
            if cost is not None and float(cost) > 0 and updated.get("status") == "completed":
                cat = self._expense_category_for_maintenance(updated.get("record_type", "workshop"))
                conn.execute(
                    """
                    INSERT INTO expenses (
                        vehicle_id, expense_date, amount, currency, amount_sek,
                        category, subcategory, merchant, description, notes,
                        odometer_km, is_recurring, source_type, source_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'SEK', ?, ?, ?, ?, ?, ?, ?, 0, 'maintenance', ?, ?, ?)
                    ON CONFLICT(source_type, source_id) WHERE source_type IS NOT NULL AND source_id IS NOT NULL
                    DO UPDATE SET
                        vehicle_id = excluded.vehicle_id,
                        expense_date = excluded.expense_date,
                        amount = excluded.amount,
                        amount_sek = excluded.amount_sek,
                        category = excluded.category,
                        subcategory = excluded.subcategory,
                        merchant = excluded.merchant,
                        description = excluded.description,
                        notes = excluded.notes,
                        odometer_km = excluded.odometer_km,
                        updated_at = excluded.updated_at
                    """,
                    (
                        updated.get("vehicle_id"), updated["service_date"], round_sek(cost), round_sek(cost),
                        cat, updated.get("record_type", "workshop").replace("_", " ").title(),
                        updated.get("provider", ""), updated["title"][:240], updated.get("notes", ""),
                        updated.get("odometer_km"), rec_id, now, now,
                    ),
                )
                erow = conn.execute("SELECT id FROM expenses WHERE source_type = 'maintenance' AND source_id = ?", (rec_id,)).fetchone()
                if erow:
                    conn.execute("UPDATE maintenance_records SET expense_id = ? WHERE id = ?", (erow["id"], rec_id))
                    updated["expense_id"] = int(erow["id"])
            else:
                receipt = conn.execute(
                    "DELETE FROM expenses WHERE source_type = 'maintenance' AND source_id = ? RETURNING receipt_path", (rec_id,)
                ).fetchone()
                conn.execute("UPDATE maintenance_records SET expense_id = NULL WHERE id = ?", (rec_id,))
                updated["expense_id"] = None
        if receipt:
            self._safe_delete_receipt_file(receipt["receipt_path"])
        return updated

    def delete_maintenance_record(self, rec_id: int) -> bool:
        with self.db._lock:
            with self.db._conn() as conn:
                cur = conn.execute("DELETE FROM maintenance_records WHERE id = ?", (rec_id,))
                if cur.rowcount == 0:
                    return False
                receipt = conn.execute(
                    "DELETE FROM expenses WHERE source_type = 'maintenance' AND source_id = ? RETURNING receipt_path",
                    (rec_id,),
                ).fetchone()
            if receipt:
                self._safe_delete_receipt_file(receipt["receipt_path"])
            return True

    def list_maintenance_tasks(self, vehicle_id: int | None = None) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            if vehicle_id is not None:
                rows = conn.execute("SELECT * FROM maintenance_tasks WHERE vehicle_id = ? ORDER BY id ASC", (vehicle_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM maintenance_tasks ORDER BY id ASC").fetchall()
            return [_row_to_task(r) for r in rows]

    def create_maintenance_task(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        last_d = parse_date_safe(data.get("last_completed_date"))
        next_d = data.get("next_due_date")
        if not next_d and last_d and data.get("interval_months"):
            next_d = add_months(last_d, int(data["interval_months"])).isoformat()
        last_o = data.get("last_completed_odometer_km")
        next_o = data.get("next_due_odometer_km")
        if next_o is None and last_o is not None and data.get("interval_km"):
            next_o = float(last_o) + float(data["interval_km"])
        with self.db._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO maintenance_tasks (
                    vehicle_id, title, task_type, interval_months, interval_km,
                    last_completed_date, last_completed_odometer_km, next_due_date,
                    next_due_odometer_km, estimated_cost_sek, notes, enabled,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data["title"].strip()[:160],
                    data.get("task_type", "scheduled_maintenance"),
                    data.get("interval_months"),
                    data.get("interval_km"),
                    data.get("last_completed_date"),
                    last_o,
                    next_d,
                    next_o,
                    round_sek(data["estimated_cost_sek"]) if data.get("estimated_cost_sek") not in (None, "") else None,
                    str(data.get("notes") or "")[:500],
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM maintenance_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _row_to_task(row)

    def update_maintenance_task(self, task_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "vehicle_id", "title", "task_type", "interval_months", "interval_km",
            "last_completed_date", "last_completed_odometer_km", "next_due_date",
            "next_due_odometer_km", "estimated_cost_sek", "notes", "enabled",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "enabled":
                v = int(bool(v))
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return None
        sets.append("updated_at = ?")
        params.append(utcnow_iso())
        params.append(task_id)
        with self.db._conn() as conn:
            cur = conn.execute(f"UPDATE maintenance_tasks SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM maintenance_tasks WHERE id = ?", (task_id,)).fetchone()
            return _row_to_task(row) if row else None

    def delete_maintenance_task(self, task_id: int) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM maintenance_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    # ---- Insurance Policies ----
    def list_insurance_policies(self, vehicle_id: int | None = None) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            if vehicle_id is not None:
                rows = conn.execute(
                    "SELECT * FROM insurance_policies WHERE vehicle_id = ? ORDER BY is_active DESC, start_date DESC",
                    (vehicle_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM insurance_policies ORDER BY is_active DESC, start_date DESC").fetchall()
            return [_row_to_policy(r) for r in rows]

    def get_insurance_policy(self, policy_id: int) -> dict[str, Any] | None:
        with self.db._conn() as conn:
            row = conn.execute("SELECT * FROM insurance_policies WHERE id = ?", (policy_id,)).fetchone()
            return _row_to_policy(row) if row else None

    def create_insurance_policy(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        monthly = data.get("monthly_premium_sek")
        annual = data.get("annual_premium_sek")
        if monthly is not None and annual is None:
            annual = round_sek(float(monthly) * 12.0)
        elif annual is not None and monthly is None:
            monthly = round_sek(float(annual) / 12.0)
        is_active = bool(data.get("is_active", True))
        with self.db._conn() as conn:
            if is_active and data.get("vehicle_id") is not None:
                conn.execute("UPDATE insurance_policies SET is_active = 0 WHERE vehicle_id = ?", (data["vehicle_id"],))
            cur = conn.execute(
                """
                INSERT INTO insurance_policies (
                    vehicle_id, provider, policy_number, coverage_type,
                    monthly_premium_sek, annual_premium_sek, annual_insured_km,
                    deductible_sek, start_date, renewal_date, end_date,
                    is_active, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data["provider"].strip()[:100],
                    str(data.get("policy_number") or "")[:60],
                    data.get("coverage_type", "comprehensive"),
                    round_sek(monthly) if monthly is not None else None,
                    round_sek(annual) if annual is not None else None,
                    data.get("annual_insured_km"),
                    round_sek(data["deductible_sek"]) if data.get("deductible_sek") is not None else None,
                    data["start_date"],
                    data.get("renewal_date"),
                    data.get("end_date"),
                    int(is_active),
                    str(data.get("notes") or "")[:800],
                    now,
                    now,
                ),
            )
            pid = int(cur.lastrowid)
            # Automatically maintain an insurance renewal reminder when renewal_date exists
            if is_active and data.get("renewal_date"):
                conn.execute(
                    """
                    INSERT INTO reminders (
                        vehicle_id, reminder_type, title, description, due_date,
                        lead_days, recurrence_freq, status, source_type, source_id,
                        created_at, updated_at
                    ) VALUES (?, 'insurance_renewal', ?, ?, ?, 30, 'annual', 'active', 'insurance', ?, ?, ?)
                    ON CONFLICT(source_type, source_id, reminder_type) WHERE source_type IS NOT NULL AND source_id IS NOT NULL
                    DO UPDATE SET due_date = excluded.due_date, title = excluded.title, status = 'active', updated_at = excluded.updated_at
                    """,
                    (
                        data.get("vehicle_id"),
                        f"Insurance renewal — {data['provider'].strip()}",
                        f"{data.get('coverage_type', 'comprehensive').title()} policy renewal check & compare.",
                        data["renewal_date"],
                        pid,
                        now,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM insurance_policies WHERE id = ?", (pid,)).fetchone()
            return _row_to_policy(row)

    def update_insurance_policy(self, policy_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        now = utcnow_iso()
        allowed = {
            "vehicle_id", "provider", "policy_number", "coverage_type",
            "monthly_premium_sek", "annual_premium_sek", "annual_insured_km",
            "deductible_sek", "start_date", "renewal_date", "end_date", "is_active", "notes",
        }
        with self.db._conn() as conn:
            existing = conn.execute("SELECT * FROM insurance_policies WHERE id = ?", (policy_id,)).fetchone()
            if not existing:
                return None
            ex = dict(existing)
            if "monthly_premium_sek" in updates and "annual_premium_sek" not in updates and updates["monthly_premium_sek"] is not None:
                updates["annual_premium_sek"] = round_sek(float(updates["monthly_premium_sek"]) * 12.0)
            elif "annual_premium_sek" in updates and "monthly_premium_sek" not in updates and updates["annual_premium_sek"] is not None:
                updates["monthly_premium_sek"] = round_sek(float(updates["annual_premium_sek"]) / 12.0)
            if updates.get("is_active") and (updates.get("vehicle_id") or ex.get("vehicle_id")) is not None:
                conn.execute("UPDATE insurance_policies SET is_active = 0 WHERE vehicle_id = ? AND id != ?", (updates.get("vehicle_id") or ex.get("vehicle_id"), policy_id))
            sets: list[str] = []
            params: list[Any] = []
            for k, v in updates.items():
                if k not in allowed:
                    continue
                if k == "is_active":
                    v = int(bool(v))
                elif k in ("monthly_premium_sek", "annual_premium_sek", "deductible_sek") and v is not None:
                    v = round_sek(v)
                sets.append(f"{k} = ?")
                params.append(v)
            if sets:
                sets.append("updated_at = ?")
                params.append(now)
                params.append(policy_id)
                conn.execute(f"UPDATE insurance_policies SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM insurance_policies WHERE id = ?", (policy_id,)).fetchone()
            pol = _row_to_policy(row)
            if pol.get("is_active") and pol.get("renewal_date"):
                conn.execute(
                    """
                    INSERT INTO reminders (
                        vehicle_id, reminder_type, title, description, due_date,
                        lead_days, recurrence_freq, status, source_type, source_id,
                        created_at, updated_at
                    ) VALUES (?, 'insurance_renewal', ?, ?, ?, 30, 'annual', 'active', 'insurance', ?, ?, ?)
                    ON CONFLICT(source_type, source_id, reminder_type) WHERE source_type IS NOT NULL AND source_id IS NOT NULL
                    DO UPDATE SET due_date = excluded.due_date, title = excluded.title, status = 'active', updated_at = excluded.updated_at
                    """,
                    (
                        pol.get("vehicle_id"),
                        f"Insurance renewal — {pol['provider']}",
                        f"{pol.get('coverage_type', 'comprehensive').title()} policy renewal check & compare.",
                        pol["renewal_date"],
                        policy_id,
                        now,
                        now,
                    ),
                )
            return pol

    def delete_insurance_policy(self, policy_id: int) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM insurance_policies WHERE id = ?", (policy_id,))
            conn.execute("DELETE FROM reminders WHERE source_type = 'insurance' AND source_id = ?", (policy_id,))
            return cur.rowcount > 0

    # ---- Reminders ----
    def list_reminders(self, vehicle_id: int | None = None) -> list[dict[str, Any]]:
        with self.db._conn() as conn:
            if vehicle_id is not None:
                rows = conn.execute("SELECT * FROM reminders WHERE vehicle_id = ? OR vehicle_id IS NULL ORDER BY due_date ASC, id DESC", (vehicle_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM reminders ORDER BY due_date ASC, id DESC").fetchall()
            return [dict(r) for r in rows]

    def create_reminder(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utcnow_iso()
        with self.db._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (
                    vehicle_id, reminder_type, title, description, due_date,
                    due_odometer_km, lead_days, recurrence_freq, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    data.get("vehicle_id"),
                    data.get("reminder_type", "custom"),
                    data["title"].strip()[:160],
                    str(data.get("description") or "")[:600],
                    data.get("due_date"),
                    data.get("due_odometer_km"),
                    int(data.get("lead_days") or 14),
                    data.get("recurrence_freq"),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_reminder(self, rem_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "vehicle_id", "reminder_type", "title", "description", "due_date",
            "due_odometer_km", "lead_days", "recurrence_freq", "status", "completed_at", "last_notified_at",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ?")
            params.append(v)
        if not sets:
            return None
        sets.append("updated_at = ?")
        params.append(utcnow_iso())
        params.append(rem_id)
        with self.db._conn() as conn:
            cur = conn.execute(f"UPDATE reminders SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rem_id,)).fetchone()
            return dict(row) if row else None

    def complete_reminder(self, rem_id: int) -> dict[str, Any] | None:
        now = utcnow_iso()
        with self.db._conn() as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rem_id,)).fetchone()
            if not row:
                return None
            r = dict(row)
            freq = r.get("recurrence_freq")
            due = parse_date_safe(r.get("due_date"))
            if freq and due:
                next_due = next_occurrence(due, freq)
                conn.execute(
                    "UPDATE reminders SET due_date = ?, status = 'active', completed_at = ?, last_notified_at = NULL, updated_at = ? WHERE id = ?",
                    (next_due.isoformat(), now, now, rem_id),
                )
            else:
                conn.execute(
                    "UPDATE reminders SET status = 'completed', completed_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, rem_id),
                )
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (rem_id,)).fetchone()
            return dict(updated)

    def delete_reminder(self, rem_id: int) -> bool:
        with self.db._conn() as conn:
            cur = conn.execute("DELETE FROM reminders WHERE id = ?", (rem_id,))
            return cur.rowcount > 0
