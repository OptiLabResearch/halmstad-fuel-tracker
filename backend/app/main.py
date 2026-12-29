from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .config import Settings, get_settings
from .csv_io import MAX_CSV_ROWS, decode_row, export_csv, read_csv
from .db import Database, VehicleHasFillUps
from .fuel_log import parse_bool_strict, normalize_fill_up
from .models import FUEL_TYPES
from .net import OutboundPolicyError
from .ownership_api import build_ownership_router
from .sweden_api import build_sweden_router
from .receipt_ocr import OcrError, check_ocr_rate_limit, get_ocr_status, scan_fuel_images
from .request_limits import RequestBodyLimit
from .service import FuelTrackerService
from .vehicles import compute_detour_check

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"

MIN_FREE_DISK_BYTES = 10 * 1024 * 1024  # 10 MiB


class ManualReportIn(BaseModel):
    station_id: str = Field(..., min_length=1, max_length=120)
    fuel_type: str
    price_sek: float = Field(..., gt=5, lt=60)


class AlertIn(BaseModel):
    fuel_type: str
    alert_type: str = Field("threshold", pattern="^(threshold|drop_1d|drop_nd)$")
    threshold_sek: Optional[float] = Field(None, gt=5, lt=60)
    drop_sek: Optional[float] = Field(None, ge=0.05, lt=10)
    window_days: Optional[int] = Field(None, ge=1, le=14)
    cooldown_hours: int = Field(24, ge=1, le=168)
    station_id: Optional[str] = Field(None, max_length=120)


class AlertPatch(BaseModel):
    threshold_sek: Optional[float] = Field(None, gt=5, lt=60)
    drop_sek: Optional[float] = Field(None, ge=0.05, lt=10)
    window_days: Optional[int] = Field(None, ge=2, le=14)
    cooldown_hours: Optional[int] = Field(None, ge=1, le=168)
    enabled: Optional[bool] = None


class SettingsIn(BaseModel):
    origin_lat: Optional[float] = Field(None, ge=55.0, le=60.0)
    origin_lon: Optional[float] = Field(None, ge=10.0, le=18.0)
    origin_label: Optional[str] = Field(None, max_length=60)
    tank_size_l: Optional[float] = Field(None, ge=10, le=200)
    consumption_l_per_100km: Optional[float] = Field(None, ge=1.0, le=30.0)
    default_fuel: Optional[str] = None
    max_distance_km: Optional[float] = Field(None, ge=1, le=60)
    webhook_url: Optional[str] = Field(None, max_length=400)


class DiscountRuleIn(BaseModel):
    id: str = Field(..., min_length=2, max_length=80)
    brand: str
    name: str
    discount_type: str = "fixed_per_litre"
    amount_sek: Optional[float] = Field(None, ge=0, le=20)
    percent: Optional[float] = Field(None, ge=0, le=100)
    station_type: str = "all"
    station_id: Optional[str] = None
    fuel_types: list[str] = Field(default_factory=list)
    requires_membership: Optional[str] = None
    requires_card: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    tier_min_visits: Optional[int] = None
    tier_max_visits: Optional[int] = None
    welcome_max_fills: Optional[int] = None
    welcome_months: Optional[int] = None
    stacking_mode: str = "highest_only"
    verified: bool = False
    user_confirmed: bool = False
    enabled: bool = True
    is_annual_cashback: bool = False
    source_url: Optional[str] = None
    notes: Optional[str] = None


class DiscountProfileIn(BaseModel):
    memberships: Optional[dict[str, bool]] = None
    cards: Optional[dict[str, bool]] = None
    circlek_visits_90d: Optional[int] = Field(None, ge=0, le=500)
    circlek_registered_date: Optional[str] = None
    circlek_welcome_remaining: Optional[int] = Field(None, ge=0, le=10)
    ingo_free_litres: Optional[float] = Field(None, ge=0, le=500)
    tanka_bonus_balance_sek: Optional[float] = Field(None, ge=0, le=10000)
    current_fuel_level_pct: Optional[float] = Field(None, ge=0, le=95)
    include_cashback_in_ranking: Optional[bool] = None


class LocationLookupIn(BaseModel):
    lat: float = Field(..., ge=54.0, le=70.0)
    lon: float = Field(..., ge=10.0, le=25.0)
    label: str = Field(..., max_length=80)
    radius_m: int = Field(15000, ge=2000, le=30000)
    use_google: bool = True


class CorridorIn(BaseModel):
    from_q: str = Field(..., min_length=2, max_length=80)
    to_q: str = Field(..., min_length=2, max_length=80)
    radius_m: int = Field(8000, ge=2000, le=20000)


class ReceiptTextIn(BaseModel):
    text: str = Field(..., min_length=5, max_length=10000)


class ScanImageItem(BaseModel):
    data_base64: str = Field(..., min_length=16, max_length=6_000_000)
    mime_type: str = Field("image/jpeg", max_length=40)


class ScanImagesIn(BaseModel):
    images: list[ScanImageItem] = Field(..., min_length=1, max_length=4)


