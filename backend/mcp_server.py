"""MCP server for TankKoll Halmstad — concise, low-token tools for Hermes & AI agents."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
from mcp.server.fastmcp import FastMCP

API_BASE = os.environ.get("FUEL_API_URL", "http://127.0.0.1:8792").rstrip("/")
ADMIN_TOKEN = os.environ.get("FUEL_ADMIN_TOKEN", "").strip()
STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")
VALID_FUELS = {"bensin_95", "bensin_98", "diesel", "e85", "hvo100", "diesel_plus", "biogas", "adblue"}
VALID_PERIODS = {"all", "month", "year", "custom"}

mcp = FastMCP("tankkoll-halmstad")


def _compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _auth_headers() -> dict[str, str]:
    return {"X-TankKoll-Token": ADMIN_TOKEN} if ADMIN_TOKEN else {}


async def _api_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[bool, Any]:
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.request(
                method,
                f"{API_BASE}{path}",
                params=clean_params,
                json=json_body,
                headers=_auth_headers(),
            )
            r.raise_for_status()
            return True, r.json()
    except httpx.HTTPStatusError as exc:
        detail = f"HTTP {exc.response.status_code}"
        try:
            j = exc.response.json()
            detail = str(j.get("detail") or j.get("message") or detail)[:200]
        except Exception:
            pass
        return False, {"error": detail, "status": exc.response.status_code}
    except httpx.TimeoutException:
        return False, {"error": "request_timeout", "status": 504}
    except httpx.RequestError as exc:
        return False, {"error": f"connection_error: {type(exc).__name__}"}


@mcp.tool()
async def get_cheapest_fuel(
    fuel: str = "bensin_95",
    limit: int = 5,
    max_distance_km: Optional[float] = None,
) -> str:
    """Return cheapest stations near Frösakull/Halmstad for bensin_95, bensin_98, diesel, e85, or hvo100."""
    if fuel not in VALID_FUELS:
        return _compact({"error": f"invalid_fuel: {fuel}", "allowed": sorted(VALID_FUELS)})
    if max_distance_km is not None and not (0.1 <= max_distance_km <= 100):
        return _compact({"error": "max_distance_km must be between 0.1 and 100"})
    ok, data = await _api_request(
        "GET",
        "/api/stations",
        params={"fuel": fuel, "only_with_price": True, "sort": "price", "max_distance_km": max_distance_km},
    )
    if not ok:
        return _compact(data)
    items = [
        {
            "id": s["id"],
            "name": s["name"],
            "brand": s["brand"],
            "price_sek": s["selected_price"]["price_sek"],
            "effective_sek": (s.get("discount") or {}).get("effective_price_sek", s["selected_price"]["price_sek"]),
            "km": s["distance_km"],
            "src": s["selected_price"]["provider"],
            "kind": s["selected_price"]["price_kind"],
            "fresh": s["selected_price"]["freshness"],
        }
        for s in data.get("stations", [])[: max(1, min(int(limit), 15))]
    ]
    return _compact({"fuel": fuel, "stations": items})


@mcp.tool()
async def get_station_prices(station_id: str) -> str:
    """Get all current fuel prices, freshness, and source attribution for one station ID."""
    sid = (station_id or "").strip()
    if not sid or "/" in sid or len(sid) > 120:
        return _compact({"error": "invalid_station_id"})
    ok, s = await _api_request("GET", f"/api/stations/{sid}", params={"include_history": "false"})
    if not ok:
        return _compact(s)
    prices = {
        k: {
            "sek": v["price_sek"],
            "src": v["provider"],
            "kind": v["price_kind"],
            "fresh": v["freshness"],
            "suspect": bool(v.get("is_suspect")),
        }
        for k, v in (s.get("prices") or {}).items()
    }
    return _compact({"id": s["id"], "name": s["name"], "brand": s["brand"], "km": s["distance_km"], "prices": prices})


@mcp.tool()
async def compare_stations(station_ids: str, fuel: str = "bensin_95") -> str:
    """Compare comma-separated station IDs for a given fuel type (max 20)."""
    if fuel not in VALID_FUELS:
        return _compact({"error": f"invalid_fuel: {fuel}"})
    ids = [x.strip() for x in (station_ids or "").split(",") if x.strip()][:20]
    if not ids:
        return _compact({"error": "provide at least one station_id"})
    ok, data = await _api_request("GET", "/api/compare", params={"ids": ",".join(ids), "fuel": fuel})
    if not ok:
        return _compact(data)
    items = [
        {
            "id": s["id"],
            "name": s["name"],
            "km": s["distance_km"],
            "sek": s["selected_price"]["price_sek"] if s.get("selected_price") else None,
            "effective_sek": (s.get("discount") or {}).get("effective_price_sek"),
            "net_cost": s.get("total_refuel_cost_sek"),
        }
        for s in data.get("stations", [])
    ]
    return _compact({"fuel": fuel, "stations": items, "unmatched_ids": data.get("unmatched_ids", [])})


@mcp.tool()
async def get_price_history(fuel: str = "bensin_95", days: int = 14, station_id: Optional[str] = None) -> str:
    """Get permitted historical price trend."""
    if fuel not in VALID_FUELS:
        return _compact({"error": f"invalid_fuel: {fuel}"})
    bounded_days = max(1, min(int(days), 365))
    ok, data = await _api_request("GET", "/api/history", params={"fuel": fuel, "days": bounded_days, "station_id": station_id})
    if not ok:
        return _compact(data)
    full_series = data.get("series", [])
    return _compact({
        "fuel": data["fuel_type"],
        "samples": data["sample_count"],
        "days": data["unique_days"],
        "cheapest_day": data.get("cheapest_day"),
        "truncated": len(full_series) > 20,
        "series": full_series[-20:],
    })


@mcp.tool()
async def calculate_refuelling_savings(
    fuel: str = "bensin_95",
    tank_size_l: Optional[float] = None,
    consumption_l_per_100km: Optional[float] = None,
) -> str:
    """Calculate net refuelling savings accounting for extra round-trip driving distance."""
    if fuel not in VALID_FUELS:
        return _compact({"error": f"invalid_fuel: {fuel}"})
    ok, data = await _api_request(
        "GET",
        "/api/savings",
        params={"fuel": fuel, "tank_size_l": tank_size_l, "consumption_l_per_100km": consumption_l_per_100km},
    )
    if not ok:
        return _compact(data)
    return _compact({
        "fuel": data["fuel"],
        "tank_l": data["tank_size_l"],
        "nearest": data.get("nearest_baseline"),
        "best_net": data.get("best_net"),
        "top5": data.get("items", [])[:5],
    })


@mcp.tool()
async def get_provider_status() -> str:
    """Get health status, price access, and storage policy for all fuel data providers."""
    ok, data = await _api_request("GET", "/api/providers")
    if not ok:
        return _compact(data)
    items = [
        {
            "name": p["name"],
            "configured": p["configured"],
            "prices": p["provides_prices"],
            "history": p["history_allowed"],
            "returned": p["stations_returned"],
            "with_prices": p["stations_with_prices"],
            "last_local_ok": p.get("last_local_success_at"),
            "last_ok": p["last_success_at"],
            "failures": p.get("consecutive_failures", 0),
            "err": p["last_error"],
        }
        for p in data.get("providers", [])
    ]
    return _compact({"providers": items})


@mcp.tool()
async def get_api_usage() -> str:
    """Get monthly API call usage and remaining zero-cost quota per provider."""
    ok, data = await _api_request("GET", "/api/providers")
    if not ok:
        return _compact(data)
    items = [
        {
            "name": p["name"],
            "month": p.get("month"),
            "month_calls": p["month_calls"],
            "today": p["today_calls"],
            "limit": p["monthly_limit"],
            "remaining": p["quota_remaining"],
        }
        for p in data.get("providers", [])
    ]
    return _compact({"usage": items})


@mcp.tool()
async def refresh_prices() -> str:
    """Trigger a rate-limited manual price refresh across configured providers."""
    ok, data = await _api_request("POST", "/api/refresh", timeout=60.0)
    if not ok:
        return _compact(data)
    results = data.get("results", {})
    compact_results = {
        k: {
            "ok": v.get("ok"),
            "calls": v.get("api_calls"),
            "with_prices": v.get("with_prices"),
            "err": v.get("error") or v.get("skipped_reason"),
        }
        for k, v in results.items()
    }
    return _compact({"ok": data.get("ok"), "cooldown_s": data.get("cooldown_s"), "results": compact_results})


@mcp.tool()
async def get_fuel_log_summary(
    period: str = "all",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> str:
    """Get personal fuel log analytics (consumption L/10km, cost/mil, spend, weighted avg price)."""
    if period not in VALID_PERIODS:
        return _compact({"error": f"invalid_period: {period}", "allowed": sorted(VALID_PERIODS)})
    ok, data = await _api_request(
        "GET",
        "/api/fuel-log",
        params={"period": period, "start_date": start_date, "end_date": end_date},
    )
    if not ok:
        return _compact(data)
    return _compact({
        "period": period,
        "fills": data["count"],
        "litres": data["litres_total"],
        "spend_sek": data["spend_total_sek"],
        "wavg_sek_l": data["weighted_avg_price_sek"],
        "l_per_10km": data.get("avg_consumption_l_per_10km"),
        "cost_per_mil_sek": data.get("cost_per_mil_sek"),
        "est_annual_sek": data.get("estimated_annual_spend_sek"),
        "distance_km": data["distance_km"],
    })


@mcp.tool()
async def log_fill_up(
    station_name: str,
    litres: Optional[float] = None,
    effective_price_sek: Optional[float] = None,
    total_paid_sek: Optional[float] = None,
    odometer_km: Optional[float] = None,
    fuel_type: str = "bensin_95",
    is_full_tank: bool = True,
    missed_previous: bool = False,
    discount_sek: float = 0.0,
    filled_at: Optional[str] = None,
    notes: str = "",
) -> str:
    """Log a fuel purchase (provide any 2 of litres, effective_price_sek, total_paid_sek)."""
    if fuel_type not in VALID_FUELS:
        return _compact({"error": f"invalid_fuel: {fuel_type}"})
    ts = (filled_at or "").strip() or datetime.now(STOCKHOLM_TZ).isoformat(timespec="minutes")
    payload = {
        "filled_at": ts,
        "station_name": station_name,
        "brand": station_name.split("·")[0].strip(),
        "fuel_type": fuel_type,
        "odometer_km": odometer_km,
        "litres": litres,
        "effective_price_sek": effective_price_sek,
        "total_paid_sek": total_paid_sek,
        "discount_sek": discount_sek,
        "is_full_tank": is_full_tank,
        "missed_previous": missed_previous,
        "notes": notes,
    }
    ok, data = await _api_request("POST", "/api/fuel-log", json_body=payload, timeout=15.0)
    if not ok:
        return _compact(data)
    return _compact({
        "id": data.get("id"),
        "filled_at": data.get("filled_at"),
        "station_name": data.get("station_name"),
        "litres": data.get("litres"),
        "effective_price_sek": data.get("effective_price_sek"),
        "total_paid_sek": data.get("total_paid_sek"),
    })


if __name__ == "__main__":
    mcp.run()
