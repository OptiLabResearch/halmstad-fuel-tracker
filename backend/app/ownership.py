"""Unified vehicle ownership domain logic: categories, expenses, recurrence, TCO math,
maintenance intervals, reminders, and Swedish receipt parsing.

All monetary aggregations use Decimal rounding to avoid floating-point drift.
No fabricated pricing coefficients or duplicated expense counting.
"""
from __future__ import annotations

import calendar
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")
BENCHMARKS_PATH = Path(__file__).resolve().parent.parent / "data" / "insurance_benchmarks.json"

# Default currency conversion table (only used when user explicitly selects a non-SEK currency;
# keeps offline zero-dependency predictability — user can also enter SEK directly).
APPROX_FX_TO_SEK: dict[str, float] = {
    "SEK": 1.0,
    "EUR": 11.4,
    "USD": 10.6,
    "NOK": 0.98,
    "DKK": 1.53,
    "GBP": 13.4,
}

# Canonical built-in categories and subcategories
# cost_type: "fixed" | "variable" | "financing"
DEFAULT_CATEGORIES: list[dict[str, Any]] = [
    {
        "key": "fuel_charging",
        "label": "Fuel & Charging",
        "cost_type": "variable",
        "icon": "fuel",
        "color": "#059669",
        "subcategories": ["Petrol 95/98", "Diesel", "E85", "HVO100", "Biogas", "EV Public Charging", "EV Home Charging", "AdBlue"],
    },
    {
        "key": "insurance",
        "label": "Insurance",
        "cost_type": "fixed",
        "icon": "shield",
        "color": "#2563eb",
        "subcategories": ["Comprehensive (Helförsäkring)", "Partial (Halvförsäkring)", "Traffic (Trafikförsäkring)", "Deductible (Självrisk)", "Extra / Roadside Cover"],
    },
    {
        "key": "vehicle_tax",
        "label": "Vehicle Tax",
        "cost_type": "fixed",
        "icon": "landmark",
        "color": "#0891b2",
        "subcategories": ["Fordonsskatt (Annual/Term)", "Malus / CO₂ Supplement", "Road Registry Fee"],
    },
    {
        "key": "tolls_congestion",
        "label": "Congestion Tax & Tolls",
        "cost_type": "variable",
        "icon": "route",
        "color": "#0e7490",
        "subcategories": ["Trängselskatt (Stockholm/Göteborg)", "Bridge Toll (Öresund/Motala/Sundsvall)", "Ferry", "Foreign Vignette / Toll"],
    },
    {
        "key": "scheduled_maintenance",
        "label": "Scheduled Maintenance",
        "cost_type": "variable",
        "icon": "wrench",
        "color": "#7c3aed",
        "subcategories": ["Annual / 15k–30k Service", "Oil & Filter Change", "Brake Fluid / Coolant", "Timing Belt / Chain", "Spark Plugs", "AC Service", "Cabin / Air Filter"],
    },
    {
        "key": "workshop_repairs",
        "label": "Workshop Repairs",
        "cost_type": "variable",
        "icon": "hammer",
        "color": "#9333ea",
        "subcategories": ["Engine / Drivetrain", "Brakes", "Suspension / Steering", "Electrical / Sensors", "Exhaust / Emissions", "Windshield / Glass", "Bodywork / Paint", "Diagnostics"],
    },
    {
        "key": "spare_parts_diy",
        "label": "Spare Parts & DIY",
        "cost_type": "variable",
        "icon": "package",
        "color": "#6d28d9",
        "subcategories": ["Filters & Oil", "Brake Pads & Discs", "Bulbs & Wipers", "Battery", "Fluids (Coolant/Washer)", "Body / Trim Parts", "Shop Supplies"],
    },
    {
        "key": "tyres",
        "label": "Tyres & Storage",
        "cost_type": "variable",
        "icon": "circle",
        "color": "#4f46e5",
        "subcategories": ["Summer Tyres", "Winter Tyres", "All-Season Tyres", "Seasonal Changeover", "Wheel Balancing / Alignment", "Tyre Hotel (Däckhotell)", "Puncture Repair", "Rims"],
    },
    {
        "key": "wash_detailing",
        "label": "Wash & Detailing",
        "cost_type": "variable",
        "icon": "sparkles",
        "color": "#0284c7",
        "subcategories": ["Car Wash / Self-Wash", "Interior Cleaning", "Wax / Ceramic Coating", "Cleaning Products", "Rust Protection"],
    },
    {
        "key": "parking_garage",
        "label": "Parking & Garage",
        "cost_type": "fixed",
        "icon": "parking",
        "color": "#475569",
        "subcategories": ["Monthly Garage / Permit", "Street / Metered Parking", "Airport / Long-term Parking", "Resident Permit"],
    },
    {
        "key": "fines",
        "label": "Fines & Penalties",
        "cost_type": "variable",
        "icon": "alert",
        "color": "#e11d48",
        "subcategories": ["Parking Fine (P-bot)", "Speeding Fine", "Late Tax / Admin Fee", "Other Traffic Fine"],
    },
    {
        "key": "inspection",
        "label": "Vehicle Inspection",
        "cost_type": "fixed",
        "icon": "clipboard",
        "color": "#0f766e",
        "subcategories": ["Besiktning (Mandatory)", "Re-inspection (Efterkontroll)", "Pre-purchase Inspection"],
    },
    {
        "key": "accessories_electronics",
        "label": "Accessories & Tools",
        "cost_type": "variable",
        "icon": "plug",
        "color": "#d97706",
        "subcategories": ["Dashcam / Phone Mount", "OBD2 / Diagnostic Tool", "Roof Box / Rack", "Floor Mats / Covers", "Safety Kit / Extinguisher", "EV Cable / Wallbox"],
    },
    {
        "key": "financing_leasing",
        "label": "Financing & Leasing",
        "cost_type": "financing",
        "icon": "percent",
        "color": "#b45309",
        "subcategories": ["Loan Interest (excl. principal)", "Leasing Monthly Fee", "Origination / Admin Fee", "Extended Warranty"],
    },
    {
        "key": "other",
        "label": "Other Expenses",
        "cost_type": "variable",
        "icon": "dots",
        "color": "#64748b",
        "subcategories": ["Roadside Assistance / Towing", "Rental Replacement Car", "Documentation / Registration", "Misc"],
    },
]