class UserVehicleIn(BaseModel):
    catalog_id: Optional[int] = Field(None, ge=1)
    nickname: str = Field("", max_length=80)
    is_active: bool = False
    make: Optional[str] = Field(None, max_length=60)
    model: Optional[str] = Field(None, max_length=100)
    year: Optional[int] = Field(None, ge=1950, le=2030)
    variant: Optional[str] = Field(None, max_length=140)
    body_type: Optional[str] = Field(None, max_length=60)
    fuel_type: Optional[str] = Field(None, max_length=32)
    tank_litres: Optional[float] = Field(None, ge=10, le=200)
    cons_combined_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_urban_l100: Optional[float] = Field(None, ge=0.5, le=45)
    cons_extra_urban_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_real_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_real_source: Optional[str] = Field(None, max_length=32)
    co2_g_km: Optional[int] = Field(None, ge=0, le=800)
    emissions_standard: Optional[str] = Field(None, max_length=40)
    displacement_cc: Optional[int] = Field(None, ge=100, le=10000)
    cylinders: Optional[int] = Field(None, ge=1, le=16)
    power_kw: Optional[int] = Field(None, ge=10, le=1500)
    power_hp: Optional[int] = Field(None, ge=15, le=2000)
    torque_nm: Optional[int] = Field(None, ge=20, le=2500)
    transmission: Optional[str] = Field(None, max_length=40)
    gears: Optional[int] = Field(None, ge=1, le=12)
    drivetrain: Optional[str] = Field(None, max_length=20)
    battery_kwh: Optional[float] = Field(None, ge=1, le=250)
    electric_range_km: Optional[int] = Field(None, ge=5, le=1500)
    weight_kg: Optional[int] = Field(None, ge=400, le=5000)
    boot_litres: Optional[int] = Field(None, ge=30, le=3000)
    annual_distance_km: Optional[float] = Field(15000.0, ge=0, le=200000)
    current_fuel_level_pct: Optional[float] = Field(25.0, ge=0, le=99)
    desired_fill_l: Optional[float] = Field(None, ge=1, le=200)
    current_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    purchase_date: Optional[str] = Field(None, max_length=20)
    purchase_price_sek: Optional[float] = Field(None, ge=0, le=20_000_000)
    estimated_value_sek: Optional[float] = Field(None, ge=0, le=20_000_000)
    ownership_type: Optional[str] = Field("owned", pattern="^(owned|leased|company)$")
    monthly_lease_sek: Optional[float] = Field(None, ge=0, le=100_000)
    reg_number: Optional[str] = Field("", max_length=16)
    engine_label: Optional[str] = Field("", max_length=80)
    notes: Optional[str] = Field("", max_length=500)
    sync_app_defaults: bool = True


class UserVehiclePatch(BaseModel):
    nickname: Optional[str] = Field(None, max_length=80)
    make: Optional[str] = Field(None, max_length=60)
    model: Optional[str] = Field(None, max_length=100)
    year: Optional[int] = Field(None, ge=1950, le=2030)
    variant: Optional[str] = Field(None, max_length=140)
    fuel_type: Optional[str] = Field(None, max_length=32)
    tank_litres: Optional[float] = Field(None, ge=10, le=200)
    cons_combined_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_urban_l100: Optional[float] = Field(None, ge=0.5, le=45)
    cons_extra_urban_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_real_l100: Optional[float] = Field(None, ge=0.5, le=35)
    cons_real_source: Optional[str] = Field(None, max_length=32)
    co2_g_km: Optional[int] = Field(None, ge=0, le=800)
    power_hp: Optional[int] = Field(None, ge=15, le=2000)
    annual_distance_km: Optional[float] = Field(None, ge=0, le=200000)
    current_fuel_level_pct: Optional[float] = Field(None, ge=0, le=99)
    desired_fill_l: Optional[float] = Field(None, ge=1, le=200)
    current_odometer_km: Optional[float] = Field(None, ge=0, le=2_000_000)
    purchase_date: Optional[str] = Field(None, max_length=20)
    purchase_price_sek: Optional[float] = Field(None, ge=0, le=20_000_000)
    estimated_value_sek: Optional[float] = Field(None, ge=0, le=20_000_000)
    ownership_type: Optional[str] = Field(None, pattern="^(owned|leased|company)$")
    monthly_lease_sek: Optional[float] = Field(None, ge=0, le=100_000)
    reg_number: Optional[str] = Field(None, max_length=16)
    engine_label: Optional[str] = Field(None, max_length=80)
    notes: Optional[str] = Field(None, max_length=500)
    reset_to_catalog: bool = False
    sync_app_defaults: bool = True


class FillUpIn(BaseModel):
    filled_at: str
    station_id: Optional[str] = Field(None, max_length=120)
    station_name: str = Field("", max_length=120)
    brand: str = Field("", max_length=60)
    fuel_type: str = "bensin_95"
    odometer_km: Optional[float] = Field(None, ge=0)
    litres: Optional[float] = Field(None, gt=0, le=300)
    pump_price_sek: Optional[float] = Field(None, gt=0, lt=100)
    discount_sek: float = Field(0.0, ge=0, lt=1000)
    effective_price_sek: Optional[float] = Field(None, gt=0, lt=100)
    total_paid_sek: Optional[float] = Field(None, gt=0, lt=10000)
    is_full_tank: bool = True
    missed_previous: bool = False
    notes: str = Field("", max_length=500)
    vehicle_id: Optional[int] = None


