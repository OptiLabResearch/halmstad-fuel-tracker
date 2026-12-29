"""Discount, membership, loyalty-tier, campaign, free-litre & cashback engine."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")

DEFAULT_DISCOUNT_PROFILE: dict[str, Any] = {
    "memberships": {
        "preem_member": False,
        "circlek_extra": False,
        "ok_member": False,
        "st1_mobility": False,
    },
    "cards": {
        "preem_privat": False,
        "preem_mastercard": False,
        "carpay": False,
        "qstar_smartkort": False,
    },
    "circlek_visits_90d": 0,
    "circlek_registered_date": None,
    "circlek_welcome_remaining": 3,
    "ingo_free_litres": 0.0,
    "tanka_bonus_balance_sek": 0.0,
    "current_fuel_level_pct": 15.0,
    "include_cashback_in_ranking": False,
}


def stockholm_today(now: datetime | None = None) -> date:
    if now is None:
        return datetime.now(STOCKHOLM_TZ).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=STOCKHOLM_TZ).date()
    return now.astimezone(STOCKHOLM_TZ).date()


def _parse_date(val: str | None) -> date | None:
    if not val:
        return None
    try:
        return date.fromisoformat(val[:10])
    except Exception:
        return None


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return date(y, m, day)


def _to_optional_bool(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes"):
            return True
        if low in ("0", "false", "no"):
            return False
    return None


def infer_station_type(station: dict[str, Any]) -> str:
    """Return 'unmanned' or 'staffed' based on explicit override, brand, or 24x7/name hint."""
    override = station.get("station_type_override")
    if override in ("staffed", "unmanned"):
        return override
    brand = (station.get("brand") or "").lower()
    if brand in ("ingo", "tanka", "qstar", "din-x", "ps energi"):
        return "unmanned"
    name = (station.get("name") or "").lower()
    if "automat" in name or "express" in name or "såifa" in name or "saifa" in name:
        return "unmanned"
    if _to_optional_bool(station.get("open_24x7")) is True:
        return "unmanned"
    return "staffed"


def _rule_matches_date(rule: dict[str, Any], today: date) -> bool:
    s = _parse_date(rule.get("start_date"))
    e = _parse_date(rule.get("end_date"))
    if s and today < s:
        return False
    if e and today > e:
        return False
    return True


def _rule_eligible(
    rule: dict[str, Any],
    station: dict[str, Any],
    station_type: str,
    fuel_type: str,
    profile: dict[str, Any],
    today: date,
) -> bool:
    if not rule.get("enabled", False):
        return False
    if not rule.get("verified", False) and not rule.get("user_confirmed", False):
        return False
    if rule.get("amount_sek") is None and rule.get("percent") is None:
        return False
    # Brand or specific station match
    sid = rule.get("station_id")
    if sid and sid != station.get("id"):
        return False
    rbrand = (rule.get("brand") or "").strip().lower()
    sbrand = (station.get("brand") or "").strip().lower()
    if rbrand and rbrand != "all" and rbrand != sbrand:
        return False
    # Fuel match
    ftypes = rule.get("fuel_types") or []
    if ftypes and fuel_type not in ftypes:
        return False
    # Station type match
    rtype = rule.get("station_type") or "all"
    if rtype != "all" and rtype != station_type:
        return False
    # Date window (Europe/Stockholm)
    if not _rule_matches_date(rule, today):
        return False
    # Membership & card checks
    memberships = profile.get("memberships") or {}
    cards = profile.get("cards") or {}
    req_m = rule.get("requires_membership")
    if req_m and not memberships.get(req_m, False):
        return False
    req_c = rule.get("requires_card")
    if req_c and not cards.get(req_c, False):
        return False
    # Loyalty tier visits window
    dtype = rule.get("discount_type")
    if dtype == "loyalty_tier":
        visits = int(profile.get("circlek_visits_90d") or 0)
        lo = rule.get("tier_min_visits")
        hi = rule.get("tier_max_visits")
        if lo is not None and visits < lo:
            return False
        if hi is not None and visits > hi:
            return False
    # Welcome offer check — require registration date so expired offers cannot remain eligible indefinitely
    if dtype == "welcome_offer":
        rem = int(profile.get("circlek_welcome_remaining") or 0)
        if rem <= 0:
            return False
        reg = _parse_date(profile.get("circlek_registered_date"))
        if reg is None:
            return False
        months = int(rule.get("welcome_months") or 2)
        if today > _add_months(reg, months):
            return False
    return True


def _per_litre_value(rule: dict[str, Any], pump_price: float) -> float:
    amt = rule.get("amount_sek")
    if amt is not None:
        return max(0.0, float(amt))
    pct = rule.get("percent")
    if pct is not None:
        return max(0.0, pump_price * (float(pct) / 100.0))
    return 0.0


def evaluate_station_discount(
    station: dict[str, Any],
    fuel_type: str,
    pump_price: float,
    fill_litres: float,
    rules: list[dict[str, Any]],
    profile: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute effective price, immediate savings, free litres, bonus & future cashback."""
    today = stockholm_today(now)
    station_type = infer_station_type(station)
    fill_litres = max(1.0, float(fill_litres))

    immediate_candidates: list[tuple[float, dict[str, Any]]] = []
    cashback_candidates: list[tuple[float, dict[str, Any]]] = []

    for r in rules:
        if not _rule_eligible(r, station, station_type, fuel_type, profile, today):
            continue
        val = _per_litre_value(r, pump_price)
        if val <= 0:
            continue
        if r.get("is_annual_cashback"):
            cashback_candidates.append((val, r))
        else:
            immediate_candidates.append((val, r))

    # Stacking: apply stackable rules additively, and only the single BEST non-stackable rule.
    # Prevent double-counting OKQ8 cashback with CarPay if stacking is highest_only.
    best_imm_non_stack = max(
        (x for x in immediate_candidates if x[1].get("stacking_mode", "highest_only") != "stackable"),
        key=lambda x: x[0],
        default=None,
    )
    stack_imm = [x for x in immediate_candidates if x[1].get("stacking_mode") == "stackable"]

    best_cb_non_stack = max(
        (x for x in cashback_candidates if x[1].get("stacking_mode", "highest_only") != "stackable"),
        key=lambda x: x[0],
        default=None,
    )
    stack_cb = [x for x in cashback_candidates if x[1].get("stacking_mode") == "stackable"]

    applied: list[dict[str, Any]] = []
    imm_per_l = 0.0
    cb_per_l = 0.0
    campaign_label = None
    campaign_expires = None

    if best_imm_non_stack:
        v, r = best_imm_non_stack
        imm_per_l += v
        applied.append({
            "id": r["id"], "name": r["name"], "amount_sek": round(v, 3),
            "kind": "immediate", "end_date": r.get("end_date"), "source_url": r.get("source_url"),
        })
        if r.get("end_date"):
            campaign_label = r["name"]
            campaign_expires = r["end_date"]

    for v, r in stack_imm:
        imm_per_l += v
        applied.append({
            "id": r["id"], "name": r["name"], "amount_sek": round(v, 3),
            "kind": "immediate", "end_date": r.get("end_date"), "source_url": r.get("source_url"),
        })
        if r.get("end_date") and not campaign_label:
            campaign_label = r["name"]
            campaign_expires = r["end_date"]

    # OKQ8 rule: do NOT auto-combine OK membership cashback with CarPay immediate discount
    block_cb = (
        (station.get("brand") or "").lower() == "okq8"
        and any(a["id"] == "okq8-carpay-staffed" for a in applied)
    )
    if not block_cb:
        if best_cb_non_stack:
            v, r = best_cb_non_stack
            cb_per_l += v
            applied.append({
                "id": r["id"], "name": r["name"], "amount_sek": round(v, 3),
                "kind": "annual_cashback", "end_date": r.get("end_date"), "source_url": r.get("source_url"),
            })
        for v, r in stack_cb:
            cb_per_l += v
            applied.append({
                "id": r["id"], "name": r["name"], "amount_sek": round(v, 3),
                "kind": "annual_cashback", "end_date": r.get("end_date"), "source_url": r.get("source_url"),
            })

    imm_per_l = min(imm_per_l, pump_price)
    eff_per_l = round(max(0.0, pump_price - imm_per_l), 3)
    original_total = round(pump_price * fill_litres, 2)
    after_per_l_total = eff_per_l * fill_litres

    # Free fuel litres (INGO)
    free_litres_used = 0.0
    free_litres_value = 0.0
    if (station.get("brand") or "").lower() == "ingo":
        avail_free = max(0.0, float(profile.get("ingo_free_litres") or 0.0))
        if avail_free > 0:
            free_litres_used = round(min(avail_free, fill_litres), 2)
            free_litres_value = round(free_litres_used * eff_per_l, 2)
            after_per_l_total = max(0.0, after_per_l_total - free_litres_value)

    # Redeemable bonus balance (Tanka / CarPay)
    bonus_used = 0.0
    if (station.get("brand") or "").lower() == "tanka":
        avail_bonus = max(0.0, float(profile.get("tanka_bonus_balance_sek") or 0.0))
        if avail_bonus > 0:
            bonus_used = round(min(avail_bonus, after_per_l_total), 2)
            after_per_l_total = max(0.0, after_per_l_total - bonus_used)

    effective_total = round(after_per_l_total, 2)
    immediate_savings = round(original_total - effective_total, 2)
    cashback_total = round(cb_per_l * fill_litres, 2)

    include_cb = bool(profile.get("include_cashback_in_ranking", False))
    ranking_total = round(effective_total - (cashback_total if include_cb else 0.0), 2)

    return {
        "station_type": station_type,
        "fill_litres": round(fill_litres, 1),
        "original_price_sek": round(pump_price, 3),
        "discount_per_litre_sek": round(imm_per_l, 3),
        "effective_price_sek": eff_per_l,
        "original_total_sek": original_total,
        "effective_total_sek": effective_total,
        "immediate_savings_sek": immediate_savings,
        "free_litres_used": free_litres_used,
        "free_litres_value_sek": free_litres_value,
        "bonus_used_sek": bonus_used,
        "cashback_per_litre_sek": round(cb_per_l, 3),
        "cashback_total_sek": cashback_total,
        "ranking_total_sek": ranking_total,
        "campaign_label": campaign_label,
        "campaign_expires": campaign_expires,
        "applied_rules": applied,
    }
