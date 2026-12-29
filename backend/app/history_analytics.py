"""Pure-Python analytics engine for historical fuel benchmarks, anomalies, events, and seasonality.

Zero external scientific libraries (stdlib math/datetime/json only).
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

EVENTS_PATH = Path(__file__).resolve().parent.parent / "data" / "market_events.json"
WEEKDAYS_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS_SHORT = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

RANGE_TO_DAYS: dict[str, int] = {
    "7d": 7,
    "14d": 14,
    "30d": 30,
    "90d": 90,
    "1y": 365,
    "3y": 365 * 3,
    "5y": 365 * 5,
    "all": 365 * 30,
}


def load_curated_events(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or EVENTS_PATH
    if not p.is_file():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def _stats(xs: list[float]) -> dict[str, float]:
    n = len(xs)
    if n == 0:
        return {"mean": 0.0, "sd": 0.0, "se": 0.0, "ci_lo": 0.0, "ci_hi": 0.0, "p": 1.0}
    m = sum(xs) / n
    if n == 1:
        return {"mean": m, "sd": 0.0, "se": 0.0, "ci_lo": m, "ci_hi": m, "p": 1.0}
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    sd = math.sqrt(var)
    se = sd / math.sqrt(n)
    t = m / se if se > 0 else 0.0
    p = math.erfc(abs(t) / math.sqrt(2.0))
    return {
        "mean": m,
        "sd": sd,
        "se": se,
        "ci_lo": m - 1.96 * se,
        "ci_hi": m + 1.96 * se,
        "p": p,
    }


def _friedman_df6(weeks_matrix: list[list[float]]) -> tuple[float, float]:
    """Friedman test for 7 weekday columns across N complete weeks (chi-square approximation with tie correction)."""
    n = len(weeks_matrix)
    k = 7
    if n < 5:
        return 0.0, 1.0
    ties = 0
    rsums = [0.0] * k
    for row in weeks_matrix:
        indexed = sorted(enumerate(row), key=lambda x: x[1])
        ranks = [0.0] * k
        i = 0
        while i < k:
            j = i
            while j + 1 < k and abs(indexed[j + 1][1] - indexed[i][1]) < 1e-9:
                j += 1
            group_size = j - i + 1
            ties += group_size ** 3 - group_size
            avg_r = (i + j) / 2.0 + 1.0
            for t in range(i, j + 1):
                ranks[indexed[t][0]] = avg_r
            i = j + 1
        for d in range(k):
            rsums[d] += ranks[d]
    chi2 = (12.0 / (n * k * (k + 1))) * sum(rs * rs for rs in rsums) - 3.0 * n * (k + 1)
    correction = 1 - ties / (n * (k ** 3 - k))
    if correction <= 0:
        return 0.0, 1.0
    chi2 = max(0.0, chi2 / correction)
    if n <= 10:
        return round(chi2, 2), 1.0
    x = chi2 / 2.0
    p = math.exp(-x) * (1.0 + x + (x * x) / 2.0)
    return round(chi2, 2), p


def _lookup_prior(dates: list[str], vals: list[float], target_date: str) -> tuple[str, float] | None:
    if not dates:
        return None
    idx = bisect_right(dates, target_date) - 1
    if idx < 0:
        return None
    return dates[idx], vals[idx]


def _macro_delta(
    macro_dates: list[str], macro_vals: list[float], start_d: str, end_d: str
) -> dict[str, Any] | None:
    p0 = _lookup_prior(macro_dates, macro_vals, start_d)
    p1 = _lookup_prior(macro_dates, macro_vals, end_d)
    if not p0 or not p1 or p0[1] <= 0:
        return None
    pct = ((p1[1] - p0[1]) / p0[1]) * 100.0
    return {
        "from_date": p0[0],
        "to_date": p1[0],
        "from_val": round(p0[1], 4),
        "to_val": round(p1[1], 4),
        "pct": round(pct, 2),
    }


def _price_delta_around(
    dates: list[str], vals: list[float], event_date: str, end_date: str | None = None
) -> dict[str, Any] | None:
    if not dates:
        return None
    ed = date.fromisoformat(event_date)
    p_before = _lookup_prior(dates, vals, (ed - timedelta(days=1)).isoformat())
    p_after_target = end_date if end_date else (ed + timedelta(days=14)).isoformat()
    p_after = _lookup_prior(dates, vals, p_after_target)
    if not p_before or not p_after or p_before[1] <= 0:
        return None
    # Use 1-day delta if event sits on a sharp single-day step
    p_on = _lookup_prior(dates, vals, event_date)
    step_1d = None
    if p_on and p_before and p_on[0] == event_date:
        d1 = p_on[1] - p_before[1]
        if abs(d1) >= 0.40:
            step_1d = {
                "from_val": round(p_before[1], 2),
                "to_val": round(p_on[1], 2),
                "delta_sek": round(d1, 2),
                "pct": round((d1 / p_before[1]) * 100.0, 2),
            }
    delta = p_after[1] - p_before[1]
    return {
        "window_from": p_before[0],
        "window_to": p_after[0],
        "from_val": round(p_before[1], 2),
        "to_val": round(p_after[1], 2),
        "delta_sek": round(delta, 2),
        "pct": round((delta / p_before[1]) * 100.0, 2),
        "step_1d": step_1d,
    }


def detect_anomalies(
    points: list[dict[str, Any]],
    *,
    cooldown_days: int = 30,
) -> list[dict[str, Any]]:
    """Multi-window deterministic jump detector (1d, 7d, 30d) with peak clustering."""
    if len(points) < 10:
        return []
    dates = [p["obs_date"] for p in points]
    vals = [float(p["price_sek"]) for p in points]
    raw: list[dict[str, Any]] = []

    windows = (
        ("1d", 1, 0.75, 4.5),
        ("7d", 7, 1.50, 8.5),
        ("30d", 30, 2.50, 14.0),
    )
    for w_lbl, w_steps, abs_thr, pct_thr in windows:
        if len(vals) <= w_steps:
            continue
        for i in range(w_steps, len(vals)):
            prev_p = vals[i - w_steps]
            cur_p = vals[i]
            if prev_p <= 0:
                continue
            diff = cur_p - prev_p
            pct = (diff / prev_p) * 100.0
            if abs(diff) >= abs_thr or abs(pct) >= pct_thr:
                raw.append({
                    "date": dates[i],
                    "from_date": dates[i - w_steps],
                    "window": w_lbl,
                    "from_price": round(prev_p, 2),
                    "to_price": round(cur_p, 2),
                    "delta_sek": round(diff, 2),
                    "delta_pct": round(pct, 2),
                })

    if not raw:
        return []
    raw.sort(key=lambda x: x["date"])
    # Cluster nearby detections across all windows, keeping largest |delta_sek| per cluster
    clusters: list[dict[str, Any]] = []
    for item in raw:
        dt = date.fromisoformat(item["date"])
        if clusters and (dt - date.fromisoformat(clusters[-1]["date"])).days <= cooldown_days:
            if abs(item["delta_sek"]) > abs(clusters[-1]["delta_sek"]):
                clusters[-1] = item
        else:
            clusters.append(item)
    return clusters


def build_annotated_events(
    *,
    fuel_type: str,
    range_key: str,
    since_date: str,
    ref_points: list[dict[str, Any]],
    brent_series: list[dict[str, Any]],
    fx_series: list[dict[str, Any]],
    curated: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Combine curated events with unmatched detected anomalies + macro context."""
    events_src = curated if curated is not None else load_curated_events()
    ref_dates = [p["obs_date"] for p in ref_points]
    ref_vals = [float(p["price_sek"]) for p in ref_points]
    b_dates = [p["obs_date"] for p in brent_series]
    b_vals = [float(p["value"]) for p in brent_series]
    fx_dates = [p["obs_date"] for p in fx_series]
    fx_vals = [float(p["value"]) for p in fx_series]

    latest_date = ref_dates[-1] if ref_dates else None
    anomalies = detect_anomalies(ref_points)

    annotated: list[dict[str, Any]] = []
    matched_anomaly_dates: set[str] = set()

    for ev in events_src:
        if fuel_type not in (ev.get("fuels") or []):
            continue
        ev_date = ev["date"]
        ev_end = ev.get("end_date")
        # Include if event or its shaded band overlaps the visible window
        if ev_date < since_date and (not ev_end or ev_end < since_date):
            continue
        if latest_date and ev_date > latest_date:
            continue

        # Mark any anomaly within ±14 days of event (or inside band) as explained
        ev_dt = date.fromisoformat(ev_date)
        for an in anomalies:
            an_dt = date.fromisoformat(an["date"])
            if abs((an_dt - ev_dt).days) <= 14:
                matched_anomaly_dates.add(an["date"])

        p_move = _price_delta_around(ref_dates, ref_vals, ev_date, ev_end)
        m_start = (ev_dt - timedelta(days=7)).isoformat()
        m_end = ev_end or (ev_dt + timedelta(days=14)).isoformat()
        brent_d = _macro_delta(b_dates, b_vals, m_start, m_end)
        fx_d = _macro_delta(fx_dates, fx_vals, m_start, m_end)

        # Smart density hint based on range
        sev = ev.get("severity", "moderate")
        default_visible = True
        if range_key in ("3y", "5y", "all") and sev != "major":
            default_visible = False

        annotated.append({
            "id": ev["id"],
            "kind": "curated",
            "date": ev_date,
            "end_date": ev_end,
            "category": ev.get("category", "macro_fx"),
            "severity": sev,
            "title": ev["title"],
            "summary": ev["summary"],
            "confidence": ev.get("confidence", "contributing_factor"),
            "drivers": ev.get("drivers") or [],
            "sources": ev.get("sources") or [],
            "price_move": p_move,
            "brent_change": brent_d,
            "usd_sek_change": fx_d,
            "default_visible": default_visible,
        })

    # Add unmatched large anomalies honestly ("no curated note")
    for an in anomalies:
        if an["date"] in matched_anomaly_dates or an["date"] < since_date:
            continue
        an_dt = date.fromisoformat(an["date"])
        brent_d = _macro_delta(b_dates, b_vals, an["from_date"], an["date"])
        fx_d = _macro_delta(fx_dates, fx_vals, an["from_date"], an["date"])
        direction = "surge" if an["delta_sek"] > 0 else "drop"
        annotated.append({
            "id": f"anomaly-{an['date']}",
            "kind": "detected_anomaly",
            "date": an["date"],
            "end_date": None,
            "category": "detected_move",
            "severity": "moderate" if abs(an["delta_sek"]) >= 2.0 else "minor",
            "title": f"Detected {an['window']} {direction} ({an['delta_sek']:+.2f} kr/l)",
            "summary": (
                f"Automated {an['window']} change from {an['from_price']:.2f} to {an['to_price']:.2f} kr/l "
                f"({an['delta_pct']:+.1f}%). No curated explanation attached yet."
            ),
            "confidence": "correlated_unverified",
            "drivers": [],
            "sources": [],
            "price_move": {
                "window_from": an["from_date"],
                "window_to": an["date"],
                "from_val": an["from_price"],
                "to_val": an["to_price"],
                "delta_sek": an["delta_sek"],
                "pct": an["delta_pct"],
                "step_1d": None,
            },
            "brent_change": brent_d,
            "usd_sek_change": fx_d,
            "default_visible": range_key in ("30d", "90d", "1y") or abs(an["delta_sek"]) >= 3.0,
        })

    annotated.sort(key=lambda x: x["date"])
    return {
        "events": annotated,
        "curated_count": sum(1 for e in annotated if e["kind"] == "curated"),
        "anomaly_count": sum(1 for e in annotated if e["kind"] == "detected_anomaly"),
    }