class FillUpPatch(BaseModel):
    filled_at: Optional[str] = None
    station_id: Optional[str] = Field(None, max_length=120)
    station_name: Optional[str] = Field(None, max_length=120)
    brand: Optional[str] = Field(None, max_length=60)
    fuel_type: Optional[str] = None
    odometer_km: Optional[float] = Field(None, ge=0)
    litres: Optional[float] = Field(None, gt=0, le=300)
    pump_price_sek: Optional[float] = Field(None, gt=0, lt=100)
    discount_sek: Optional[float] = Field(None, ge=0, lt=1000)
    effective_price_sek: Optional[float] = Field(None, gt=0, lt=100)
    total_paid_sek: Optional[float] = Field(None, gt=0, lt=10000)
    is_full_tank: Optional[bool] = None
    missed_previous: Optional[bool] = None
    notes: Optional[str] = Field(None, max_length=500)
    vehicle_id: Optional[int] = None


def parse_receipt_payload(txt: str) -> dict:
    """Parse pasted Swedish receipt text preferring labeled totals and reconciling math (M05)."""
    date_m = re.search(r"(20\d{2})[.\-/](\d{2})[.\-/](\d{2})(?:\s+(\d{2}:\d{2}))?", txt)
    filled_at = (
        f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}T{date_m.group(4) or '12:00'}"
        if date_m
        else ""
    )
    lx_m = re.search(r"(\d+[.,]\d+)\s*[lL]\s*[×xX*]\s*(\d+[.,]\d+)", txt)
    litres = float(lx_m.group(1).replace(",", ".")) if lx_m else None
    price = float(lx_m.group(2).replace(",", ".")) if lx_m else None
    computed_total = round(litres * price, 2) if litres and price else None

    labeled_total = None
    ignored_line_re = re.compile(r"\b(moms|vat|rabatt|discount|delsumma|subtotal|sparat|saved)\b", re.I)
    total_label_re = re.compile(r"\b(att\s+betala|totalt?|summa|belopp|kort(?:köp)?|amount\s+due)\b", re.I)
    amount_re = re.compile(r"(\d+[.,]\d{2})\s*(?:SEK|kr)?", re.I)
    for line in txt.splitlines():
        if ignored_line_re.search(line):
            continue
        if total_label_re.search(line):
            hits = [float(x.replace(",", ".")) for x in amount_re.findall(line)]
            if hits:
                labeled_total = hits[-1]
                break

    warnings: list[str] = []
    if labeled_total is not None:
        total = labeled_total
    elif computed_total is not None:
        total = computed_total
    else:
        # Fallback: ignore vat/rabatt/subtotal lines before looking for currency amounts
        filtered_lines = [ln for ln in txt.splitlines() if not ignored_line_re.search(ln)]
        tot_hits = [
            float(x.replace(",", "."))
            for x in re.findall(r"(\d+[.,]\d{2})\s*(?:SEK|kr)\b", "\n".join(filtered_lines), re.I)
        ]
        total = tot_hits[-1] if tot_hits else None

    if computed_total is not None and total is not None and abs(computed_total - total) > max(1.0, total * 0.01):
        warnings.append(
            f"Parsed total ({total:.2f} SEK) differs from litres × price ({computed_total:.2f} SEK)."
        )

    low = txt.lower()
    brand = (
        "INGO" if "ingo" in low
        else "St1" if "st1" in low
        else "Preem" if "preem" in low
        else "Circle K" if "circle" in low
        else "OKQ8" if "okq8" in low
        else "Tanka" if "tanka" in low
        else ""
    )
    return {
        "filled_at": filled_at,
        "brand": brand,
        "station_name": brand,
        "litres": litres,
        "effective_price_sek": price,
        "total_paid_sek": total,
        "warnings": warnings,
    }


