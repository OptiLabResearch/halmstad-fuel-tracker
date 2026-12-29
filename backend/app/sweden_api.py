"""FastAPI router for Nationwide Swedish Fuel Price Coverage & Data Source Budgets."""
from __future__ import annotations

import copy
import time
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .sweden_coverage import SWEDEN_HERE_TILES, SWEDISH_FUEL_DISPLAY


class RefreshRegionIn(BaseModel):
    region_code: Optional[str] = Field(None, max_length=4)
    municipality_code: Optional[str] = Field(None, max_length=6)
    force: bool = False


class DataSourceSettingsIn(BaseModel):
    here_daily_limit: Optional[int] = Field(None, ge=0, le=500)
    here_monthly_limit: Optional[int] = Field(None, ge=0, le=10000)
    google_daily_limit: Optional[int] = Field(None, ge=0, le=200)
    google_monthly_limit: Optional[int] = Field(None, ge=0, le=5000)
    tomtom_monthly_limit: Optional[int] = Field(None, ge=0, le=2000)
    region_refresh_ttl_hours: Optional[int] = Field(None, ge=1, le=168)
    osm_sync_interval_days: Optional[int] = Field(None, ge=7, le=180)
    sweden_daily_sweep_enabled: Optional[bool] = None
    auto_fallback_on_quota: Optional[bool] = None
    zero_cost_mode: Optional[bool] = None
    estimate_min_samples: Optional[int] = Field(None, ge=2, le=20)
    estimate_min_stations: Optional[int] = Field(None, ge=2, le=10)
    estimate_max_age_hours: Optional[int] = Field(None, ge=6, le=168)


