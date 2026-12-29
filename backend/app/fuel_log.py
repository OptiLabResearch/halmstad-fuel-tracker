"""Fuel Log & Driving Analytics engine (LubeLogger partial/missed-fill math, 2-of-3 solver)."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .models import FUEL_TYPES

STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")


def stockholm_today(now: datetime | None = None) -> date:
    if now is None:
        return datetime.now(STOCKHOLM_TZ).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=STOCKHOLM_TZ).date()
    return now.astimezone(STOCKHOLM_TZ).date()


def parse_bool_strict(val: Any, field_name: str = "boolean") -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int) and val in (0, 1):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "ja", "y"):
            return True
        if low in ("false", "0", "no", "nej", "n"):
            return False
    raise ValueError(f"Invalid boolean value for {field_name}: {val!r}")


def _parse_finite_float(val: Any, field_name: str) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError(f"Invalid numeric value for {field_name}.")
    if isinstance(val, str):
        val = val.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        if not val:
            return None
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {field_name}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be a finite number.")
    return num


def solve_two_of_three(
    litres: float | None,
    effective_price_sek: float | None,
    total_paid_sek: float | None,
) -> tuple[float, float, float]:
    """Solve any missing value given at least two of litres, effective price/L, and total paid."""
    l_val = _parse_finite_float(litres, "litres")
    p_val = _parse_finite_float(effective_price_sek, "effective_price_sek")
    t_val = _parse_finite_float(total_paid_sek, "total_paid_sek")

    for name, v in (("litres", l_val), ("effective_price_sek", p_val), ("total_paid_sek", t_val)):
        if v is not None and v <= 0:
            raise ValueError(f"{name} must be greater than zero.")

    l_ok = l_val is not None
    p_ok = p_val is not None
    t_ok = t_val is not None

    if l_ok and p_ok and t_ok:
        expected_total = l_val * p_val
        # Allow minor Swedish rounding (öresavrundning / 1 SEK rounding / rounded litres display)
        tolerance = max(1.0, t_val * 0.005)
        if abs(expected_total - t_val) > tolerance:
            raise ValueError(
                f"Inconsistent values: {l_val:.2f} L × {p_val:.3f} kr/l = {expected_total:.2f} SEK, "
                f"does not match total {t_val:.2f} SEK."
            )
        out_l, out_p, out_t = round(l_val, 2), round(p_val, 3), round(t_val, 2)
    elif l_ok and p_ok:
        out_l, out_p, out_t = round(l_val, 2), round(p_val, 3), round(l_val * p_val, 2)
    elif l_ok and t_ok:
        out_l, out_p, out_t = round(l_val, 2), round(t_val / l_val, 3), round(t_val, 2)
    elif p_ok and t_ok:
        out_l, out_p, out_t = round(t_val / p_val, 2), round(p_val, 3), round(t_val, 2)
    else:
        raise ValueError("Provide at least two of: litres, effective_price_sek, total_paid_sek.")

    if out_l <= 0 or out_p <= 0 or out_t <= 0:
        raise ValueError("Calculated litres, price, and total must all remain greater than zero after rounding.")
    return out_l, out_p, out_t


def _parse_dt(ts: str | None) -> datetime | None:
    """Parse any date-only, naive (Europe/Stockholm), or aware ISO timestamp into aware UTC."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        value = ts.strip().replace("Z", "+00:00")
        if not value:
            return None
        if len(value) == 10:
            value += "T12:00:00"
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=STOCKHOLM_TZ)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_fill_dt(ts: str | None) -> datetime | None:
    return _parse_dt(ts)


def _to_stockholm_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=STOCKHOLM_TZ)
    return dt.astimezone(STOCKHOLM_TZ)