CATEGORY_BY_KEY: dict[str, dict[str, Any]] = {c["key"]: c for c in DEFAULT_CATEGORIES}

ALLOWED_FREQUENCIES = frozenset({"weekly", "monthly", "quarterly", "semi_annual", "annual"})
ALLOWED_RECEIPT_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
MAX_RECEIPT_BYTES = 8 * 1024 * 1024  # 8 MiB


def to_dec(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal("0")
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def round_sek(val: Any) -> float:
    return float(to_dec(val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def stockholm_today(now: datetime | None = None) -> date:
    if now is None:
        return datetime.now(STOCKHOLM_TZ).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=STOCKHOLM_TZ).date()
    return now.astimezone(STOCKHOLM_TZ).date()


def parse_date_safe(val: str | None) -> date | None:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def add_months(d: date, months: int) -> date:
    total = (d.month - 1) + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def next_occurrence(d: date, freq: str) -> date:
    if freq == "weekly":
        return d + timedelta(days=7)
    if freq == "monthly":
        return add_months(d, 1)
    if freq == "quarterly":
        return add_months(d, 3)
    if freq == "semi_annual":
        return add_months(d, 6)
    if freq == "annual":
        return add_months(d, 12)
    return add_months(d, 1)


def period_key_for_date(d: date, freq: str) -> str:
    if freq == "weekly":
        iso = d.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    if freq == "monthly":
        return f"{d.year}-{d.month:02d}"
    if freq == "quarterly":
        q = (d.month - 1) // 3 + 1
        return f"{d.year}-Q{q}"
    if freq == "semi_annual":
        h = 1 if d.month <= 6 else 2
        return f"{d.year}-H{h}"
    if freq == "annual":
        return f"{d.year}"
    return d.isoformat()


def annual_multiplier(freq: str) -> float:
    return {
        "weekly": 52.0,
        "monthly": 12.0,
        "quarterly": 4.0,
        "semi_annual": 2.0,
        "annual": 1.0,
    }.get(freq, 12.0)


def resolve_date_range(
    range_key: str,
    start_date: str | None = None,
    end_date: str | None = None,
    today: date | None = None,
) -> tuple[date | None, date | None, str]:
    """Resolve named range presets using Europe/Stockholm calendar dates."""
    t = today or stockholm_today()
    rk = (range_key or "rolling_12m").strip().lower()
    if rk == "current_month":
        return t.replace(day=1), t, "Current month"
    if rk == "current_year":
        return t.replace(month=1, day=1), t, f"Current year ({t.year})"
    if rk == "previous_year":
        y = t.year - 1
        return date(y, 1, 1), date(y, 12, 31), f"Previous year ({y})"
    if rk == "rolling_12m":
        start = add_months(t, -12) + timedelta(days=1)
        return start, t, "Rolling 12 months"
    if rk == "all_time":
        return None, t, "All time"
    if rk == "custom":
        lo = parse_date_safe(start_date)
        hi = parse_date_safe(end_date) or t
        if lo and hi and lo > hi:
            raise ValueError("start_date must be on or before end_date.")
        label = f"{lo.isoformat() if lo else 'Start'} → {hi.isoformat()}"
        return lo, hi, label
    raise ValueError(f"Unknown date range preset: {range_key}")


def normalize_expense(data: dict[str, Any], valid_categories: set[str] | None = None) -> dict[str, Any]:
    """Validate and normalize an expense payload using Decimal precision."""
    d_obj = parse_date_safe(data.get("expense_date") or data.get("date"))
    if d_obj is None:
        raise ValueError("Valid expense_date (YYYY-MM-DD) is required.")

    raw_amt = data.get("amount")
    if raw_amt is None or raw_amt == "":
        raise ValueError("Amount is required.")
    try:
        dec_amt = Decimal(str(raw_amt).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Amount must be a valid number.") from exc
    if not dec_amt.is_finite() or dec_amt < 0:
        raise ValueError("Amount must be zero or positive.")
    if dec_amt > Decimal("5000000"):
        raise ValueError("Amount exceeds reasonable limit (5,000,000).")

    currency = str(data.get("currency") or "SEK").strip().upper()[:6]
    if currency not in APPROX_FX_TO_SEK:
        raise ValueError(f"Unsupported currency '{currency}'. Use one of: {', '.join(sorted(APPROX_FX_TO_SEK))}.")
    amount = float(dec_amt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    fx_val = data.get("fx_rate_to_sek")
    fx = float(fx_val) if fx_val else APPROX_FX_TO_SEK[currency]
    settled = data.get("amount_sek")
    if settled in (None, ""):
        sek = dec_amt * to_dec(fx)
    else:
        try:
            sek = Decimal(str(settled).replace(",", "."))
        except InvalidOperation as exc:
            raise ValueError("Settled SEK amount must be a number.") from exc
    if not sek.is_finite() or not 0 <= sek <= 500_000_000:
        raise ValueError("Settled SEK amount must be between 0 and 500,000,000.")
    amount_sek = float(sek.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    category = str(data.get("category") or "other").strip().lower()[:60]
    if valid_categories is not None and category not in valid_categories:
        raise ValueError(f"Unknown expense category: {category}")

    subcategory = str(data.get("subcategory") or "").strip()[:80]
    merchant = str(data.get("merchant") or "").strip()[:120]
    description = str(data.get("description") or "").strip()[:240]
    notes = str(data.get("notes") or "").strip()[:1000]

    odo_raw = data.get("odometer_km")
    odo = None
    if odo_raw is not None and str(odo_raw).strip() != "":
        try:
            odo_f = float(str(odo_raw).replace(" ", "").replace(",", "."))
            if odo_f < 0 or odo_f > 2_000_000:
                raise ValueError("Odometer reading must be between 0 and 2,000,000 km.")
            odo = round(odo_f, 1)
        except ValueError as exc:
            raise ValueError("Invalid odometer_km.") from exc

    is_recurring = bool(data.get("is_recurring", False))
    recurrence_freq = str(data.get("recurrence_freq") or "").strip().lower() or None
    if is_recurring:
        if recurrence_freq not in ALLOWED_FREQUENCIES:
            raise ValueError("Recurring expenses require recurrence_freq: weekly, monthly, quarterly, semi_annual, or annual.")
    else:
        recurrence_freq = None

    vid = data.get("vehicle_id")
    vehicle_id = int(vid) if vid not in (None, "") else None

    return {
        "vehicle_id": vehicle_id,
        "expense_date": d_obj.isoformat(),
        "amount": amount,
        "currency": currency,
        "amount_sek": amount_sek,
        "category": category,
        "subcategory": subcategory,
        "merchant": merchant,
        "description": description,
        "notes": notes,
        "odometer_km": odo,
        "is_recurring": is_recurring,
        "recurrence_freq": recurrence_freq,
        "is_loan_principal": bool(data.get("is_loan_principal", False)),
    }


def validate_receipt_bytes(raw: bytes, content_type: str | None, filename: str | None) -> tuple[str, str]:
    """Validate receipt image/PDF upload by size, MIME type, and magic bytes. Returns (mime, ext)."""
    if not raw:
        raise ValueError("Receipt file is empty.")
    if len(raw) > MAX_RECEIPT_BYTES:
        raise ValueError(f"Receipt exceeds {MAX_RECEIPT_BYTES // (1024 * 1024)} MB limit.")

    # Detect actual file type via magic bytes first (never trust client filename/header blindly)
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if raw.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"

    raise ValueError("Unsupported receipt file format. Allowed: JPEG, PNG, WebP, or PDF.")


def parse_expense_receipt_text(text: str) -> dict[str, Any]:
    """Free, local, zero-dependency Swedish receipt parser for general vehicle expenses."""
    txt = (text or "").strip()
    date_m = re.search(r"(20\d{2})[.\-/](\d{2})[.\-/](\d{2})", txt)
    expense_date = f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}" if date_m else ""

    ignored = re.compile(r"\b(moms|vat|delsumma|subtotal|rabatt|discount|org\.?nr|faktura|tel)\b", re.I)
    total_re = re.compile(r"\b(att\s+betala|totalt?|summa|belopp|total|amount\s+due|kortköp)\b", re.I)
    amt_re = re.compile(r"(\d{1,3}(?:[ \u00a0]\d{3})*[.,]\d{2}|\d+[.,]\d{2})")

    amount = None
    for line in txt.splitlines():
        if ignored.search(line):
            continue
        if total_re.search(line):
            hits = amt_re.findall(line)
            if hits:
                amount = float(hits[-1].replace(" ", "").replace("\u00a0", "").replace(",", "."))
                break
    if amount is None:
        curr_hits = re.findall(r"(\d{1,3}(?:[ \u00a0]\d{3})*[.,]\d{2}|\d+[.,]\d{2})\s*(?:SEK|kr)\b", txt, re.I)
        if curr_hits:
            amount = float(curr_hits[-1].replace(" ", "").replace("\u00a0", "").replace(",", "."))

    low = txt.lower()
    category = "other"
    if any(k in low for k in ("däck", "tyre", "tire", "däckhotell", "balansering", "vianor", "euromaster", "däckia")):
        category = "tyres"
    elif any(k in low for k in ("besikt", "bilprovning", "opus", "dekra", "carspect")):
        category = "inspection"
    elif any(k in low for k in ("tvätt", "bilstvätt", "wash", "vax", "rekond")):
        category = "wash_detailing"
    elif any(k in low for k in ("parker", "aimo", "easypark", "parkster", "apcoa", "garage")):
        category = "parking_garage"
    elif any(k in low for k in ("försäkr", "if ", "folksam", "trygg-hansa", "länsförsäkr", "hedvig", "ica försäkring")):
        category = "insurance"
    elif any(k in low for k in ("skatt", "transportstyrelsen", "trängsel")):
        category = "tolls_congestion" if "trängsel" in low else "vehicle_tax"
    elif any(k in low for k in ("service", "olja", "filter", "verkstad", "mekonomen", "autoexperten", "meca")):
        category = "scheduled_maintenance" if "service" in low else "workshop_repairs"
    elif any(k in low for k in ("biltema", "autodoc", "skruvat", "reservdel")):
        category = "spare_parts_diy"
    elif any(k in low for k in ("bensin", "diesel", "ingo", "preem", "circle k", "okq8", "st1", "tanka", "ladd")):
        category = "fuel_charging"

    merchant = ""
    for line in txt.splitlines():
        s = line.strip()
        if len(s) >= 2 and not re.match(r"^[\d\s.,:/\-]+$", s):
            merchant = s[:80]
            break

    odo_m = re.search(r"(?:mätarställning|odometer|odo|km)[:\s]+(\d{1,3}(?:[ \u00a0]\d{3})+|\d{4,7})\b", txt, re.I)
    odometer_km = float(odo_m.group(1).replace(" ", "").replace("\u00a0", "")) if odo_m else None

    return {
        "expense_date": expense_date,
        "amount": round_sek(amount) if amount is not None else None,
        "currency": "SEK",
        "category": category,
        "merchant": merchant,
        "odometer_km": odometer_km,
        "requires_confirmation": True,
    }


def _cost_type_for_category(cat_key: str, category_map: dict[str, dict[str, Any]]) -> str:
    c = category_map.get(cat_key)
    if c and c.get("cost_type") in ("fixed", "variable", "financing"):
        return str(c["cost_type"])
    return "variable"


def compute_ownership_overview(
    *,
    expenses: list[dict[str, Any]],
    categories: list[dict[str, Any]],
    vehicles: list[dict[str, Any]],
    recurring_rules: list[dict[str, Any]],
    budgets: list[dict[str, Any]],
    fill_ups: list[dict[str, Any]],
    maintenance_records: list[dict[str, Any]],
    range_key: str = "rolling_12m",
    start_date: str | None = None,
    end_date: str | None = None,
    vehicle_id: int | None = None,
    category_filter: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Comprehensive, transparent TCO calculation engine.

    Rules enforced:
    - Excludes `is_loan_principal=True` items from economic ownership cost.
    - Never adds vehicle purchase price to depreciation + cash expenses.
    - For leased vehicles, depreciation is 0 (labeled N/A — leased) while leasing fees
      count under financing costs.
    - Uses actual odometer span when reliable; otherwise clearly labels estimated annual mileage.
    """
    t = today or stockholm_today()
    lo, hi, range_label = resolve_date_range(range_key, start_date, end_date, today=t)
    cat_map = {c["key"]: c for c in categories}

    # Filter vehicles
    scoped_vehicles = [v for v in vehicles if vehicle_id is None or v["id"] == vehicle_id]

    # Filter expenses by vehicle & optional category
    veh_expenses = [
        e for e in expenses
        if (vehicle_id is None or e.get("vehicle_id") == vehicle_id)
        and (not category_filter or category_filter == "all" or e.get("category") == category_filter)
    ]

    # Partition into selected range & prior equivalent period (for YoY comparison)
    in_range: list[dict[str, Any]] = []
    for e in veh_expenses:
        ed = parse_date_safe(e.get("expense_date"))
        if not ed:
            continue
        if lo and ed < lo:
            continue
        if hi and ed > hi:
            continue
        in_range.append(e)

    # Actual effective date bounds for annualization & depreciation proration
    if lo is not None:
        eff_lo = lo
    elif in_range:
        eff_lo = min(parse_date_safe(e["expense_date"]) for e in in_range if parse_date_safe(e["expense_date"]))
    else:
        eff_lo = t.replace(month=1, day=1)
    eff_hi = hi or t
    period_days = max(1, (eff_hi - eff_lo).days + 1)
    period_months = max(1.0, period_days / 30.4375)

    # Aggregate cash expenses (Decimal-safe)
    total_cash = Decimal("0")
    fixed_total = Decimal("0")
    variable_total = Decimal("0")
    financing_total = Decimal("0")
    loan_principal_excluded = Decimal("0")
    by_cat: dict[str, Decimal] = defaultdict(Decimal)
    by_cat_count: dict[str, int] = defaultdict(int)
    by_month: dict[str, dict[str, Decimal]] = defaultdict(lambda: {
        "total": Decimal("0"), "fixed": Decimal("0"), "variable": Decimal("0"),
        "financing": Decimal("0"), "fuel": Decimal("0"), "other": Decimal("0"),
    })

    for e in in_range:
        amt = to_dec(e.get("amount_sek", e.get("amount", 0)))
        if e.get("is_loan_principal"):
            loan_principal_excluded += amt
            continue
        cat_key = e.get("category") or "other"
        ctype = _cost_type_for_category(cat_key, cat_map)
        total_cash += amt
        if ctype == "fixed":
            fixed_total += amt
        elif ctype == "financing":
            financing_total += amt
        else:
            variable_total += amt

        by_cat[cat_key] += amt
        by_cat_count[cat_key] += 1
        mkey = (e.get("expense_date") or "")[:7]
        if len(mkey) == 7:
            by_month[mkey]["total"] += amt
            by_month[mkey][ctype] += amt
            if cat_key == "fuel_charging":
                by_month[mkey]["fuel"] += amt
            else:
                by_month[mkey]["other"] += amt

    # Depreciation calculation (only for owned vehicles with purchase price & current value)
    dep_period = Decimal("0")
    dep_annual = Decimal("0")
    dep_details: list[dict[str, Any]] = []
    has_leased = False
    for v in scoped_vehicles:
        otype = (v.get("ownership_type") or "owned").lower()
        if otype == "leased":
            has_leased = True
            dep_details.append({
                "vehicle_id": v["id"],
                "name": v.get("nickname") or f"{v.get('make','')} {v.get('model','')}".strip(),
                "ownership_type": "leased",
                "available": False,
                "reason": "Leased vehicle — leasing fees are counted in Financing & Leasing instead of depreciation.",
            })
            continue
        p_price = v.get("purchase_price_sek")
        est_val = v.get("estimated_value_sek")
        p_date = parse_date_safe(v.get("purchase_date"))
        if p_price is not None and est_val is not None and p_price >= 0 and est_val >= 0:
            total_dep = max(Decimal("0"), to_dec(p_price) - to_dec(est_val))
            if p_date and t > p_date:
                owned_days = max(1, (t - p_date).days)
                daily_dep = total_dep / Decimal(owned_days)
                annual_v_dep = daily_dep * Decimal("365")
                # Overlap between ownership span and selected period
                ov_lo = max(eff_lo, p_date)
                ov_hi = min(eff_hi, t)
                ov_days = max(0, (ov_hi - ov_lo).days) if ov_hi >= ov_lo else 0
                period_v_dep = daily_dep * Decimal(ov_days)
                dep_period += period_v_dep
                dep_annual += annual_v_dep
                dep_details.append({
                    "vehicle_id": v["id"],
                    "name": v.get("nickname") or f"{v.get('make','')} {v.get('model','')}".strip(),
                    "ownership_type": otype,
                    "available": True,
                    "purchase_price_sek": round_sek(p_price),
                    "estimated_value_sek": round_sek(est_val),
                    "total_depreciation_sek": round_sek(total_dep),
                    "owned_days": owned_days,
                    "annual_depreciation_sek": round_sek(annual_v_dep),
                    "period_depreciation_sek": round_sek(period_v_dep),
                })
            else:
                dep_details.append({
                    "vehicle_id": v["id"],
                    "name": v.get("nickname") or f"{v.get('make','')} {v.get('model','')}".strip(),
                    "ownership_type": otype,
                    "available": False,
                    "total_depreciation_sek": round_sek(total_dep),
                    "reason": "Add a purchase date to prorate annual and period depreciation.",
                })
        else:
            dep_details.append({
                "vehicle_id": v["id"],
                "name": v.get("nickname") or f"{v.get('make','')} {v.get('model','')}".strip(),
                "ownership_type": otype,
                "available": False,
                "reason": "Add purchase price and estimated current value in My Vehicle to calculate depreciation.",
            })

    # Distance driven (prefer actual odometer span inside period, fallback to estimated annual mileage)
    odo_by_vehicle: dict[int | None, list[tuple[date, float]]] = defaultdict(list)
    for f in fill_ups:
        if f.get("is_sample"):
            continue
        if vehicle_id is not None and f.get("vehicle_id") != vehicle_id:
            continue
        if f.get("odometer_km") is not None:
            fd = parse_date_safe(f.get("filled_at"))
            if fd and eff_lo <= fd <= eff_hi:
                odo_by_vehicle[f.get("vehicle_id")].append((fd, float(f["odometer_km"])))
    for m in maintenance_records:
        if vehicle_id is not None and m.get("vehicle_id") != vehicle_id:
            continue
        if m.get("odometer_km") is not None:
            md = parse_date_safe(m.get("service_date"))
            if md and eff_lo <= md <= eff_hi:
                odo_by_vehicle[m.get("vehicle_id")].append((md, float(m["odometer_km"])))
    for e in in_range:
        if e.get("odometer_km") is not None and e.get("source_type") is None:
            ed = parse_date_safe(e.get("expense_date"))
            if ed:
                odo_by_vehicle[e.get("vehicle_id")].append((ed, float(e["odometer_km"])))

    measured_spans: list[float] = []
    participants = {v["id"] for v in scoped_vehicles} or set(odo_by_vehicle)
    for vid in participants:
        points = sorted(odo_by_vehicle.get(vid, ()))
        if len(points) < 2:
            continue
        # A partial observation window cannot represent the whole expense period.
        if (points[-1][0] - points[0][0]).days < max(1, period_days - 2):
            continue
        readings = [km for _, km in points]
        if readings != sorted(readings) or readings[-1] - readings[0] < 50:
            continue
        measured_spans.append(readings[-1] - readings[0])
    actual_km = sum(measured_spans) if participants and len(measured_spans) == len(participants) else None

    est_annual_km = sum(float(v.get("annual_distance_km") or 0.0) for v in scoped_vehicles)
    if est_annual_km <= 0:
        est_annual_km = 15000.0

    if actual_km is not None and actual_km > 0:
        distance_km = actual_km
        distance_basis = "actual_odometer"
        distance_note = f"Based on odometer intervals for {len(measured_spans)} vehicle(s) covering the selected period."
    else:
        distance_km = round(est_annual_km * (period_days / 365.0), 1)
        distance_basis = "estimated_annual"
        distance_note = f"Estimated from vehicle annual distance ({est_annual_km:,.0f} km/yr prorated over {period_days} days)."

    distance_mil = round(distance_km / 10.0, 2) if distance_km > 0 else 0.0

    # Total economic cost (cash + depreciation, excluding purchase price & loan principal)
    total_economic = total_cash + dep_period
    cash_f = float(total_cash)
    econ_f = float(total_economic)

    monthly_cash = round_sek(total_cash / to_dec(period_months))
    annual_cash_runrate = round_sek(total_cash * to_dec(365.0 / period_days)) if period_days >= 14 else round_sek(total_cash * to_dec(12.0 / period_months))
    monthly_econ = round_sek(total_economic / to_dec(period_months))

    # Estimated future annual ownership cost (recurring rules + projected variable spend)
    scoped_recurring = [
        r for r in recurring_rules
        if r.get("enabled", True) and (vehicle_id is None or r.get("vehicle_id") in (None, vehicle_id))
    ]
    recurring_annual = sum(
        to_dec(r.get("amount_sek", r.get("amount", 0))) * to_dec(annual_multiplier(r.get("recurrence_freq", "monthly")))
        for r in scoped_recurring
        if not r.get("is_loan_principal")
    )
    recurring_cats = {r.get("category") for r in scoped_recurring}
    # For categories without recurring rules, project trailing 12m actual spend (honest estimate)
    rolling_lo = add_months(t, -12) + timedelta(days=1)
    non_rec_trailing = Decimal("0")
    trailing_has_days = set()
    for e in veh_expenses:
        ed = parse_date_safe(e.get("expense_date"))
        if not ed or ed < rolling_lo or ed > t or e.get("is_loan_principal"):
            continue
        trailing_has_days.add(ed)
        if e.get("category") not in recurring_cats:
            non_rec_trailing += to_dec(e.get("amount_sek", e.get("amount", 0)))
    # Scale non-recurring trailing spend to 365 days if history is shorter than 330 days
    if trailing_has_days:
        hist_span = max(30, (t - min(trailing_has_days)).days + 1)
        scale = Decimal("365") / Decimal(hist_span) if hist_span < 330 else Decimal("1")
        projected_non_rec = non_rec_trailing * scale
    else:
        projected_non_rec = Decimal("0")
    estimated_annual_cash = recurring_annual + projected_non_rec
    estimated_annual_econ = estimated_annual_cash + dep_annual

    # Category breakdown sorted largest first
    cat_breakdown = []
    for cat_key, amt_dec in sorted(by_cat.items(), key=lambda x: x[1], reverse=True):
        cmeta = cat_map.get(cat_key, {"label": cat_key.replace("_", " ").title(), "cost_type": "variable", "color": "#64748b"})
        amt_f = round_sek(amt_dec)
        cat_breakdown.append({
            "category": cat_key,
            "label": cmeta.get("label", cat_key),
            "cost_type": cmeta.get("cost_type", "variable"),
            "color": cmeta.get("color", "#64748b"),
            "amount_sek": amt_f,
            "count": by_cat_count[cat_key],
            "share_pct": round((amt_f / cash_f) * 100.0, 1) if cash_f > 0 else 0.0,
            "monthly_avg_sek": round_sek(amt_dec / to_dec(period_months)),
        })

    # Monthly trend series across period (limit empty leading months for all_time)
    month_keys = sorted(by_month.keys())
    if lo and hi and range_key != "all_time":
        cur_m = date(lo.year, lo.month, 1)
        end_m = date(hi.year, hi.month, 1)
        all_m = []
        while cur_m <= end_m and len(all_m) < 60:
            all_m.append(cur_m.strftime("%Y-%m"))
            cur_m = add_months(cur_m, 1)
        month_keys = all_m
    monthly_trend = [
        {
            "month": mk,
            "total_sek": round_sek(by_month[mk]["total"]),
            "fixed_sek": round_sek(by_month[mk]["fixed"]),
            "variable_sek": round_sek(by_month[mk]["variable"]),
            "financing_sek": round_sek(by_month[mk]["financing"]),
            "fuel_sek": round_sek(by_month[mk]["fuel"]),
            "other_sek": round_sek(by_month[mk]["other"]),
        }
        for mk in month_keys
    ]

    # Year-over-Year comparison (always compares current year-to-date vs same window last year, and full years)
    yoy_by_year: dict[int, Decimal] = defaultdict(Decimal)
    yoy_ytd_cur = Decimal("0")
    yoy_ytd_prev = Decimal("0")
    cur_year = t.year
    prev_year = t.year - 1
    ytd_cutoff = (t.month, t.day)
    for e in veh_expenses:
        if e.get("is_loan_principal"):
            continue
        ed = parse_date_safe(e.get("expense_date"))
        if not ed:
            continue
        amt = to_dec(e.get("amount_sek", e.get("amount", 0)))
        yoy_by_year[ed.year] += amt
        if ed.year == cur_year and (ed.month, ed.day) <= ytd_cutoff:
            yoy_ytd_cur += amt
        elif ed.year == prev_year and (ed.month, ed.day) <= ytd_cutoff:
            yoy_ytd_prev += amt

    yoy_diff = yoy_ytd_cur - yoy_ytd_prev
    yoy_pct = round(float((yoy_diff / yoy_ytd_prev) * Decimal("100")), 1) if yoy_ytd_prev > 0 else None
    yoy_years = [
        {"year": y, "total_sek": round_sek(val)}
        for y, val in sorted(yoy_by_year.items())
    ]

    # Budget vs Actual (current month & current year)
    cur_month_str = t.strftime("%Y-%m")
    cur_year_str = str(t.year)
    actual_cur_month_all = sum(
        to_dec(e.get("amount_sek", 0)) for e in veh_expenses
        if not e.get("is_loan_principal") and (e.get("expense_date") or "").startswith(cur_month_str)
    )
    actual_cur_year_all = sum(
        to_dec(e.get("amount_sek", 0)) for e in veh_expenses
        if not e.get("is_loan_principal") and (e.get("expense_date") or "").startswith(cur_year_str)
    )
    budget_items = []
    for b in budgets:
        if vehicle_id is not None and b.get("vehicle_id") not in (None, vehicle_id):
            continue
        b_cat = b.get("category") or "all"
        b_period = b.get("period") or "monthly"
        if b_period == "monthly":
            if b_cat == "all":
                actual = actual_cur_month_all
            else:
                actual = sum(
                    to_dec(e.get("amount_sek", 0)) for e in veh_expenses
                    if not e.get("is_loan_principal")
                    and e.get("category") == b_cat
                    and (e.get("expense_date") or "").startswith(cur_month_str)
                )
        else:
            if b_cat == "all":
                actual = actual_cur_year_all
            else:
                actual = sum(
                    to_dec(e.get("amount_sek", 0)) for e in veh_expenses
                    if not e.get("is_loan_principal")
                    and e.get("category") == b_cat
                    and (e.get("expense_date") or "").startswith(cur_year_str)
                )
        lim = to_dec(b.get("amount_sek", 0))
        pct = round(float((actual / lim) * Decimal("100")), 1) if lim > 0 else 0.0
        status = "exceeded" if pct >= 100 else ("warning" if pct >= 80 else "ok")
        budget_items.append({
            "id": b["id"],
            "vehicle_id": b.get("vehicle_id"),
            "category": b_cat,
            "category_label": "All Categories" if b_cat == "all" else cat_map.get(b_cat, {}).get("label", b_cat),
            "period": b_period,
            "budget_sek": round_sek(lim),
            "actual_sek": round_sek(actual),
            "remaining_sek": round_sek(lim - actual),
            "used_pct": pct,
            "status": status,
        })

    return {
        "range": {
            "key": range_key,
            "label": range_label,
            "start_date": eff_lo.isoformat(),
            "end_date": eff_hi.isoformat(),
            "days": period_days,
            "months": round(period_months, 1),
        },
        "vehicle_id": vehicle_id,
        "category_filter": category_filter or "all",
        "expense_count": len([e for e in in_range if not e.get("is_loan_principal")]),
        "currency": "SEK",
        "summary": {
            "actual_cash_expenses_sek": round_sek(total_cash),
            "fixed_costs_sek": round_sek(fixed_total),
            "variable_costs_sek": round_sek(variable_total),
            "financing_costs_sek": round_sek(financing_total),
            "depreciation_sek": round_sek(dep_period),
            "total_economic_cost_sek": round_sek(total_economic),
            "loan_principal_excluded_sek": round_sek(loan_principal_excluded),
            "monthly_cash_sek": monthly_cash,
            "annual_cash_runrate_sek": annual_cash_runrate,
            "monthly_economic_sek": monthly_econ,
            "estimated_annual_cash_sek": round_sek(estimated_annual_cash),
            "estimated_annual_depreciation_sek": round_sek(dep_annual),
            "estimated_annual_economic_sek": round_sek(estimated_annual_econ),
            "recurring_annual_committed_sek": round_sek(recurring_annual),
            "cost_per_km_cash_sek": round(cash_f / distance_km, 2) if distance_km > 0 else None,
            "cost_per_mil_cash_sek": round(cash_f / distance_mil, 2) if distance_mil > 0 else None,
            "cost_per_km_economic_sek": round(econ_f / distance_km, 2) if distance_km > 0 else None,
            "cost_per_mil_economic_sek": round(econ_f / distance_mil, 2) if distance_mil > 0 else None,
            "has_leased_vehicle": has_leased,
            "is_annual_estimate": True,
        },
        "distance": {
            "distance_km": distance_km,
            "distance_mil": distance_mil,
            "basis": distance_basis,
            "note": distance_note,
            "estimated_annual_km": est_annual_km,
        },
        "depreciation_details": dep_details,
        "category_breakdown": cat_breakdown,
        "largest_categories": cat_breakdown[:5],
        "monthly_trend": monthly_trend,
        "yoy": {
            "current_year": cur_year,
            "previous_year": prev_year,
            "ytd_current_sek": round_sek(yoy_ytd_cur),
            "ytd_previous_sek": round_sek(yoy_ytd_prev),
            "ytd_diff_sek": round_sek(yoy_diff),
            "ytd_change_pct": yoy_pct,
            "by_year": yoy_years,
        },
        "budgets": budget_items,
        "methodology_notes": [
            "Actual cash expenses reflect recorded outflows from Fuel Log, linked Maintenance, Insurance payments, and manual Expenses (zero duplicates enforced by unique source links).",
            "Fixed costs include Insurance, Vehicle Tax, Parking/Garage, and Inspection. Financing & Leasing is tracked separately from Fixed and Variable costs.",
            "Loan principal payments and vehicle purchase price are excluded from economic ownership cost so they are never double-counted with depreciation.",
            "Leased vehicles report 0 SEK depreciation; lease fees appear under Financing & Leasing.",
            "Estimated annual ownership cost combines committed recurring rules with trailing 12-month non-recurring actuals plus prorated annual depreciation.",
        ],
    }


def evaluate_maintenance_tasks(
    tasks: list[dict[str, Any]],
    current_odometer_by_vehicle: dict[int, float | None],
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Evaluate date-based and mileage-based maintenance intervals."""
    t = today or stockholm_today()
    out: list[dict[str, Any]] = []
    for task in tasks:
        if not task.get("enabled", True):
            continue
        vid = task.get("vehicle_id")
        cur_odo = current_odometer_by_vehicle.get(vid) if vid is not None else None
        last_date = parse_date_safe(task.get("last_completed_date"))
        last_odo = task.get("last_completed_odometer_km")
        int_months = task.get("interval_months")
        int_km = task.get("interval_km")

        next_date = parse_date_safe(task.get("next_due_date"))
        if next_date is None and last_date and int_months:
            next_date = add_months(last_date, int(int_months))
        next_odo = task.get("next_due_odometer_km")
        if next_odo is None and last_odo is not None and int_km:
            next_odo = float(last_odo) + float(int_km)

        days_left = (next_date - t).days if next_date else None
        km_left = round(float(next_odo) - float(cur_odo), 0) if (next_odo is not None and cur_odo is not None) else None

        status = "ok"
        if (days_left is not None and days_left < 0) or (km_left is not None and km_left < 0):
            status = "overdue"
        elif (days_left is not None and days_left <= 30) or (km_left is not None and km_left <= 1500):
            status = "due_soon"

        # Progress percentage (whichever trigger is closer)
        progress_pct = None
        pcts = []
        if int_months and last_date and next_date:
            total_d = max(1, (next_date - last_date).days)
            elapsed_d = (t - last_date).days
            pcts.append(min(120.0, max(0.0, (elapsed_d / total_d) * 100.0)))
        if int_km and last_odo is not None and cur_odo is not None and float(int_km) > 0:
            pcts.append(min(120.0, max(0.0, ((float(cur_odo) - float(last_odo)) / float(int_km)) * 100.0)))
        if pcts:
            progress_pct = round(max(pcts), 1)

        out.append({
            **task,
            "current_odometer_km": cur_odo,
            "computed_next_date": next_date.isoformat() if next_date else None,
            "computed_next_odometer_km": round(float(next_odo), 0) if next_odo is not None else None,
            "days_remaining": days_left,
            "km_remaining": km_left,
            "status": status,
            "progress_pct": progress_pct,
        })
    order = {"overdue": 0, "due_soon": 1, "ok": 2}
    out.sort(key=lambda x: (order.get(x["status"], 3), x["days_remaining"] if x["days_remaining"] is not None else 99999))
    return out


def evaluate_reminders(
    reminders: list[dict[str, Any]],
    current_odometer_by_vehicle: dict[int, float | None],
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Classify reminders into overdue, upcoming, active, or completed."""
    t = today or stockholm_today()
    out: list[dict[str, Any]] = []
    for r in reminders:
        status = r.get("status") or "active"
        if status == "completed" or status == "dismissed":
            out.append({**r, "computed_state": status, "days_remaining": None, "km_remaining": None})
            continue
        due_d = parse_date_safe(r.get("due_date"))
        due_odo = r.get("due_odometer_km")
        lead_days = int(r.get("lead_days") or 14)
        vid = r.get("vehicle_id")
        cur_odo = current_odometer_by_vehicle.get(vid) if vid is not None else None
        days_left = (due_d - t).days if due_d else None
        km_left = round(float(due_odo) - float(cur_odo), 0) if (due_odo is not None and cur_odo is not None) else None

        if (days_left is not None and days_left < 0) or (km_left is not None and km_left < 0):
            state = "overdue"
        elif (days_left is not None and days_left <= lead_days) or (km_left is not None and km_left <= 1000):
            state = "upcoming"
        else:
            state = "active"
        out.append({
            **r,
            "current_odometer_km": cur_odo,
            "computed_state": state,
            "days_remaining": days_left,
            "km_remaining": km_left,
        })
    rank = {"overdue": 0, "upcoming": 1, "active": 2, "completed": 3, "dismissed": 4}
    out.sort(key=lambda x: (rank.get(x["computed_state"], 5), x["days_remaining"] if x["days_remaining"] is not None else 99999))
    return out


def load_insurance_benchmarks(path: Path | None = None) -> dict[str, Any]:
    p = path or BENCHMARKS_PATH
    if not p.is_file():
        return {"metadata": {}, "comparison_services": [], "benchmarks": []}
    return json.loads(p.read_text(encoding="utf-8"))