def compute_period_changes(points: list[dict[str, Any]], source_label: str) -> list[dict[str, Any]]:
    if not points:
        return []
    dates = [p["obs_date"] for p in points]
    vals = [float(p["price_sek"]) for p in points]
    latest_date = dates[-1]
    latest_price = vals[-1]
    latest_dt = date.fromisoformat(latest_date)

    specs = (
        ("7d", "7 days", 7),
        ("30d", "30 days", 30),
        ("90d", "90 days", 90),
        ("1y", "1 year", 365),
        ("3y", "3 years", 365 * 3),
        ("5y", "5 years", 365 * 5),
    )
    rows: list[dict[str, Any]] = []
    for key, label, n_days in specs:
        target = (latest_dt - timedelta(days=n_days)).isoformat()
        if dates[0] > (latest_dt - timedelta(days=max(1, n_days - 14))).isoformat():
            continue
        p0 = _lookup_prior(dates, vals, target)
        if not p0 or p0[1] <= 0:
            continue
        span_vals = [v for d, v in zip(dates, vals) if d >= p0[0]]
        delta = latest_price - p0[1]
        pct = (delta / p0[1]) * 100.0
        rows.append({
            "key": key,
            "label": label,
            "source": source_label,
            "from_date": p0[0],
            "to_date": latest_date,
            "from_price": round(p0[1], 2),
            "to_price": round(latest_price, 2),
            "delta_sek": round(delta, 2),
            "delta_pct": round(pct, 2),
            "min_price": round(min(span_vals), 2),
            "max_price": round(max(span_vals), 2),
        })
    return rows