def normalize_fill_up(
    data: dict[str, Any],
    *,
    changed_fields: set[str] | None = None,
    is_patch: bool = False,
    allow_future: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Shared validation & normalization for POST, PATCH, and CSV fill-up imports."""
    filled_at_raw = str(data.get("filled_at") or "").strip()
    dt = _parse_dt(filled_at_raw)
    if dt is None:
        raise ValueError("Invalid filled_at timestamp. Use ISO format (YYYY-MM-DD or YYYY-MM-DDTHH:MM).")
    if not allow_future:
        sthlm_date = _to_stockholm_dt(dt).date()
        if sthlm_date > stockholm_today(now) + timedelta(days=1):
            raise ValueError("Fill-up date cannot be in the future.")

    fuel_type = str(data.get("fuel_type") or "bensin_95").strip()
    if fuel_type not in FUEL_TYPES:
        raise ValueError(f"Invalid fuel_type: {fuel_type}")

    odo = _parse_finite_float(data.get("odometer_km"), "odometer_km")
    if odo is not None and odo < 0:
        raise ValueError("odometer_km cannot be negative.")

    disc = _parse_finite_float(data.get("discount_sek"), "discount_sek")
    if disc is None:
        disc = 0.0
    if disc < 0 or disc >= 1000:
        raise ValueError("discount_sek must be between 0 and 1000.")

    lit_raw = _parse_finite_float(data.get("litres"), "litres")
    eff_raw = _parse_finite_float(data.get("effective_price_sek"), "effective_price_sek")
    tot_raw = _parse_finite_float(data.get("total_paid_sek"), "total_paid_sek")

    # On PATCH, if the user edited one or two of (litres, effective_price_sek, total_paid_sek)
    # without editing the third, recalculate the untouched field instead of failing on stale prefilled data.
    if is_patch and changed_fields is not None:
        touched_l = "litres" in changed_fields
        touched_p = "effective_price_sek" in changed_fields
        touched_t = "total_paid_sek" in changed_fields
        touched_count = int(touched_l) + int(touched_p) + int(touched_t)
        if touched_count in (1, 2):
            if not touched_t and lit_raw is not None and eff_raw is not None:
                tot_raw = None
            elif not touched_p and lit_raw is not None and tot_raw is not None:
                eff_raw = None
            elif not touched_l and eff_raw is not None and tot_raw is not None:
                lit_raw = None

    litres, eff_p, total_paid = solve_two_of_three(lit_raw, eff_raw, tot_raw)
    if litres > 300:
        raise ValueError("litres cannot exceed 300 L.")
    if eff_p >= 100:
        raise ValueError("effective_price_sek must be less than 100 kr/l.")
    if total_paid >= 10000:
        raise ValueError("total_paid_sek must be less than 10000 SEK.")

    pump_raw = _parse_finite_float(data.get("pump_price_sek"), "pump_price_sek")
    if is_patch and changed_fields is not None:
        pump_touched = "pump_price_sek" in changed_fields and pump_raw is not None
        if not pump_touched:
            pump_raw = None
    if pump_raw is not None:
        if pump_raw <= 0 or pump_raw >= 100:
            raise ValueError("pump_price_sek must be between 0 and 100 kr/l.")
        pump_p = round(pump_raw, 3)
    else:
        pump_p = round(eff_p + (disc / litres), 3)

    is_full = parse_bool_strict(data.get("is_full_tank", True), "is_full_tank")
    missed = parse_bool_strict(data.get("missed_previous", False), "missed_previous")

    station_id_val = data.get("station_id")
    if station_id_val is not None:
        station_id_val = str(station_id_val).strip() or None

    station_name = str(data.get("station_name") or "").strip()[:120]
    brand = str(data.get("brand") or "").strip()[:60]
    notes = str(data.get("notes") or "").strip()[:500]
    vid_raw = data.get("vehicle_id")
    vehicle_id = int(vid_raw) if vid_raw not in (None, "") else None

    return {
        "filled_at": filled_at_raw,
        "station_id": station_id_val,
        "station_name": station_name,
        "brand": brand,
        "fuel_type": fuel_type,
        "odometer_km": odo,
        "litres": litres,
        "pump_price_sek": pump_p,
        "discount_sek": round(disc, 2),
        "effective_price_sek": eff_p,
        "total_paid_sek": total_paid,
        "is_full_tank": is_full,
        "missed_previous": missed,
        "notes": notes,
        "vehicle_id": vehicle_id,
    }


def _period_bounds(
    period: str = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> tuple[date | None, date | None]:
    today = stockholm_today(now)
    lo: date | None = date.fromisoformat(start_date[:10]) if start_date else None
    hi: date | None = date.fromisoformat(end_date[:10]) if end_date else None
    if period == "month":
        if not lo:
            lo = today.replace(day=1)
        if not hi:
            hi = today
    elif period == "year":
        if not lo:
            lo = today.replace(month=1, day=1)
        if not hi:
            hi = today
    return lo, hi


def filter_entries_by_period(
    entries: list[dict[str, Any]],
    period: str = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    if period == "all" and not start_date and not end_date:
        return list(entries)

    lo, hi = _period_bounds(period, start_date, end_date, now)
    out = []
    for e in entries:
        dt = _parse_dt(e.get("filled_at"))
        if not dt:
            continue
        d = _to_stockholm_dt(dt).date()
        if lo and d < lo:
            continue
        if hi and d > hi:
            continue
        out.append(e)
    return out


def _empty_analytics() -> dict[str, Any]:
    return {
        "count": 0,
        "has_sample_data": False,
        "has_future_entries": 0,
        "distance_km": 0.0,
        "litres_total": 0.0,
        "spend_total_sek": 0.0,
        "discount_total_sek": 0.0,
        "weighted_avg_price_sek": None,
        "weighted_avg_pump_price_sek": None,
        "avg_consumption_l_per_100km": None,
        "avg_consumption_l_per_10km": None,
        "cost_per_mil_sek": None,
        "cost_per_km_sek": None,
        "avg_distance_between_fills_km": None,
        "estimated_annual_spend_sek": None,
        "estimated_annual_spend_span_days": None,
        "estimated_annual_spend_is_estimate": True,
        "savings_vs_local_avg_sek": None,
        "local_benchmark_matches": 0,
        "monthly_series": [],
        "consumption_series": [],
        "price_comparison_series": [],
        "by_brand": [],
        "by_station": [],
        "anomalies": [],
        "entries_enriched": [],
    }


def compute_fuel_analytics(
    entries: list[dict[str, Any]],
    local_daily_avg: dict[tuple[str, str], float] | None = None,
    tank_size_l: float = 60.0,
    period: str = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute accurate fuel economy, weighted averages, spending & local benchmark savings.

    Intervals are always computed chronologically across ALL entries first, then filtered
    by period using Europe/Stockholm calendar boundaries so period views preserve baselines.
    """
    if not entries:
        return _empty_analytics()

    lo, hi = _period_bounds(period, start_date, end_date, now)
    today_sthlm = stockholm_today(now)

    # Chronological order using normalized UTC datetimes (prevents naive/aware TypeError)
    ordered = sorted(
        entries,
        key=lambda x: (_parse_dt(x.get("filled_at")) or datetime.min.replace(tzinfo=timezone.utc), x.get("id") or 0),
    )

    total_litres = 0.0
    total_spend = 0.0
    total_pump_spend = 0.0
    total_discount = 0.0
    has_sample = False
    future_count = 0

    by_month: dict[str, dict[str, float]] = defaultdict(lambda: {"spend_sek": 0.0, "litres": 0.0, "distance_km": 0.0, "fills": 0})
    by_brand: dict[str, dict[str, float]] = defaultdict(lambda: {"spend_sek": 0.0, "litres": 0.0, "discount_sek": 0.0, "fills": 0})
    by_station: dict[str, dict[str, float]] = defaultdict(lambda: {"spend_sek": 0.0, "litres": 0.0, "discount_sek": 0.0, "fills": 0, "brand": ""})

    anomalies: list[dict[str, Any]] = []
    consumption_series: list[dict[str, Any]] = []
    price_cmp_series: list[dict[str, Any]] = []
    enriched: list[dict[str, Any]] = []
    filtered_dts: list[tuple[datetime, float]] = []

    # LubeLogger-style consecutive full-tank interval accumulators across FULL history
    baselines: dict[tuple, tuple[float | None, float | None, float]] = {}
    interval_distances: list[float] = []
    measured_distance_km = 0.0
    measured_litres_for_cons = 0.0
    local_vs_actual_savings = 0.0
    local_cmp_count = 0

    for e in ordered:
        key = (e.get("vehicle_id"), e.get("fuel_type"), bool(e.get("is_sample")))
        last_full_odo, last_any_odo, pending_litres = baselines.get(key, (None, None, 0.0))
        litres = float(e.get("litres") or 0.0)
        eff_p = float(e.get("effective_price_sek") or 0.0)
        pump_p = float(e.get("pump_price_sek") or eff_p)
        disc_sek = float(e.get("discount_sek") or 0.0)
        paid = float(e.get("total_paid_sek") or (litres * eff_p))
        odo = float(e["odometer_km"]) if e.get("odometer_km") is not None else None
        is_full = bool(e.get("is_full_tank", True))
        missed = bool(e.get("missed_previous", False))
        brand = (e.get("brand") or e.get("station_name") or "Other").split("·")[0].strip()
        sname = e.get("station_name") or brand
        dt_utc = _parse_dt(e.get("filled_at"))
        dt_sthlm = _to_stockholm_dt(dt_utc) if dt_utc else None
        month_key = dt_sthlm.strftime("%Y-%m") if dt_sthlm else "unknown"
        day_key = dt_sthlm.strftime("%Y-%m-%d") if dt_sthlm else "unknown"
        entry_date = dt_sthlm.date() if dt_sthlm else None

        in_period = True
        if period != "all" or start_date or end_date:
            if entry_date is None:
                in_period = False
            else:
                if lo and entry_date < lo:
                    in_period = False
                if hi and entry_date > hi:
                    in_period = False

        if entry_date and entry_date > today_sthlm + timedelta(days=1):
            future_count += 1

        entry_dist: float | None = None
        entry_cons: float | None = None
        odo_invalid = False
        span_km_used: float | None = None
        span_litres_used: float | None = None

        if odo is not None and last_any_odo is not None and odo <= last_any_odo:
            odo_invalid = True
            if in_period:
                anomalies.append({
                    "id": e.get("id"),
                    "date": day_key,
                    "type": "odometer_decrease",
                    "message": f"Odometer {odo:.0f} km is not greater than previous {last_any_odo:.0f} km.",
                })
            # Reset baseline until the next trustworthy full tank — never reuse invalid reading
            last_full_odo = None
            pending_litres = 0.0
        elif missed:
            # Missed previous fill-up breaks carry-forward chain cleanly
            last_full_odo = odo if is_full else None
            pending_litres = 0.0
        else:
            if odo is not None and last_any_odo is not None:
                entry_dist = round(odo - last_any_odo, 1)

            if is_full and odo is not None:
                if last_full_odo is not None and odo > last_full_odo:
                    span_km = odo - last_full_odo
                    span_litres = pending_litres + litres
                    if span_km > 0 and span_litres > 0:
                        c = (span_litres / span_km) * 100.0
                        # Guard against absurd outliers (e.g. >30 L/100km / >3.0 L/10km from typo)
                        if 1.5 <= c <= 30.0:
                            entry_cons = round(c, 2)
                            span_km_used = span_km
                            span_litres_used = span_litres
                        elif in_period:
                            anomalies.append({
                                "id": e.get("id"),
                                "date": day_key,
                                "type": "consumption_outlier",
                                "message": f"Calculated consumption {c / 10.0:.2f} L/10km looks unusual — check odometer/litres.",
                            })
                last_full_odo = odo
                pending_litres = 0.0
            else:
                # Partial fill-up OR full fill without odometer: fold litres into next odometred full tank
                pending_litres += litres

        if odo is not None and not odo_invalid:
            last_any_odo = odo
        baselines[key] = (last_full_odo, last_any_odo, pending_litres)

        if not in_period:
            continue

        if e.get("is_sample"):
            has_sample = True

        total_litres += litres
        total_spend += paid
        total_pump_spend += litres * pump_p
        total_discount += disc_sek
        if dt_utc is not None:
            filtered_dts.append((dt_utc, paid))

        by_month[month_key]["spend_sek"] += paid
        by_month[month_key]["litres"] += litres
        by_month[month_key]["fills"] += 1
        if entry_dist is not None:
            by_month[month_key]["distance_km"] += entry_dist

        by_brand[brand]["spend_sek"] += paid
        by_brand[brand]["litres"] += litres
        by_brand[brand]["discount_sek"] += disc_sek
        by_brand[brand]["fills"] += 1

        by_station[sname]["spend_sek"] += paid
        by_station[sname]["litres"] += litres
        by_station[sname]["discount_sek"] += disc_sek
        by_station[sname]["fills"] += 1
        by_station[sname]["brand"] = brand

        if litres > tank_size_l * 1.15:
            anomalies.append({
                "id": e.get("id"),
                "date": day_key,
                "type": "high_volume",
                "message": f"{litres:.1f} L exceeds tank capacity ({tank_size_l:.0f} L).",
            })

        if span_km_used is not None and span_litres_used is not None and entry_cons is not None:
            measured_distance_km += span_km_used
            measured_litres_for_cons += span_litres_used
            interval_distances.append(span_km_used)
            consumption_series.append({
                "date": day_key,
                "l_per_100km": entry_cons,
                "l_per_10km": round(entry_cons / 10.0, 2),
                "distance_km": round(span_km_used, 1),
                "litres": round(span_litres_used, 2),
                "station": sname,
            })

        # Benchmark comparison (only where real historical local avg exists — never invented!)
        local_avg = None
        if local_daily_avg and day_key != "unknown":
            local_avg = local_daily_avg.get((day_key, e.get("fuel_type", "bensin_95")))
        if local_avg is not None:
            local_vs_actual_savings += (local_avg - eff_p) * litres
            local_cmp_count += 1
        price_cmp_series.append({
            "date": day_key,
            "actual_sek": round(eff_p, 2),
            "pump_sek": round(pump_p, 2),
            "local_avg_sek": round(local_avg, 2) if local_avg is not None else None,
            "station": sname,
        })

        enriched.append({
            **e,
            "distance_since_last_km": entry_dist,
            "consumption_l_per_100km": entry_cons,
            "consumption_l_per_10km": round(entry_cons / 10.0, 2) if entry_cons is not None else None,
            "local_avg_sek": round(local_avg, 2) if local_avg is not None else None,
        })

    if not enriched:
        res = _empty_analytics()
        res["has_future_entries"] = future_count
        return res

    w_avg_eff = round(total_spend / total_litres, 3) if total_litres > 0 else None
    w_avg_pump = round(total_pump_spend / total_litres, 3) if total_litres > 0 else None
    avg_cons = round((measured_litres_for_cons / measured_distance_km) * 100.0, 2) if measured_distance_km > 0 else None
    if avg_cons is not None and w_avg_eff is not None:
        cost_per_km = round((avg_cons / 100.0) * w_avg_eff, 2)
        cost_per_mil = round((avg_cons / 10.0) * w_avg_eff, 2)
    else:
        cost_per_km = None
        cost_per_mil = None
    avg_dist_between = round(sum(interval_distances) / len(interval_distances), 1) if interval_distances else None

    # Annual spend estimate: prefer trailing 365 days when enough history exists
    est_annual = None
    est_span_days = None
    if len(filtered_dts) >= 2:
        last_dt = filtered_dts[-1][0]
        trailing_cutoff = last_dt - timedelta(days=365)
        trailing = [(dt, spend) for dt, spend in filtered_dts if dt >= trailing_cutoff]
        span_days = max(0, (last_dt - trailing[0][0]).days)
        if span_days >= 14:
            est_span_days = span_days
            trailing_spend = sum(spend for _, spend in trailing)
            if span_days >= 350:
                est_annual = round(trailing_spend, 0)
            else:
                # Exclude the initial anchor fill when extrapolating short windows to reduce overstatement
                post_anchor_spend = sum(spend for _, spend in trailing[1:])
                est_annual = round((post_anchor_spend / span_days) * 365.0, 0)

    monthly_series = [
        {
            "month": m,
            "spend_sek": round(v["spend_sek"], 2),
            "litres": round(v["litres"], 1),
            "distance_km": round(v["distance_km"], 1),
            "fills": int(v["fills"]),
        }
        for m, v in sorted(by_month.items())
    ]

    brand_list = [
        {
            "brand": b,
            "spend_sek": round(v["spend_sek"], 2),
            "litres": round(v["litres"], 1),
            "discount_sek": round(v["discount_sek"], 2),
            "fills": int(v["fills"]),
            "avg_price_sek": round(v["spend_sek"] / v["litres"], 2) if v["litres"] > 0 else None,
        }
        for b, v in sorted(by_brand.items(), key=lambda x: -x[1]["spend_sek"])
    ]

    station_list = [
        {
            "station": s,
            "brand": v["brand"],
            "spend_sek": round(v["spend_sek"], 2),
            "litres": round(v["litres"], 1),
            "discount_sek": round(v["discount_sek"], 2),
            "fills": int(v["fills"]),
            "avg_price_sek": round(v["spend_sek"] / v["litres"], 2) if v["litres"] > 0 else None,
        }
        for s, v in sorted(by_station.items(), key=lambda x: -x[1]["spend_sek"])
    ]

    return {
        "count": len(enriched),
        "has_sample_data": has_sample,
        "has_future_entries": future_count,
        "distance_km": round(measured_distance_km, 1),
        "litres_total": round(total_litres, 1),
        "spend_total_sek": round(total_spend, 2),
        "discount_total_sek": round(total_discount, 2),
        "weighted_avg_price_sek": w_avg_eff,
        "weighted_avg_pump_price_sek": w_avg_pump,
        "avg_consumption_l_per_100km": avg_cons,
        "avg_consumption_l_per_10km": round(avg_cons / 10.0, 2) if avg_cons is not None else None,
        "cost_per_mil_sek": cost_per_mil,
        "cost_per_km_sek": cost_per_km,
        "avg_distance_between_fills_km": avg_dist_between,
        "estimated_annual_spend_sek": est_annual,
        "estimated_annual_spend_span_days": est_span_days,
        "estimated_annual_spend_is_estimate": True,
        "savings_vs_local_avg_sek": round(local_vs_actual_savings, 2) if local_cmp_count > 0 else None,
        "local_benchmark_matches": local_cmp_count,
        "monthly_series": monthly_series,
        "consumption_series": consumption_series,
        "price_comparison_series": price_cmp_series,
        "by_brand": brand_list,
        "by_station": station_list,
        "anomalies": anomalies,
        "entries_enriched": list(reversed(enriched)),
    }