def _safe_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def create_app(
    app_settings: Settings | None = None,
    db: Database | None = None,
) -> FastAPI:
    cfg = app_settings or get_settings()
    svc = FuelTrackerService(cfg, db=db)

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        await svc.start_scheduler()
        yield
        await svc.stop_scheduler()

    application = FastAPI(
        title="TankKoll Halmstad API",
        description="Self-hosted fuel price tracker for Halmstad, Frösakull and surrounding areas (~25 km).",
        version="1.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
        root_path=cfg.root_path,
    )
    application.add_middleware(RequestBodyLimit, ocr_limit=cfg.ocr_max_images * ((cfg.ocr_max_image_bytes + 2) // 3) * 4 + 131072)
    application.state.settings = cfg
    application.state.service = svc

    # Only enable CORS when explicitly configured (same-origin SPA needs no wildcard CORS — M15)
    allowed_origins = cfg.parsed_allowed_origins
    if allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Authorization", "X-TankKoll-Token"],
        )

    def admin_authenticated(request: Request) -> bool:
        token = cfg.admin_token.strip().encode()
        if not token:
            return True
        auth = request.headers.get("Authorization", "")
        scheme, _, credentials = auth.partition(" ")
        supplied = request.headers.get("X-TankKoll-Token", "").encode()
        if not supplied and scheme.lower() == "bearer":
            supplied = credentials.strip().encode()
        if not supplied and scheme.lower() == "basic":
            try:
                username, _, supplied = base64.b64decode(credentials, validate=True).partition(b":")
            except (ValueError, binascii.Error):
                return False
            if username != b"tankkoll":
                return False
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                if request.headers.get("Sec-Fetch-Site") not in {"same-origin", "none"}:
                    return False
        return secrets.compare_digest(supplied, token)

    @application.middleware("http")
    async def access_policy(request: Request, call_next):
        path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
        private = path == "/" or path.startswith("/api/")
        health = path in {"/api/health", "/api/health/ready"}
        if private and not health and request.method != "OPTIONS" and not admin_authenticated(request):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401, headers={
                "WWW-Authenticate": 'Basic realm="TankKoll"',
                "Cache-Control": "no-store",
            })
        response = await call_next(request)
        if path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        elif private:
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if path == "/":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://unpkg.com https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://unpkg.com; "
                "img-src 'self' data: blob: https://unpkg.com https://*.tile.openstreetmap.org; "
                "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
            )
        return response

    def require_admin(request: Request) -> None:
        if not admin_authenticated(request):
            raise HTTPException(status_code=401, detail="Unauthorized")

    @application.get("/api/health", tags=["system"])
    async def health():
        sched = svc.get_scheduler_status()
        stations_count = len(svc.db.list_stations())
        degraded = bool(cfg.enable_scheduler and not sched["scheduler_running"])
        return {
            "status": "degraded" if degraded else "ok",
            "service": cfg.app_name,
            "stations": stations_count,
            "scheduler_running": sched["scheduler_running"],
            "last_scheduler_tick": sched["last_scheduler_tick"],
        }

    @application.get("/api/health/ready", tags=["system"])
    async def readiness():
        checks: dict[str, object] = {}
        ok = True
        try:
            svc.db.check_write_health()
            checks["db_writable"] = True
        except Exception:
            checks["db_writable"] = False
            ok = False
        try:
            usage = shutil.disk_usage(str(svc.db.db_path.parent))
            checks["disk_free_mb"] = round(usage.free / (1024 * 1024), 1)
            if usage.free < MIN_FREE_DISK_BYTES:
                ok = False
        except Exception:
            checks["disk_free_mb"] = None
            ok = False
        sched = svc.get_scheduler_status()
        checks["scheduler_running"] = sched["scheduler_running"]
        checks["last_scheduler_tick"] = sched["last_scheduler_tick"]
        checks["consecutive_failures"] = sched["consecutive_failures"]
        checks["auth_required"] = bool((cfg.admin_token or "").strip())
        status_code = 200 if ok else 503
        degraded = ok and cfg.enable_scheduler and not sched["scheduler_running"]
        return JSONResponse(
            status_code=status_code,
            content={"status": "unhealthy" if not ok else ("degraded" if degraded else "ready"), "checks": checks},
        )

    @application.get("/api/dashboard", tags=["dashboard"])
    def dashboard():
        return svc.get_dashboard()

    @application.get("/api/stations", tags=["stations"])
    def list_stations(
        fuel: Optional[str] = Query(None, description="bensin_95, bensin_98, diesel, e85, hvo100"),
        brand: Optional[str] = Query(None),
        max_distance_km: Optional[float] = Query(None, ge=0.1, le=100),
        max_price: Optional[float] = Query(None, ge=0),
        freshness: Optional[str] = Query(None, description="all, fresh, today, recent"),
        favourite_only: bool = Query(False),
        only_with_price: bool = Query(False),
        sort: str = Query("price", pattern="^(price|distance|net_cost|updated)$"),
        origin_lat: Optional[float] = Query(None),
        origin_lon: Optional[float] = Query(None),
    ):
        items = svc.list_stations(
            fuel=fuel,
            brand=brand,
            max_distance_km=max_distance_km,
            max_price=max_price,
            freshness=freshness,
            favourite_only=favourite_only,
            only_with_price=only_with_price,
            sort=sort,
            origin_lat=origin_lat,
            origin_lon=origin_lon,
        )
        return {"count": len(items), "fuel": fuel, "stations": items}

    @application.get("/api/stations/{station_id}", tags=["stations"])
    def get_station(
        station_id: str,
        include_history: bool = Query(True),
    ):
        st = svc.get_station_detail(station_id, include_history=include_history)
        if not st:
            raise HTTPException(status_code=404, detail="Station not found")
        return st

    @application.post("/api/stations/{station_id}/favourite", tags=["stations"], dependencies=[Depends(require_admin)])
    async def toggle_favourite(station_id: str):
        val = svc.db.toggle_favourite(station_id)
        if val is None:
            raise HTTPException(status_code=404, detail="Station not found")
        return {"station_id": station_id, "is_favourite": val}

    @application.get("/api/compare", tags=["stations"])
    def compare_stations(
        ids: str = Query(..., description="Comma-separated station IDs"),
        fuel: str = Query("bensin_95"),
    ):
        id_list = [x.strip() for x in ids.split(",") if x.strip()][:20]
        id_set = set(id_list)
        all_st = svc.list_stations(fuel=fuel)
        matched = [s for s in all_st if s["id"] in id_set]
        matched_ids = {s["id"] for s in matched}
        unmatched = [i for i in id_list if i not in matched_ids]
        return {"fuel": fuel, "stations": matched, "unmatched_ids": unmatched}

    @application.get("/api/history", tags=["history"])
    def price_history(
        fuel: str = Query("bensin_95"),
        days: int = Query(30, ge=1, le=10950),
        station_id: Optional[str] = Query(None),
    ):
        return svc.get_history_analysis(fuel_type=fuel, days=days, station_id=station_id)

    @application.get("/api/history/dashboard", tags=["history"])
    def history_dashboard(
        fuel: str = Query("bensin_95"),
        range: str = Query("1y"),
        weekday_period: str = Query("3y"),
        station_id: Optional[str] = Query(None),
    ):
        return svc.get_history_dashboard(
            fuel_type=fuel,
            range_key=range,
            weekday_period=weekday_period,
            station_id=station_id,
        )

    @application.post("/api/history/sync", tags=["history"], dependencies=[Depends(require_admin)])
    async def sync_history_benchmarks(force: bool = Query(False)):
        return await svc.sync_benchmarks(force=force)

    @application.get("/api/savings", tags=["savings"])
    def savings(
        fuel: str = Query("bensin_95"),
        tank_size_l: Optional[float] = Query(None, ge=10, le=200),
        consumption_l_per_100km: Optional[float] = Query(None, ge=1.0, le=30.0),
        origin_lat: Optional[float] = Query(None),
        origin_lon: Optional[float] = Query(None),
    ):
        return svc.calculate_savings(
            fuel=fuel,
            tank_size_l=tank_size_l,
            consumption_l_per_100km=consumption_l_per_100km,
            origin_lat=origin_lat,
            origin_lon=origin_lon,
        )

    @application.post("/api/reports", tags=["reports"], dependencies=[Depends(require_admin)])
    async def submit_report(payload: ManualReportIn):
        try:
            res = svc.submit_manual_report(payload.station_id, payload.fuel_type, payload.price_sek)
            await svc.dispatch_pending_alerts()
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @application.get("/api/providers", tags=["providers"])
    async def providers():
        return {"providers": svc.get_provider_status(), "here_enabled": bool(cfg.here_enabled)}

    @application.post("/api/refresh", tags=["providers"], dependencies=[Depends(require_admin)])
    async def refresh():
        # Always enforce manual cooldown on the external HTTP refresh route (H02)
        return await svc.refresh_all(manual=True)

    @application.get("/api/alerts", tags=["alerts"])
    async def list_alerts():
        return {
            "alerts": svc.db.list_alerts(),
            "events": svc.db.list_alert_events(limit=20),
        }

    @application.post("/api/alerts", tags=["alerts"], dependencies=[Depends(require_admin)])
    async def create_alert(payload: AlertIn):
        if payload.fuel_type not in FUEL_TYPES:
            raise HTTPException(status_code=400, detail=f"Invalid fuel_type: {payload.fuel_type}")
        if payload.alert_type == "threshold":
            if payload.threshold_sek is None:
                raise HTTPException(status_code=400, detail="threshold_sek is required for threshold alerts")
            return svc.db.create_alert(
                payload.fuel_type,
                payload.threshold_sek,
                payload.station_id,
                alert_type="threshold",
                cooldown_hours=payload.cooldown_hours,
            )
        if payload.drop_sek is None:
            raise HTTPException(status_code=400, detail="drop_sek is required for price-drop alerts")
        days = 1 if payload.alert_type == "drop_1d" else max(2, int(payload.window_days or 3))
        return svc.db.create_alert(
            payload.fuel_type,
            0.0,
            payload.station_id,
            alert_type=payload.alert_type,
            drop_sek=payload.drop_sek,
            window_days=days,
            cooldown_hours=payload.cooldown_hours,
        )

    @application.patch("/api/alerts/{alert_id}", tags=["alerts"], dependencies=[Depends(require_admin)])
    async def update_alert(alert_id: int, payload: AlertPatch):
        existing = next((a for a in svc.db.list_alerts() if a["id"] == alert_id), None)
        if not existing:
            raise HTTPException(status_code=404, detail="Alert not found")
        updates = payload.model_dump(exclude_unset=True)
        if existing.get("alert_type") != "drop_nd":
            updates.pop("window_days", None)
        updated = svc.db.update_alert(alert_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail="Alert not found")
        return updated

    @application.delete("/api/alerts/{alert_id}", tags=["alerts"], dependencies=[Depends(require_admin)])
    async def delete_alert(alert_id: int):
        ok = svc.db.delete_alert(alert_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Alert not found")
        return {"deleted": alert_id}

    @application.get("/api/settings", tags=["settings"])
    async def get_user_settings():
        return svc.get_user_settings()

    @application.patch("/api/settings", tags=["settings"], dependencies=[Depends(require_admin)])
    async def update_user_settings(payload: SettingsIn):
        try:
            return svc.update_user_settings(payload.model_dump(exclude_unset=True))
        except OutboundPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @application.get("/api/discounts", tags=["discounts"])
    async def get_discounts():
        return {
            "profile": svc.get_discount_profile(),
            "fill_litres": svc.get_fill_litres(),
            "rules": svc.db.list_discount_rules(),
            "checks": svc.db.list_discount_checks(limit=15),
        }

    @application.patch("/api/discounts/profile", tags=["discounts"], dependencies=[Depends(require_admin)])
    async def update_discount_profile(payload: DiscountProfileIn):
        return svc.update_discount_profile(payload.model_dump(exclude_none=True))

    @application.post("/api/discounts/rules", tags=["discounts"], dependencies=[Depends(require_admin)])
    async def upsert_discount_rule(payload: DiscountRuleIn):
        return svc.db.upsert_discount_rule(payload.model_dump())

    @application.delete("/api/discounts/rules/{rule_id}", tags=["discounts"], dependencies=[Depends(require_admin)])
    async def delete_discount_rule(rule_id: str):
        if not svc.db.delete_discount_rule(rule_id):
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"deleted": rule_id}

    @application.post("/api/discounts/verify-now", tags=["discounts"], dependencies=[Depends(require_admin)])
    async def verify_discount_sources():
        return {"checked": await svc.verify_discount_sources()}

    @application.post("/api/alerts/test-webhook", tags=["alerts"], dependencies=[Depends(require_admin)])
    async def test_webhook():
        ok, err = await svc.send_webhook_result("TankKoll Halmstad: test price alert notification.")
        return {"sent": ok, "error": err}

    @application.post("/api/alerts/test-telegram", tags=["alerts"], dependencies=[Depends(require_admin)])
    async def test_telegram():
        ok, err = await svc.send_telegram_result("⛽ TankKoll Halmstad: Telegram alerts are connected!")
        return {"sent": ok, "error": err}

    @application.get("/api/location/search", tags=["location"])
    async def search_location(q: str = Query(..., min_length=2, max_length=80)):
        return {"results": await svc.search_sweden_locations(q)}

    @application.get("/api/location/reverse", tags=["location"])
    async def reverse_location(
        lat: float = Query(..., ge=54.0, le=70.0),
        lon: float = Query(..., ge=10.0, le=25.0),
    ):
        return await svc.reverse_geocode_location(lat, lon)

    @application.post("/api/location/lookup", tags=["location"], dependencies=[Depends(require_admin)])
    async def lookup_location(payload: LocationLookupIn):
        return await svc.lookup_remote_location(
            payload.lat, payload.lon, payload.label, payload.radius_m, payload.use_google
        )

    @application.post("/api/location/corridor", tags=["location"], dependencies=[Depends(require_admin)])
    async def corridor_lookup(payload: CorridorIn):
        return await svc.lookup_corridor(payload.from_q, payload.to_q, payload.radius_m)

    @application.get("/api/backup/db", tags=["system"], dependencies=[Depends(require_admin)])
    def backup_db():
        fd, tmp_name = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            with closing(sqlite3.connect(str(svc.db.db_path))) as src, closing(sqlite3.connect(tmp_name)) as dst:
                src.backup(dst)
        except Exception:
            _safe_unlink(tmp_name)
            raise
        return FileResponse(
            tmp_name,
            media_type="application/octet-stream",
            filename="tankkoll-backup.db",
            background=BackgroundTask(_safe_unlink, tmp_name),
        )

    @application.post("/api/fuel-log/parse-receipt", tags=["fuel-log"])
    async def parse_receipt_text(payload: ReceiptTextIn):
        return parse_receipt_payload(payload.text)

    @application.get("/api/fuel-log/ocr-status", tags=["fuel-log"])
    async def fuel_log_ocr_status():
        return get_ocr_status(cfg)

    @application.post("/api/fuel-log/scan-images", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def scan_fuel_log_images(payload: ScanImagesIn):
        if not check_ocr_rate_limit():
            raise HTTPException(status_code=429, detail="Too many photo scans in a short time. Please wait a minute.")
        # Grab latest logged odometer reading for sanity comparison (never modifies DB)
        latest_odo = None
        for row in svc.db.list_fill_ups():
            if not row.get("is_sample") and row.get("odometer_km") is not None:
                latest_odo = float(row["odometer_km"])
                break
        try:
            items = [(img.data_base64, img.mime_type) for img in payload.images]
            return await scan_fuel_images(items, cfg, latest_odometer_km=latest_odo)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except OutboundPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except OcrError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))

    @application.get("/api/fuel-log", tags=["fuel-log"])
    def list_fuel_log(
        period: str = Query("all", pattern="^(all|month|year|custom)$"),
        start_date: Optional[str] = Query(None),
        end_date: Optional[str] = Query(None),
        vehicle_id: Optional[int] = Query(None),
    ):
        try:
            return svc.get_fuel_log_analytics(period=period, start_date=start_date, end_date=end_date, vehicle_id=vehicle_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @application.post("/api/fuel-log", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def create_fuel_log(payload: FillUpIn):
        raw = payload.model_dump()
        if raw.get("vehicle_id") is None:
            vehicles = svc.db.list_user_vehicles()
            active = next((v for v in vehicles if v["is_active"]), vehicles[0] if vehicles else None)
            if active:
                raw["vehicle_id"] = active["id"]
        if raw.get("station_id"):
            st = svc.db.get_station(raw["station_id"])
            if st:
                raw["station_name"] = raw.get("station_name") or st["name"]
                raw["brand"] = raw.get("brand") or st["brand"]
        try:
            normalized = normalize_fill_up(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if svc.db.find_duplicate_fill_up(
            normalized["filled_at"], normalized["station_name"], normalized["litres"], normalized["total_paid_sek"],
            vehicle_id=normalized["vehicle_id"],
        ):
            raise HTTPException(status_code=409, detail="Duplicate entry detected for same date, station, litres and total.")

        normalized["is_sample"] = False
        try:
            return svc.db.create_fill_up(normalized)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="Invalid vehicle or station reference.") from exc

    @application.patch("/api/fuel-log/{entry_id}", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def update_fuel_log(entry_id: int, payload: FillUpPatch):
        current = svc.db.get_fill_up(entry_id)
        if current is None:
            raise HTTPException(status_code=404, detail="Fill-up not found")

        changes = payload.model_dump(exclude_unset=True)
        merged = {**current, **changes}
        if "station_id" in changes and changes["station_id"]:
            st = svc.db.get_station(changes["station_id"])
            if st:
                if "station_name" not in changes:
                    merged["station_name"] = st["name"]
                if "brand" not in changes:
                    merged["brand"] = st["brand"]
        try:
            normalized = normalize_fill_up(merged, changed_fields=set(changes), is_patch=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if svc.db.find_duplicate_fill_up(
            normalized["filled_at"],
            normalized["station_name"],
            normalized["litres"],
            normalized["total_paid_sek"],
            exclude_id=entry_id,
            vehicle_id=normalized["vehicle_id"],
            is_sample=bool(current.get("is_sample")),
        ):
            raise HTTPException(status_code=409, detail="Duplicate entry detected for same date, station, litres and total.")

        try:
            updated = svc.db.update_fill_up(entry_id, normalized)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="Invalid vehicle or station reference.") from exc
        if not updated:
            raise HTTPException(status_code=404, detail="Fill-up not found")
        return updated

    @application.delete("/api/fuel-log/samples", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def clear_sample_fill_ups():
        deleted = svc.db.delete_sample_fill_ups()
        svc.ownership_db.delete_sample_fuel_expenses()
        return {"deleted": deleted}

    @application.delete("/api/fuel-log/{entry_id}", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def delete_fuel_log(entry_id: int):
        if not svc.ownership_db.delete_fill_up(entry_id):
            raise HTTPException(status_code=404, detail="Fill-up not found")
        return {"deleted": entry_id}

    @application.get("/api/fuel-log/export.csv", tags=["fuel-log"])
    def export_fuel_log_csv():
        cols = [
            "filled_at", "vehicle_id", "station_id", "station_name", "brand", "fuel_type", "odometer_km",
            "litres", "pump_price_sek", "discount_sek", "effective_price_sek",
            "total_paid_sek", "is_full_tank", "missed_previous", "notes",
        ]
        cols.append("is_sample")
        return StreamingResponse(
            export_csv(cols, svc.db.list_fill_ups()),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="tankkoll-fuel-log.csv"'},
        )

    @application.post("/api/fuel-log/import.csv", tags=["fuel-log"], dependencies=[Depends(require_admin)])
    async def import_fuel_log_csv(file: UploadFile = File(...), dry_run: bool = False):
        reader = await read_csv(file)
        headers = set(reader.fieldnames)
        required_qty = {"litres", "effective_price_sek", "total_paid_sek"}
        if "filled_at" not in headers or len(headers & required_qty) < 2:
            raise HTTPException(
                status_code=400,
                detail="CSV must include 'filled_at' and at least two of: litres, effective_price_sek, total_paid_sek.",
            )

        imported = 0
        skipped = 0
        errors: list[dict[str, object]] = []
        for idx, r in enumerate(reader, start=2):
            if idx - 1 > MAX_CSV_ROWS:
                errors.append({"row": idx, "error": f"Row limit exceeded ({MAX_CSV_ROWS})."})
                break
            try:
                r = decode_row(r)
                sample = parse_bool_strict(r.get("is_sample") or False, "is_sample")
                normalized = normalize_fill_up({
                    "filled_at": r.get("filled_at"),
                    "vehicle_id": r.get("vehicle_id"),
                    "station_id": r.get("station_id"),
                    "station_name": r.get("station_name") or "",
                    "brand": r.get("brand") or "",
                    "fuel_type": r.get("fuel_type") or "bensin_95",
                    "odometer_km": r.get("odometer_km"),
                    "litres": r.get("litres"),
                    "pump_price_sek": r.get("pump_price_sek"),
                    "discount_sek": r.get("discount_sek") or 0.0,
                    "effective_price_sek": r.get("effective_price_sek"),
                    "total_paid_sek": r.get("total_paid_sek"),
                    "is_full_tank": r.get("is_full_tank", "true"),
                    "missed_previous": r.get("missed_previous", "false"),
                    "notes": r.get("notes") or "",
                })
                if normalized["vehicle_id"] is not None and not svc.db.get_user_vehicle(normalized["vehicle_id"]):
                    raise ValueError("Unknown vehicle ID. Map the vehicle before importing.")
                if normalized["station_id"] and not svc.db.get_station(normalized["station_id"]):
                    raise ValueError("Unknown station ID. Map the station before importing.")
                if svc.db.find_duplicate_fill_up(
                    normalized["filled_at"],
                    normalized["station_name"],
                    normalized["litres"],
                    normalized["total_paid_sek"],
                    vehicle_id=normalized["vehicle_id"],
                    is_sample=sample,
                ):
                    skipped += 1
                    errors.append({"row": idx, "error": "duplicate"})
                    continue
                normalized["is_sample"] = sample
                if not dry_run:
                    svc.db.create_fill_up(normalized)
                imported += 1
            except (ValueError, sqlite3.IntegrityError) as exc:
                skipped += 1
                if len(errors) < 50:
                    errors.append({"row": idx, "error": str(exc)})
        return {"imported": 0 if dry_run else imported, "valid": imported, "skipped": skipped, "errors": errors}

    # ---- Vehicle Catalog & My Vehicle Endpoints ----

    @application.get("/api/vehicles/meta", tags=["vehicles"])
    async def vehicle_catalog_meta():
        return svc.get_vehicle_catalog_info()

    @application.get("/api/vehicles/makes", tags=["vehicles"])
    async def vehicle_makes(q: Optional[str] = Query(None, max_length=60)):
        return {"makes": svc.db.list_vehicle_makes(q=q)}

    @application.get("/api/vehicles/models", tags=["vehicles"])
    async def vehicle_models(
        make: str = Query(..., min_length=1, max_length=60),
        year: Optional[int] = Query(None, ge=1950, le=2030),
        q: Optional[str] = Query(None, max_length=60),
    ):
        return {"models": svc.db.list_vehicle_models(make, year=year, q=q)}

    @application.get("/api/vehicles/years", tags=["vehicles"])
    async def vehicle_years(
        make: str = Query(..., min_length=1, max_length=60),
        model: str = Query(..., min_length=1, max_length=100),
    ):
        return {"years": svc.db.list_vehicle_years(make, model)}

    @application.get("/api/vehicles/variants", tags=["vehicles"])
    async def vehicle_variants(
        make: str = Query(..., min_length=1, max_length=60),
        model: str = Query(..., min_length=1, max_length=100),
        year: Optional[int] = Query(None, ge=1950, le=2030),
        fuel: Optional[str] = Query(None, max_length=32),
    ):
        return {"variants": svc.db.list_vehicle_variants(make, model, year=year, fuel_type=fuel)}

    @application.get("/api/vehicles/search", tags=["vehicles"])
    async def vehicle_search(
        q: str = Query(..., min_length=2, max_length=80),
        fuel: Optional[str] = Query(None, max_length=32),
        limit: int = Query(25, ge=1, le=80),
    ):
        return {"results": svc.db.search_vehicle_catalog(q, fuel_type=fuel, limit=limit)}

    @application.get("/api/vehicles/catalog/{catalog_id}", tags=["vehicles"])
    async def vehicle_catalog_detail(catalog_id: int):
        item = svc.db.get_vehicle_catalog_item(catalog_id)
        if not item:
            raise HTTPException(status_code=404, detail="Vehicle not found in catalog")
        return item

    @application.post("/api/vehicles/import", tags=["vehicles"], dependencies=[Depends(require_admin)])
    async def vehicle_catalog_import(remote: bool = Query(False)):
        if remote:
            return await svc.sync_vehicle_catalog_remote()
        return svc.reload_vehicle_catalog_from_bundle()

    @application.get("/api/my-vehicles", tags=["vehicles"])
    async def my_vehicles_dashboard():
        return svc.get_my_vehicles_dashboard()

    @application.post("/api/my-vehicles", tags=["vehicles"], dependencies=[Depends(require_admin)])
    async def create_my_vehicle(payload: UserVehicleIn):
        data = payload.model_dump()
        sync_defaults = bool(data.pop("sync_app_defaults", True))
        try:
            return svc.save_user_vehicle(data, sync_app_defaults=sync_defaults)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @application.patch("/api/my-vehicles/{vehicle_id}", tags=["vehicles"], dependencies=[Depends(require_admin)])
    async def patch_my_vehicle(vehicle_id: int, payload: UserVehiclePatch):
        updates = payload.model_dump(exclude_unset=True)
        sync_defaults = bool(updates.pop("sync_app_defaults", True))
        updated = svc.update_user_vehicle_with_overrides(vehicle_id, updates, sync_app_defaults=sync_defaults)
        if not updated:
            raise HTTPException(status_code=404, detail="Saved vehicle not found")
        return updated

    @application.post("/api/my-vehicles/{vehicle_id}/activate", tags=["vehicles"], dependencies=[Depends(require_admin)])
    async def activate_my_vehicle(vehicle_id: int):
        updated = svc.activate_user_vehicle(vehicle_id, sync_app_defaults=True)
        if not updated:
            raise HTTPException(status_code=404, detail="Saved vehicle not found")
        return updated

    @application.delete("/api/my-vehicles/{vehicle_id}", tags=["vehicles"], dependencies=[Depends(require_admin)])
    async def delete_my_vehicle(vehicle_id: int):
        try:
            deleted = svc.db.delete_user_vehicle(vehicle_id)
        except VehicleHasFillUps as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Saved vehicle not found")
        return {"deleted": vehicle_id}

    @application.get("/api/my-vehicles/detour-check", tags=["vehicles"])
    async def detour_check(
        baseline_price: float = Query(..., gt=5, lt=60),
        target_price: float = Query(..., gt=5, lt=60),
        litres: float = Query(..., gt=1, le=200),
        cons_l_per_100km: float = Query(..., gt=0.5, le=35),
        extra_one_way_km: float = Query(..., ge=0, le=100),
    ):
        return compute_detour_check(
            baseline_price_sek=baseline_price,
            target_price_sek=target_price,
            fill_litres=litres,
            cons_l_per_100km=cons_l_per_100km,
            extra_one_way_km=extra_one_way_km,
        )

    application.include_router(build_ownership_router(svc, require_admin))
    application.include_router(build_sweden_router(svc, require_admin))

    if FRONTEND_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @application.get("/", include_in_schema=False)
        async def index():
            return FileResponse(str(FRONTEND_DIR / "index.html"))

    return application


app = create_app()