def build_sweden_router(svc: Any, require_admin: Callable[..., None]) -> APIRouter:
    router = APIRouter()
    sw = svc.sweden_db

    @router.get("/api/sweden/overview", tags=["sweden"])
    def sweden_overview():
        meta = sw.get_meta_summary()
        here_enabled = bool(svc.settings.here_enabled)
        if here_enabled:
            allowed, budget = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
            here_budget = {**budget, "enabled": True, "allowed": allowed}
            live_attr = "HERE Fuel Prices API v3 (on-demand within strict budget)"
        else:
            here_budget = {
                "enabled": False,
                "allowed": False,
                "today_calls": 0,
                "daily_limit": 0,
                "month_calls": 0,
                "monthly_limit": 0,
                "daily_remaining": 0,
                "monthly_remaining": 0,
                "reason": None,
            }
            live_attr = "Google Places API (New) (local pump prices); previously collected HERE data attributed where stored"
        return {
            "here_enabled": here_enabled,
            "national_references": sw.get_national_references(),
            "fuels": SWEDISH_FUEL_DISPLAY,
            "coverage": meta,
            "here_budget": here_budget,
            "settings": sw.get_source_settings(),
            "attribution": {
                "stations": "© OpenStreetMap contributors (ODbL)",
                "boundaries": "SCB / Lantmäteriet via okfse/sweden-geojson",
                "national_avg": "EU Weekly Oil Bulletin via fuel-prices.eu (CC BY 4.0)",
                "live_prices": live_attr,
            },
        }

    @router.get("/api/sweden/regions", tags=["sweden"])
    def sweden_regions(fuel: str = Query("bensin_95")):
        if fuel not in SWEDISH_FUEL_DISPLAY:
            fuel = "bensin_95"
        items = sw.list_regions(fuel_type=fuel)
        return {"fuel": fuel, "count": len(items), "regions": items}

    @router.get("/api/sweden/municipalities", tags=["sweden"])
    def sweden_municipalities(
        fuel: str = Query("bensin_95"),
        region_code: Optional[str] = Query(None),
        q: Optional[str] = Query(None),
    ):
        if fuel not in SWEDISH_FUEL_DISPLAY:
            fuel = "bensin_95"
        items = sw.list_municipalities(fuel_type=fuel, region_code=region_code, q=q)
        return {"fuel": fuel, "count": len(items), "municipalities": items}

    @router.get("/api/sweden/geojson/regions", tags=["sweden"])
    def sweden_regions_geojson(fuel: str = Query("bensin_95")):
        if fuel not in SWEDISH_FUEL_DISPLAY:
            fuel = "bensin_95"
        stats_by_code = {r["code"]: r for r in sw.list_regions(fuel_type=fuel)}
        geo = copy.deepcopy(sw.geo.raw_regions_geojson)
        for feat in geo.get("features", []):
            props = feat.get("properties") or {}
            code = str(props.get("l_id") or "").zfill(2)
            st = stats_by_code.get(code)
            if st:
                props.update({
                    "region_code": code,
                    "station_count": st["station_count"],
                    "priced_stations": st["priced_stations"],
                    "price_sek": st["price_sek"],
                    "diff_vs_national_sek": st["diff_vs_national_sek"],
                    "quality": st["quality"],
                    "coverage_pct": st["coverage_pct"],
                    "sample_stations": st["sample_stations"],
                })
            feat["properties"] = props
        return geo

    @router.get("/api/sweden/stations", tags=["sweden"])
    def sweden_stations(
        fuel: str = Query("bensin_95"),
        region_code: Optional[str] = Query(None),
        municipality_code: Optional[str] = Query(None),
        q: Optional[str] = Query(None),
        limit: int = Query(300, ge=1, le=1000),
    ):
        if fuel not in SWEDISH_FUEL_DISPLAY:
            fuel = "bensin_95"
        items = sw.list_stations(
            fuel_type=fuel,
            region_code=region_code,
            municipality_code=municipality_code,
            q=q,
            limit=limit,
        )
        scope_key = f"muni:{municipality_code.zfill(4)}" if municipality_code else (f"region:{region_code.zfill(2)}" if region_code else None)
        cache_info = sw.get_refresh_cache(scope_key) if scope_key else None
        if not cache_info and municipality_code:
            # Also check if parent county was recently refreshed!
            m_row = next((m for m in sw.geo.municipalities if m["code"] == municipality_code.zfill(4)), None)
            if m_row:
                cache_info = sw.get_refresh_cache(f"region:{m_row['region_code']}")
        return {
            "fuel": fuel,
            "count": len(items),
            "stations": items,
            "refresh_cache": cache_info,
        }

    @router.post("/api/sweden/sync-osm", tags=["sweden"], dependencies=[Depends(require_admin)])
    async def sync_osm_stations():
        try:
            res = await sw.sync_osm_from_overpass()
            sw.sync_local_prices_into_sweden_layer()
            return res
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"OSM sync failed: {exc}")

    @router.post("/api/sweden/refresh-region", tags=["sweden"], dependencies=[Depends(require_admin)])
    async def refresh_region_live(payload: RefreshRegionIn):
        if not svc.settings.here_enabled:
            return {
                "ok": False,
                "disabled": True,
                "here_enabled": False,
                "message": "Live regional refresh is unavailable because HERE Fuel Prices is disabled (FUEL_HERE_ENABLED=false).",
            }
        if not payload.region_code and not payload.municipality_code:
            raise HTTPException(status_code=400, detail="Provide either region_code or municipality_code.")

        here_prov = svc.providers.get("here_fuel")
        if not here_prov or not here_prov.is_configured():
            raise HTTPException(status_code=400, detail="HERE Fuel API key is not configured.")

        if payload.municipality_code:
            mcode = payload.municipality_code.zfill(4)
            target = next((m for m in sw.geo.municipalities if m["code"] == mcode), None)
            if not target:
                raise HTTPException(status_code=404, detail="Municipality not found.")
            scope_key = f"muni:{mcode}"
            parent_key = f"region:{target['region_code']}"
            label = target["name"]
            bbox = target["here_bbox"]
        else:
            rcode = payload.region_code.zfill(2)
            target = next((r for r in sw.geo.regions if r["code"] == rcode), None)
            if not target:
                raise HTTPException(status_code=404, detail="County not found.")
            scope_key = f"region:{rcode}"
            parent_key = None
            label = target["name"]
            bbox = target["here_bbox"]

        # Request deduplication: return cached result cleanly if still inside TTL
        if not payload.force:
            cached = sw.get_refresh_cache(scope_key) or (sw.get_refresh_cache(parent_key) if parent_key else None)
            if cached and cached.get("is_fresh"):
                _, budget = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
                return {
                    "ok": True,
                    "cached": True,
                    "scope": scope_key,
                    "label": label,
                    "message": f"Using cached live prices for {label} (refreshed recently).",
                    "cache": cached,
                    "here_budget": budget,
                }

        # Strict daily & monthly budget guard BEFORE dispatching any request
        allowed, budget = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
        if not allowed:
            return {
                "ok": False,
                "quota_exhausted": True,
                "scope": scope_key,
                "label": label,
                "message": budget["reason"],
                "here_budget": budget,
            }

        cfg = sw.get_source_settings()
        ttl_h = int(cfg["region_refresh_ttl_hours"])
        ok_res, reason, month, day = svc._reserve_for_provider(here_prov, 1)
        if not ok_res:
            _, b2 = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
            return {
                "ok": False,
                "quota_exhausted": True,
                "scope": scope_key,
                "label": label,
                "message": reason or b2["reason"] or "HERE budget exhausted.",
                "here_budget": b2,
            }

        t0 = time.perf_counter()
        result = await here_prov.fetch_bbox(bbox[0], bbox[1], bbox[2], bbox[3], limit=2500, sweden_only=True)
        ms = (time.perf_counter() - t0) * 1000
        if not result.ok:
            svc.db.record_provider_outcome(
                "here_fuel",
                latency_ms=result.latency_ms or ms,
                ok=False,
                error=result.error,
                scope="remote",
                month=month,
                day=day,
            )
            _, b2 = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
            return {
                "ok": False,
                "scope": scope_key,
                "label": label,
                "message": f"HERE request failed ({result.error}). Showing cached/reference prices.",
                "here_budget": b2,
            }

        stats = sw.ingest_here_candidates(result.stations, scope_key=scope_key, ttl_hours=ttl_h)
        svc.db.record_provider_outcome(
            "here_fuel",
            latency_ms=result.latency_ms or ms,
            ok=True,
            stations_returned=len(result.stations),
            stations_with_prices=stats["priced_stations"],
            scope="remote",
            month=month,
            day=day,
        )
        _, b2 = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
        return {
            "ok": True,
            "cached": False,
            "scope": scope_key,
            "label": label,
            "api_calls_used": 1,
            "stats": stats,
            "message": f"Refreshed {label}: {stats['priced_stations']} stations with live prices ({stats['matched_osm']} matched to OSM).",
            "here_budget": b2,
        }

    # ---- Data Sources & API Budget Settings ----
    @router.get("/api/data-sources/settings", tags=["settings"])
    def get_data_source_settings():
        src_cfg = sw.get_source_settings()
        usage = svc.db.get_usage_summary()
        here_enabled = bool(svc.settings.here_enabled)
        google_today = sw.get_provider_today_calls("google_places")
        google_month = svc.db.get_monthly_calls("google_places")
        google_cap, google_daily = svc.effective_provider_budget(svc.providers["google_places"])
        tomtom_cap, _ = svc.effective_provider_budget(svc.providers["tomtom_places"])
        tomtom_month = svc.db.get_monthly_calls("tomtom_places")
        meta = sw.get_meta_summary()

        sources = []
        if here_enabled:
            allowed_h, here_budget = sw.check_here_budget(svc.providers["here_fuel"].monthly_limit)
            sources.append({
                "id": "here_fuel",
                "name": "HERE Fuel Prices v3",
                "kind": "Live pump prices (on-demand bbox)",
                "configured": svc.providers["here_fuel"].is_configured(),
                "today_calls": here_budget["today_calls"],
                "daily_limit": here_budget["daily_limit"],
                "month_calls": here_budget["month_calls"],
                "monthly_limit": here_budget["monthly_limit"],
                "remaining_month": here_budget["monthly_remaining"],
                "estimated_cost_usd": None,
                "cost_note": "Paid service. Check your HERE billing plan. Local quotas do not guarantee free usage.",
                "last_success_at": (usage.get("here_fuel") or {}).get("last_success_at"),
                "status": "ok" if (allowed_h and not (usage.get("here_fuel") or {}).get("last_error")) else ("quota_capped" if not allowed_h else "error"),
            })
        sources.extend([
            {
                "id": "google_places",
                "name": "Google Places API (New)",
                "kind": "Primary live pump prices (local only, 20/call)",
                "configured": svc.providers["google_places"].is_configured(),
                "today_calls": google_today,
                "daily_limit": google_daily,
                "month_calls": google_month,
                "monthly_limit": google_cap,
                "remaining_month": max(0, google_cap - google_month),
                "estimated_cost_usd": None,
                "cost_note": "Check your billing plan and project usage. Calls shown here are local to TankKoll.",
                "last_success_at": (usage.get("google_places") or {}).get("last_success_at"),
                "status": "ok" if google_month < google_cap and google_today < google_daily else "quota_capped",
            },
            {
                "id": "osm_overpass",
                "name": "OpenStreetMap Overpass API",
                "kind": "Nationwide station catalog (ODbL)",
                "configured": True,
                "today_calls": 0,
                "daily_limit": None,
                "month_calls": None,
                "monthly_limit": None,
                "remaining_month": None,
                "estimated_cost_usd": 0.0,
                "cost_note": f"{meta['total_stations']} Swedish stations stored locally · 21 counties / 290 municipalities.",
                "last_success_at": meta["osm_last_sync"],
                "status": "ok" if meta["total_stations"] > 0 else "empty",
            },
            {
                "id": "eu_wob_d1",
                "name": "EU Weekly Oil Bulletin (fuel-prices.eu)",
                "kind": "National weekly reference (CC BY 4.0)",
                "configured": True,
                "today_calls": 0,
                "daily_limit": None,
                "month_calls": None,
                "monthly_limit": None,
                "remaining_month": None,
                "estimated_cost_usd": 0.0,
                "cost_note": "Free open dataset; powers Sweden reference baseline & Market History.",
                "last_success_at": None,
                "status": "ok",
            },
            {
                "id": "bensinstation_nu",
                "name": "bensinstation.nu + OKQ8 B2B .xlsx",
                "kind": "Chain list reference prices",
                "configured": True,
                "today_calls": (usage.get("bensinstation_nu") or {}).get("today_calls", 0),
                "daily_limit": 4,
                "month_calls": (usage.get("bensinstation_nu") or {}).get("month_calls", 0),
                "monthly_limit": None,
                "remaining_month": None,
                "estimated_cost_usd": 0.0,
                "cost_note": "Free published chain list prices (OKQ8/Preem/St1/Circle K/INGO/Tanka).",
                "last_success_at": (usage.get("bensinstation_nu") or {}).get("last_success_at"),
                "status": "ok",
            },
            {
                "id": "tomtom_places",
                "name": "TomTom Search (discovery only)",
                "kind": "Local station metadata",
                "configured": svc.providers["tomtom_places"].is_configured(),
                "today_calls": (usage.get("tomtom_places") or {}).get("today_calls", 0),
                "daily_limit": None,
                "month_calls": tomtom_month,
                "monthly_limit": tomtom_cap,
                "remaining_month": max(0, tomtom_cap - tomtom_month),
                "estimated_cost_usd": None,
                "cost_note": "Check your TomTom billing plan. This integration uses station search only.",
                "last_success_at": (usage.get("tomtom_places") or {}).get("last_success_at"),
                "status": "ok",
            },
        ])

        return {
            "here_enabled": here_enabled,
            "settings": src_cfg,
            "sources": sources,
            "sweden_tile_count": len(SWEDEN_HERE_TILES),
            "sweden_daily_sweep_monthly_calls": len(SWEDEN_HERE_TILES) * 30 if here_enabled else 0,
            "coverage": meta,
        }

    @router.patch("/api/data-sources/settings", tags=["settings"], dependencies=[Depends(require_admin)])
    async def update_data_source_settings(payload: DataSourceSettingsIn):
        updates = payload.model_dump(exclude_unset=True)
        updated = sw.update_source_settings(updates)
        return {"settings": updated}

    return router