def compute_weekday_stats(
    points: list[dict[str, Any]],
    *,
    source_name: str,
    tank_size_l: float = 60.0,
    period_days: int = 365 * 3,
    exclude_jumps: bool = True,
) -> dict[str, Any]:
    """Complete Mon-Sun week-normalized weekday statistics + Friedman test + honest impact badge."""
    if not points:
        return {"available": False, "source": source_name, "weeks_n": 0, "days": []}

    latest_dt = date.fromisoformat(points[-1]["obs_date"])
    cutoff = (latest_dt - timedelta(days=period_days)).isoformat() if period_days < 365 * 25 else points[0]["obs_date"]

    series = {p["obs_date"]: float(p["price_sek"]) for p in points if p["obs_date"] >= cutoff}
    weeks: dict[tuple[int, int], dict[int, float]] = defaultdict(dict)
    for ds, v in series.items():
        d = date.fromisoformat(ds)
        weeks[d.isocalendar()[:2]][d.weekday()] = v

    sorted_ds = sorted(series)
    obs_on_wd = [0] * 7
    chg_on_wd = [0] * 7
    for i in range(1, len(sorted_ds)):
        d_prev, d_cur = date.fromisoformat(sorted_ds[i - 1]), date.fromisoformat(sorted_ds[i])
        if (d_cur - d_prev).days == 1:
            wd = d_cur.weekday()
            obs_on_wd[wd] += 1
            if abs(series[sorted_ds[i]] - series[sorted_ds[i - 1]]) >= 0.005:
                chg_on_wd[wd] += 1

    complete: list[list[float]] = []
    by_wd: list[list[float]] = [[] for _ in range(7)]
    below_cnt = [0] * 7
    for _, mp in sorted(weeks.items()):
        if len(mp) != 7:
            continue
        vals = [mp[d] for d in range(7)]
        if exclude_jumps and (max(vals) - min(vals)) > 1.50:
            continue
        wavg = sum(vals) / 7.0
        complete.append(vals)
        for d in range(7):
            dev = vals[d] - wavg
            by_wd[d].append(dev)
            if dev < -0.001:
                below_cnt[d] += 1

    n_weeks = len(complete)
    if n_weeks < 5:
        return {
            "available": False,
            "source": source_name,
            "weeks_n": n_weeks,
            "days": [],
            "reason": f"Need at least 5 complete weeks (have {n_weeks}).",
        }

    chi2, p_fr = _friedman_df6(complete)
    day_rows: list[dict[str, Any]] = []
    for d in range(7):
        st = _stats(by_wd[d])
        chg_pct = (100.0 * chg_on_wd[d] / obs_on_wd[d]) if obs_on_wd[d] else 0.0
        day_rows.append({
            "weekday": d,
            "short": WEEKDAYS_SHORT[d],
            "label": WEEKDAYS_FULL[d],
            "dev_sek": round(st["mean"], 4),
            "ci_lo": round(st["ci_lo"], 4),
            "ci_hi": round(st["ci_hi"], 4),
            "p_value": round(st["p"], 4),
            "tank_sek": round(st["mean"] * tank_size_l, 2),
            "prob_below_avg_pct": round(100.0 * below_cnt[d] / n_weeks, 1),
            "pct_days_changed": round(chg_pct, 1),
            "weekend_frozen": d in (5, 6) and chg_pct < 2.0 and source_name == "okq8_b2b",
        })

    ranked = sorted(day_rows, key=lambda x: x["dev_sek"])
    for idx, r in enumerate(ranked, 1):
        r["rank"] = idx

    spread = ranked[-1]["dev_sek"] - ranked[0]["dev_sek"]
    spread_tank = round(spread * tank_size_l, 2)
    if spread < 0.10:
        impact = "weak"
    elif spread < 0.25:
        impact = "moderate"
    else:
        impact = "meaningful"

    return {
        "available": True,
        "source": source_name,
        "weeks_n": n_weeks,
        "from_date": sorted_ds[0],
        "to_date": sorted_ds[-1],
        "tank_size_l": tank_size_l,
        "friedman_chi2": chi2,
        "friedman_p": round(p_fr, 4) if n_weeks > 10 else None,
        "significant": p_fr < 0.05,
        "max_spread_sek": round(spread, 4),
        "max_spread_tank_sek": spread_tank,
        "practical_impact": impact,
        "cheapest": ranked[0],
        "priciest": ranked[-1],
        "days": day_rows,  # Mon..Sun order for chart
        "note": (
            f"Weak practical impact (~{spread_tank:.2f} SEK per {tank_size_l:.0f} L tank). "
            "Station choice & discounts typically save 10–40× more."
            if impact == "weak"
            else f"Observed weekday spread is {spread:.3f} kr/l (~{spread_tank:.2f} SEK per {tank_size_l:.0f} L tank)."
        ),
    }


