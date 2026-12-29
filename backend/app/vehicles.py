"""Vehicle catalog loader, validator, personalized fuel cost & detour math.

Primary bundled dataset: cardata.wiki (CC BY 4.0) — stored locally in
backend/data/vehicles_catalog.csv.gz for fast offline, zero-API-key lookups.
No external dependencies beyond Python stdlib + project httpx/net helpers.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .net import validate_outbound_url

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CATALOG_CSV_GZ = DATA_DIR / "vehicles_catalog.csv.gz"
CATALOG_META_JSON = DATA_DIR / "vehicles_catalog_meta.json"

APPROVED_VEHICLE_HOSTS = {"cardata.wiki"}
CARDATA_DOWNLOAD_BASE = "https://cardata.wiki/api/download/make"

SWEDISH_RELEVANT_MAKES = [
    "volvo", "volkswagen", "toyota", "skoda", "kia", "hyundai", "bmw", "audi",
    "mercedes-benz", "ford", "peugeot", "renault", "citroen", "opel", "nissan",
    "mazda", "honda", "suzuki", "subaru", "mitsubishi", "dacia", "seat", "cupra",
    "mini", "fiat", "alfa-romeo", "jeep", "land-rover", "lexus", "porsche",
    "tesla", "mg", "byd", "polestar", "ds-automobiles", "isuzu", "ssangyong",
    "smart", "jaguar", "saab", "chevrolet", "dodge", "nio", "xpeng", "maxus",
]

MAKE_DISPLAY_OVERRIDES = {
    "bmw": "BMW", "mg": "MG", "byd": "BYD", "nio": "NIO", "ds-automobiles": "DS",
    "mercedes-benz": "Mercedes-Benz", "alfa-romeo": "Alfa Romeo", "land-rover": "Land Rover",
    "volkswagen": "Volkswagen", "skoda": "Škoda", "citroen": "Citroën", "mini": "MINI",
    "jeep": "Jeep", "saab": "Saab", "xpeng": "XPeng", "ssangyong": "SsangYong",
}

CATALOG_COLUMNS = [
    "make_slug", "make", "model", "variant", "year_from", "year_to",
    "body_type", "fuel_type", "displacement_cc", "cylinders", "power_kw",
    "power_hp", "torque_nm", "transmission", "gears", "drivetrain",
    "tank_litres", "cons_combined_l100", "cons_urban_l100", "cons_extra_urban_l100",
    "cons_cycle", "co2_g_km", "emissions_standard", "battery_kwh",
    "electric_range_km", "weight_kg", "boot_litres",
]

FUEL_TYPE_LABELS: dict[str, str] = {
    "petrol": "Petrol",
    "diesel": "Diesel",
    "hybrid_petrol": "Petrol Hybrid",
    "hybrid_diesel": "Diesel Hybrid",
    "phev_petrol": "Plug-in Hybrid (Petrol)",
    "phev_diesel": "Plug-in Hybrid (Diesel)",
    "e85": "E85 / Flexifuel",
    "biogas": "Biogas / CNG",
    "lpg": "LPG",
    "electric": "Electric (BEV)",
    "unknown": "Unknown",
}

# Maps vehicle powertrain fuel_type to TankKoll tracker fuel key
VEHICLE_TO_TRACKER_FUEL: dict[str, str] = {
    "petrol": "bensin_95",
    "hybrid_petrol": "bensin_95",
    "phev_petrol": "bensin_95",
    "diesel": "diesel",
    "hybrid_diesel": "diesel",
    "phev_diesel": "diesel",
    "e85": "e85",
    "biogas": "biogas",
}

SUPPORTED_GRADES: dict[str, list[str]] = {
    "petrol": ["95 / E10", "98"],
    "hybrid_petrol": ["95 / E10", "98"],
    "phev_petrol": ["95 / E10", "98", "Electricity"],
    "diesel": ["Diesel", "HVO100*"],
    "hybrid_diesel": ["Diesel", "HVO100*"],
    "phev_diesel": ["Diesel", "HVO100*", "Electricity"],
    "e85": ["E85", "95 / E10"],
    "biogas": ["Biogas / CNG", "95 / E10"],
    "electric": ["Electricity"],
}

CYCLE_LABELS: dict[str, str] = {
    "wltp_inferred": "WLTP (inferred)",
    "nedc_inferred": "NEDC (inferred)",
    "wltp": "WLTP",
    "nedc": "NEDC",
    "unspecified": "Official (cycle unspecified)",
}


def tracker_fuel_for_vehicle(fuel_type: str | None) -> str:
    return VEHICLE_TO_TRACKER_FUEL.get((fuel_type or "").lower(), "bensin_95")


def supported_fuels_for_type(fuel_type: str | None) -> list[str]:
    return list(SUPPORTED_GRADES.get((fuel_type or "").lower(), []))


def _bounded_num(v: Any, lo: float, hi: float) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", ".")
    if not s:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    if not (lo <= x <= hi):
        return None
    return x


def _bounded_int(v: Any, lo: int, hi: int) -> int | None:
    x = _bounded_num(v, float(lo), float(hi))
    return int(round(x)) if x is not None else None


def normalize_fuel_type(raw: str | None, variant: str = "") -> str:
    r = (raw or "").strip().upper()
    v = (variant or "").lower()
    if r == "ELECTRIC":
        return "electric"
    if r == "PLUG_IN_HYBRID":
        return "phev_diesel" if ("diesel" in v or "cdi" in v or "tdi" in v) else "phev_petrol"
    if r == "HYBRID_DIESEL":
        return "hybrid_diesel"
    if r == "HYBRID_PETROL":
        return "hybrid_petrol"
    if r == "DIESEL":
        return "diesel"
    if r in ("PETROL", "GASOLINE"):
        if "e85" in v or "flexifuel" in v or "biopower" in v:
            return "e85"
        return "petrol"
    if "lpg" in r.lower() or "lpg" in v:
        return "lpg"
    if "cng" in r.lower() or "bifuel" in v or "tgi" in v or "bi-fuel" in v:
        return "biogas"
    if "flexifuel" in v or "biopower" in v or "e85" in v:
        return "e85"
    if "phev" in v or "plug-in" in v:
        return "phev_petrol"
    if any(k in v for k in ("tdi", "dci", "hdi", "cdti", "crdi", "bluehdi", "multijet", "d2", "d3", "d4", "d5", "b4d", "220d", "320d")):
        return "diesel"
    return "unknown"


def infer_cons_cycle(emissions_standard: str | None, year_from: int | None) -> str:
    es = (emissions_standard or "").strip().lower()
    if "wltp" in es or "6d" in es or "6 ea" in es or "6e" in es:
        return "wltp_inferred"
    if es in ("euro 4", "euro 5", "euro 5a", "euro 5b", "euro 6", "euro 6b", "euro 6c"):
        return "nedc_inferred"
    if year_from and year_from >= 2021:
        return "wltp_inferred"
    if year_from and year_from <= 2017:
        return "nedc_inferred"
    return "unspecified"


def _make_display(slug: str, raw_make: str | None) -> str:
    if slug in MAKE_DISPLAY_OVERRIDES:
        return MAKE_DISPLAY_OVERRIDES[slug]
    rm = (raw_make or "").strip()
    if rm.isupper() and len(rm) > 4:
        return rm.title()
    return rm or slug.title()


def normalize_cardata_row(slug: str, row: dict[str, Any], *, drop_stats: dict[str, int] | None = None) -> dict[str, Any] | None:
    """Validate and normalize one CSV row from cardata.wiki. Never invent missing specs."""
    model = re.sub(r"\s+", " ", (row.get("model") or "").strip())
    variant = re.sub(r"\s+", " ", (row.get("variant") or "").strip())
    if not model or not variant:
        return None
    yf = _bounded_int(row.get("yearFrom"), 1950, 2030)
    yt = _bounded_int(row.get("yearTo"), 1950, 2030)
    if yf is None:
        return None
    if yt is not None and yt < yf:
        yt = None

    def _spec_float(field: str, lo: float, hi: float, stat_key: str) -> float | None:
        raw = (row.get(field) or "").strip()
        val = _bounded_num(raw, lo, hi)
        if raw and val is None and drop_stats is not None:
            drop_stats[stat_key] = drop_stats.get(stat_key, 0) + 1
        return val

    tank = _spec_float("fuelTankLitres", 20.0, 150.0, "tank")
    comb = _spec_float("fuelEconomyCombinedL100", 0.5, 30.0, "comb")
    urb = _spec_float("fuelEconomyUrbanL100", 0.5, 40.0, "urban")
    ext = _spec_float("fuelEconomyExtraUrbanL100", 0.5, 30.0, "extra")
    co2 = _spec_float("co2Gkm", 0.0, 700.0, "co2")

    bat = _bounded_num(row.get("batteryKwh"), 1.0, 250.0)
    erng = _bounded_int(row.get("electricRangeKm"), 5, 1500)
    if tank is None and comb is None and co2 is None and erng is None:
        return None

    disp = _bounded_int(row.get("engineDisplacement"), 100, 10000)
    pkw = _bounded_int(row.get("enginePowerKw"), 10, 1500)
    php = _bounded_int(row.get("enginePowerBhp"), 15, 2000)
    if pkw is not None and php is None:
        php = int(round(pkw * 1.34102))
    if php is not None and pkw is None:
        pkw = int(round(php / 1.34102))

    es = (row.get("emissionsStandard") or "").strip()
    cycle = infer_cons_cycle(es, yf) if comb is not None else ""
    fuel = normalize_fuel_type(row.get("engineFuelType"), variant)

    return {
        "make_slug": slug,
        "make": _make_display(slug, row.get("make")),
        "model": model,
        "variant": variant,
        "year_from": yf,
        "year_to": yt,
        "body_type": (row.get("bodyType") or "").strip(),
        "fuel_type": fuel,
        "displacement_cc": disp,
        "cylinders": _bounded_int(row.get("engineCylinders"), 1, 16),
        "power_kw": pkw,
        "power_hp": php,
        "torque_nm": _bounded_int(row.get("engineTorqueNm"), 20, 2500),
        "transmission": (row.get("gearboxType") or "").strip().title(),
        "gears": _bounded_int(row.get("gears"), 1, 12),
        "drivetrain": (row.get("drivetrain") or "").strip().upper(),
        "tank_litres": round(tank, 1) if tank is not None else None,
        "cons_combined_l100": round(comb, 2) if comb is not None else None,
        "cons_urban_l100": round(urb, 2) if urb is not None else None,
        "cons_extra_urban_l100": round(ext, 2) if ext is not None else None,
        "cons_cycle": cycle,
        "co2_g_km": int(round(co2)) if co2 is not None else None,
        "emissions_standard": es,
        "battery_kwh": round(bat, 1) if bat is not None else None,
        "electric_range_km": erng,
        "weight_kg": _bounded_int(row.get("weightKg"), 400, 5000),
        "boot_litres": _bounded_int(row.get("bootLitres"), 30, 3000),
    }


def _to_int_or_none(v: Any) -> int | None:
    if v is None or str(v).strip() == "":
        return None
    try:
        return int(float(str(v).strip()))
    except ValueError:
        return None


def _to_float_or_none(v: Any) -> float | None:
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def get_catalog_meta(meta_path: Path | None = None) -> dict[str, Any]:
    path = meta_path or CATALOG_META_JSON
    if not path.is_file():
        return {
            "source": "cardata.wiki",
            "license": "CC BY 4.0",
            "attribution": "Data sourced from cardata.wiki, available under CC BY 4.0.",
            "version": None,
            "kept_rows": 0,
        }
    return json.loads(path.read_text(encoding="utf-8"))


def load_catalog_rows(csv_gz_path: Path | None = None) -> list[dict[str, Any]]:
    path = csv_gz_path or CATALOG_CSV_GZ
    if not path.is_file():
        return []
    int_fields = {
        "year_from", "year_to", "displacement_cc", "cylinders", "power_kw",
        "power_hp", "torque_nm", "gears", "co2_g_km", "electric_range_km",
        "weight_kg", "boot_litres",
    }
    float_fields = {
        "tank_litres", "cons_combined_l100", "cons_urban_l100",
        "cons_extra_urban_l100", "battery_kwh",
    }
    out: list[dict[str, Any]] = []
    with gzip.open(path, "rt", encoding="utf-8") as gz:
        for row in csv.DictReader(gz):
            rec: dict[str, Any] = {}
            for k in CATALOG_COLUMNS:
                raw = row.get(k)
                if k in int_fields:
                    rec[k] = _to_int_or_none(raw)
                elif k in float_fields:
                    rec[k] = _to_float_or_none(raw)
                else:
                    rec[k] = (raw or "").strip()
            out.append(rec)
    return out


async def fetch_and_write_cardata_catalog(
    makes: list[str] | None = None,
    *,
    out_csv_gz: Path | None = None,
    out_meta: Path | None = None,
) -> dict[str, Any]:
    """Download curated makes from cardata.wiki, validate, dedup, and write local catalog."""
    target_makes = makes or SWEDISH_RELEVANT_MAKES
    csv_path = out_csv_gz or CATALOG_CSV_GZ
    meta_path = out_meta or CATALOG_META_JSON
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    kept: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    raw_total = 0
    dropped_dups = 0
    dropped_empty = 0
    drop_stats = {"tank": 0, "comb": 0, "urban": 0, "extra": 0, "co2": 0}
    make_counts: dict[str, int] = {}

    headers = {"User-Agent": "TankKoll/1.1 (self-hosted fuel price tracker)"}
    async with httpx.AsyncClient(timeout=25.0, headers=headers) as client:
        for slug in target_makes:
            url = validate_outbound_url(
                f"{CARDATA_DOWNLOAD_BASE}/{slug}",
                require_https=True,
                allow_hosts=APPROVED_VEHICLE_HOSTS,
                resolve_dns=True,
            )
            resp = await client.get(url, follow_redirects=False)
            if resp.status_code != 200:
                continue
            rows = list(csv.DictReader(io.StringIO(resp.text)))
            raw_total += len(rows)
            cnt = 0
            for raw in rows:
                norm = normalize_cardata_row(slug, raw, drop_stats=drop_stats)
                if norm is None:
                    dropped_empty += 1
                    continue
                dkey = (slug, norm["model"].lower(), norm["variant"].lower(), norm["year_from"], norm["year_to"])
                if dkey in seen:
                    dropped_dups += 1
                    continue
                seen.add(dkey)
                kept.append(norm)
                cnt += 1
            make_counts[slug] = cnt

    kept.sort(key=lambda r: (r["make"].lower(), r["model"].lower(), -(r["year_from"] or 0), r["variant"].lower()))

    with gzip.open(csv_path, "wt", encoding="utf-8", newline="") as gz:
        w = csv.DictWriter(gz, fieldnames=CATALOG_COLUMNS)
        w.writeheader()
        for r in kept:
            w.writerow({k: ("" if r[k] is None else r[k]) for k in CATALOG_COLUMNS})

    meta = {
        "source": "cardata.wiki",
        "source_url": "https://cardata.wiki",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "attribution": "Data sourced from cardata.wiki, available under CC BY 4.0.",
        "version": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "makes_requested": len(target_makes),
        "makes_included": sum(1 for v in make_counts.values() if v > 0),
        "raw_rows": raw_total,
        "kept_rows": len(kept),
        "dropped_duplicates": dropped_dups,
        "dropped_no_useful_specs": dropped_empty,
        "dropped_outliers": drop_stats,
        "with_tank": sum(1 for r in kept if r["tank_litres"] is not None),
        "with_combined": sum(1 for r in kept if r["cons_combined_l100"] is not None),
        "with_urban": sum(1 for r in kept if r["cons_urban_l100"] is not None),
        "with_extra_urban": sum(1 for r in kept if r["cons_extra_urban_l100"] is not None),
        "with_co2": sum(1 for r in kept if r["co2_g_km"] is not None),
        "file_size_bytes": csv_path.stat().st_size,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def resolve_effective_consumption(vehicle: dict[str, Any], fuel_log_avg_l100: float | None = None) -> tuple[float | None, str]:
    """Return (L/100km, source_label) honoring explicit priority: real > user > official."""
    if vehicle.get("cons_real_l100"):
        return float(vehicle["cons_real_l100"]), vehicle.get("cons_real_source") or "user_real"
    if vehicle.get("cons_combined_l100"):
        src = vehicle.get("cons_combined_source") or "official"
        return float(vehicle["cons_combined_l100"]), src
    if fuel_log_avg_l100:
        return float(fuel_log_avg_l100), "fuel_log"
    return None, "missing"


def compute_vehicle_metrics(
    *,
    tank_litres: float | None,
    cons_l_per_100km: float | None,
    fuel_price_sek: float | None,
    annual_distance_km: float = 15000.0,
    current_fuel_level_pct: float = 20.0,
    desired_fill_l: float | None = None,
    local_avg_sek: float | None = None,
    local_cheapest_sek: float | None = None,
    national_avg_sek: float | None = None,
    weekday_spread_sek: float | None = None,
    weekday_practical: bool = False,
) -> dict[str, Any]:
    """Deterministic personalized fuel cost calculations (Swedish units: SEK, L, km, mil)."""
    cons = float(cons_l_per_100km) if cons_l_per_100km and cons_l_per_100km > 0 else None
    tank = float(tank_litres) if tank_litres and tank_litres > 0 else None
    price = float(fuel_price_sek) if fuel_price_sek and fuel_price_sek > 0 else None
    dist = max(0.0, float(annual_distance_km or 0.0))
    level = min(99.0, max(0.0, float(current_fuel_level_pct or 0.0)))

    fill_l = float(desired_fill_l) if desired_fill_l and desired_fill_l > 0 else (
        round(tank * (1.0 - level / 100.0), 1) if tank else None
    )
    annual_litres = round(dist * (cons / 100.0), 1) if cons else None
    annual_cost = round(annual_litres * price, 0) if (annual_litres is not None and price is not None) else None
    monthly_cost = round(annual_cost / 12.0, 0) if annual_cost is not None else None
    full_tank_cost = round(tank * price, 2) if (tank is not None and price is not None) else None
    desired_fill_cost = round(fill_l * price, 2) if (fill_l is not None and price is not None) else None
    cost_per_mil = round((cons / 10.0) * price, 2) if (cons is not None and price is not None) else None
    cons_l_per_mil = round(cons / 10.0, 2) if cons is not None else None
    est_range_km = round((tank / cons) * 100.0, 0) if (tank is not None and cons is not None) else None
    savings_per_1kr = round(annual_litres, 0) if annual_litres is not None else None

    comparisons: dict[str, Any] = {}
    if fill_l and local_cheapest_sek:
        if local_avg_sek:
            comparisons["fill_vs_local_avg_sek"] = round((local_avg_sek - local_cheapest_sek) * fill_l, 2)
            comparisons["annual_vs_local_avg_sek"] = round((local_avg_sek - local_cheapest_sek) * (annual_litres or 0.0), 0) if annual_litres else None
        if national_avg_sek:
            comparisons["fill_vs_national_avg_sek"] = round((national_avg_sek - local_cheapest_sek) * fill_l, 2)
            comparisons["annual_vs_national_avg_sek"] = round((national_avg_sek - local_cheapest_sek) * (annual_litres or 0.0), 0) if annual_litres else None
        comparisons["cheapest_fill_cost_sek"] = round(local_cheapest_sek * fill_l, 2)

    weekday_est = None
    if weekday_spread_sek is not None and weekday_spread_sek > 0 and annual_litres:
        weekday_est = {
            "spread_sek_per_l": round(weekday_spread_sek, 3),
            "fill_saving_sek": round(weekday_spread_sek * (fill_l or 0.0), 2) if fill_l else None,
            "annual_saving_sek": round(weekday_spread_sek * annual_litres, 0),
            "practical": bool(weekday_practical),
        }

    return {
        "tank_litres": tank,
        "cons_l_per_100km": cons,
        "cons_l_per_mil": cons_l_per_mil,
        "fuel_price_sek": price,
        "annual_distance_km": dist,
        "current_fuel_level_pct": level,
        "fill_litres": fill_l,
        "full_tank_cost_sek": full_tank_cost,
        "desired_fill_cost_sek": desired_fill_cost,
        "cost_per_mil_sek": cost_per_mil,
        "est_range_km": est_range_km,
        "annual_litres": annual_litres,
        "monthly_cost_sek": monthly_cost,
        "annual_cost_sek": annual_cost,
        "annual_savings_per_1kr_sek": savings_per_1kr,
        "comparisons": comparisons,
        "weekday_timing": weekday_est,
    }


def compute_detour_check(
    *,
    baseline_price_sek: float,
    target_price_sek: float,
    fill_litres: float,
    cons_l_per_100km: float,
    extra_one_way_km: float,
    total_one_way_km: float | None = None,
    baseline_one_way_km: float | None = None,
) -> dict[str, Any]:
    """Calculate whether an extra detour for cheaper fuel is net financially worthwhile.

    Explicitly separates *additional round-trip detour km* from *total distance*.
    """
    extra_1w = max(0.0, float(extra_one_way_km))
    extra_rt_km = round(extra_1w * 2.0, 2)
    fill_l = max(0.0, float(fill_litres))
    cons = max(0.1, float(cons_l_per_100km))

    price_diff = round(float(baseline_price_sek) - float(target_price_sek), 3)
    gross_saving = round(price_diff * fill_l, 2)
    detour_litres = round(extra_rt_km * (cons / 100.0), 3)
    # Fuel burned on the detour is valued at the target station's price (where you refill)
    detour_cost = round(detour_litres * float(target_price_sek), 2)
    net_saving = round(gross_saving - detour_cost, 2)

    cost_per_rt_km = (cons / 100.0) * float(target_price_sek)
    breakeven_rt_km = round(gross_saving / cost_per_rt_km, 1) if (gross_saving > 0 and cost_per_rt_km > 0) else 0.0
    breakeven_one_way_km = round(breakeven_rt_km / 2.0, 1)

    if gross_saving <= 0:
        verdict = "more_expensive"
    elif net_saving > 1.0:
        verdict = "worth_it"
    elif net_saving >= -1.0:
        verdict = "break_even"
    else:
        verdict = "not_worth_it"

    return {
        "baseline_price_sek": round(float(baseline_price_sek), 2),
        "target_price_sek": round(float(target_price_sek), 2),
        "price_diff_sek_per_l": price_diff,
        "fill_litres": round(fill_l, 1),
        "cons_l_per_100km": round(cons, 2),
        "total_one_way_km": round(float(total_one_way_km), 2) if total_one_way_km is not None else None,
        "baseline_one_way_km": round(float(baseline_one_way_km), 2) if baseline_one_way_km is not None else None,
        "extra_one_way_km": round(extra_1w, 2),
        "extra_round_trip_km": extra_rt_km,
        "detour_litres": detour_litres,
        "detour_fuel_cost_sek": detour_cost,
        "gross_saving_sek": gross_saving,
        "net_saving_sek": net_saving,
        "breakeven_extra_round_trip_km": breakeven_rt_km,
        "breakeven_extra_one_way_km": breakeven_one_way_km,
        "verdict": verdict,
    }