def compute_monthly_seasonality(
    points: list[dict[str, Any]],
    *,
    source_name: str,
) -> dict[str, Any]:
    """Monthly % deviation vs. each calendar year's mean (complete years only) + trend-neutral Jun vs Jan test."""
    if not points:
        return {"available": False, "source": source_name, "months": []}

    by_yr: dict[str, list[tuple[int, float]]] = defaultdict(list)
    by_ym: dict[tuple[str, int], list[float]] = defaultdict(list)
    for p in points:
        yr = p["obs_date"][:4]
        mo = int(p["obs_date"][5:7])
        by_yr[yr].append((mo, float(p["price_sek"])))
        by_ym[(yr, mo)].append(float(p["price_sek"]))

    complete_years = sorted(yr for yr, pts in by_yr.items() if len({m for m, _ in pts}) == 12)
    if len(complete_years) < 3:
        return {"available": False, "source": source_name, "months": [], "years_n": len(complete_years)}

    by_mo_pct: dict[int, list[float]] = defaultdict(list)
    for yr in complete_years:
        pts = by_yr[yr]
        yr_mean = sum(v for _, v in pts) / len(pts)
        if yr_mean <= 0:
            continue
        for mo in range(1, 13):
            mvals = by_ym.get((yr, mo))
            if mvals:
                mm = sum(mvals) / len(mvals)
                by_mo_pct[mo].append(((mm - yr_mean) / yr_mean) * 100.0)

    months = []
    for mo in range(1, 13):
        st = _stats(by_mo_pct[mo])
        months.append({
            "month": mo,
            "label": MONTHS_SHORT[mo],
            "dev_pct": round(st["mean"], 2),
            "ci_lo": round(st["ci_lo"], 2),
            "ci_hi": round(st["ci_hi"], 2),
            "years_n": len(by_mo_pct[mo]),
        })

    # Trend-neutral paired test: Jun_t vs avg(Jan_t, Jan_{t+1})
    jun_vs_jan: list[float] = []
    for yr in complete_years:
        yn = str(int(yr) + 1)
        if (yr, 6) in by_ym and (yr, 1) in by_ym and (yn, 1) in by_ym:
            j = sum(by_ym[(yr, 6)]) / len(by_ym[(yr, 6)])
            j1 = sum(by_ym[(yr, 1)]) / len(by_ym[(yr, 1)])
            j2 = sum(by_ym[(yn, 1)]) / len(by_ym[(yn, 1)])
            jun_vs_jan.append(j - 0.5 * (j1 + j2))

    summer_test = None
    if len(jun_vs_jan) >= 4:
        st = _stats(jun_vs_jan)
        pos = sum(1 for x in jun_vs_jan if x > 0)
        summer_test = {
            "diff_sek": round(st["mean"], 3),
            "p_value": round(st["p"], 4),
            "years_higher": pos,
            "years_total": len(jun_vs_jan),
            "significant": st["p"] < 0.05,
        }

    peak_mo = max(months, key=lambda x: x["dev_pct"])
    trough_mo = min(months, key=lambda x: x["dev_pct"])
    return {
        "available": True,
        "source": source_name,
        "from_year": int(complete_years[0]),
        "to_year": int(complete_years[-1]),
        "years_n": len(complete_years),
        "peak_month": peak_mo,
        "trough_month": trough_mo,
        "summer_vs_winter_test": summer_test,
        "months": months,
    }
