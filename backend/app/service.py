from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Settings
from .db import Database
from .discounts import DEFAULT_DISCOUNT_PROFILE, evaluate_station_discount, infer_station_type
from .fuel_log import compute_fuel_analytics
from .history_analytics import (
    RANGE_TO_DAYS,
    build_annotated_events,
    compute_monthly_seasonality,
    compute_period_changes,
    compute_weekday_stats,
)
from .matcher import haversine_km, make_station_slug, match_existing_station, normalize_brand
from .models import FUEL_TYPES, PriceObservation, ProviderFetchResult, utcnow_iso
from .net import OutboundPolicyError, read_limited_text, safe_error_label, url_host_label, validate_outbound_url
from .ownership_db import OwnershipDB
from .providers.base import FuelProvider
from .sweden_coverage import SwedenCoverageDB
from .providers.benchmark_history import sync_eu_wob_d1, sync_macro_context, sync_okq8_b2b
from .providers.bensinstation_nu import BensinstationNuProvider
from .providers.google_places import GooglePlacesProvider, build_search_circles
from .providers.here_fuel import HereFuelProvider
from .providers.tomtom_places import TomTomPlacesProvider
from .vehicles import (
    CYCLE_LABELS,
    FUEL_TYPE_LABELS,
    compute_detour_check,
    compute_vehicle_metrics,
    fetch_and_write_cardata_catalog,
    get_catalog_meta,
    load_catalog_rows,
    resolve_effective_consumption,
    supported_fuels_for_type,
    tracker_fuel_for_vehicle,
)

DISCOUNTS_SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "discounts.json"

logger = logging.getLogger("fuel_tracker")

WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _street_label(address: str) -> str:
    if not address:
        return ""
    part = address.split(",")[0].strip()
    part = re.sub(r"\s+\d+[a-zA-Z]?$", "", part).strip()
    return part


def _display_name(brand: str, raw_name: str, address: str) -> str:
    name = (raw_name or "").strip()
    street = _street_label(address)
    if name.lower() == (brand or "").lower() or len(name) <= len(brand or "") + 2:
        if street:
            return f"{brand} · {street}"
    return name or brand


def _origin_key(lat: float, lon: float) -> str:
    return f"{lat:.4f},{lon:.4f}"


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _freshness_bucket(updated_at: str | None, fetched_at: str | None) -> tuple[str, float | None]:
    ref = _parse_iso(updated_at) or _parse_iso(fetched_at)
    if not ref:
        return "unknown", None
    age_h = max(0.0, (datetime.now(timezone.utc) - ref).total_seconds() / 3600.0)
    if age_h <= 2:
        return "fresh", round(age_h, 2)
    if age_h <= 24:
        return "today", round(age_h, 1)
    if age_h <= 72:
        return "recent", round(age_h, 1)
    return "stale", round(age_h, 1)


def _nav_links(lat: float, lon: float, google_uri: str | None = None) -> dict[str, str]:
    safe_g = google_uri if google_uri and google_uri.startswith(("https://", "http://")) else None
    return {
        "google": safe_g or f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}",
        "apple": f"https://maps.apple.com/?daddr={lat},{lon}&dirflg=d",
        "waze": f"https://waze.com/ul?ll={lat},{lon}&navigate=yes",
    }


def _sample_route_points_by_distance(
    coords: list[list[float]], max_points: int = 3
) -> list[tuple[float, float]]:
    """Sample evenly spaced (lat, lon) points along a GeoJSON polyline by cumulative road distance."""
    if not coords:
        return []
    if len(coords) == 1:
        return [(float(coords[0][1]), float(coords[0][0]))]
    cum: list[float] = [0.0]
    for i in range(1, len(coords)):
        d = haversine_km(coords[i - 1][1], coords[i - 1][0], coords[i][1], coords[i][0])
        cum.append(cum[-1] + d)
    total = cum[-1]
    if total <= 0 or max_points <= 1:
        return [(float(coords[0][1]), float(coords[0][0]))]
    targets = [total * i / (max_points - 1) for i in range(max_points)]
    points: list[tuple[float, float]] = []
    idx = 0
    for target in targets:
        while idx < len(cum) - 1 and cum[idx] < target:
            idx += 1
        points.append((float(coords[idx][1]), float(coords[idx][0])))
    return points


def _format_alert_message(event: dict[str, Any]) -> str:
    if event.get("message"):
        return str(event["message"])
    fuel_lbl = FUEL_TYPES.get(event["fuel_type"], {}).get("label", event["fuel_type"])
    return (
        f"TankKoll price alert: {event['station_name']} — "
        f"{fuel_lbl} at {float(event['price_sek']):.2f} kr/l ({event['provider']})"
    )


class FuelTrackerService:
    def __init__(self, settings: Settings, db: Database | None = None) -> None:
        self.settings = settings
        self.db = db or Database(settings.resolved_db_path)
        self.providers: dict[str, FuelProvider] = {
            "here_fuel": HereFuelProvider(
                settings.here_api_key,
                settings.here_monthly_limit,
                enabled=settings.here_enabled,
            ),
            "google_places": GooglePlacesProvider(
                settings.google_maps_api_key,
                settings.google_monthly_limit,
                history_allowed=settings.google_store_history,
            ),
            "bensinstation_nu": BensinstationNuProvider(city=settings.bensinstation_city),
            "tomtom_places": TomTomPlacesProvider(settings.tomtom_api_key, settings.tomtom_monthly_limit),
        }
        # Ephemeral in-memory price cache for providers where persistent storage is disallowed
        self._ephemeral_prices: dict[tuple[str, str, str], tuple[PriceObservation, float]] = {}
        self._refresh_lock = asyncio.Lock()
        self._alert_dispatch_lock = asyncio.Lock()
        self._last_manual_refresh: float = 0.0
        self._bg_task: asyncio.Task | None = None
        self._http_client: httpx.AsyncClient | None = None

        # Scheduler health & retry state
        self.scheduler_running: bool = False
        self.last_scheduler_tick: str | None = None
        self.last_scheduler_error: str | None = None
        self._consecutive_failures: dict[str, int] = defaultdict(int)
        self._next_retry_at: dict[str, float] = {}

        # Shared Nominatim rate limiter (min 1.1s between calls) & TTL cache
        self._nominatim_lock = asyncio.Lock()
        self._nominatim_last_call: float = 0.0
        self._nominatim_cache: dict[str, tuple[list[dict[str, Any]], float]] = {}
        self._nominatim_rev_cache: dict[str, tuple[dict[str, Any], float]] = {}

        self._seed_discount_rules()
        self._ensure_vehicle_catalog_loaded()
        self.ownership_db = OwnershipDB(self.db)
        self.sweden_db = SwedenCoverageDB(self.db)
        if self.settings.seed_sample_data:
            self._seed_sample_fill_ups()

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=8.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
            self._http_client = None

    def get_scheduler_status(self) -> dict[str, Any]:
        return {
            "scheduler_running": self.scheduler_running,
            "last_scheduler_tick": self.last_scheduler_tick,
            "last_scheduler_error": self.last_scheduler_error,
            "consecutive_failures": dict(self._consecutive_failures),
        }

    def _seed_sample_fill_ups(self) -> None:
        if self.db.list_fill_ups():
            return
        samples = [
            ("2026-08-18T17:10:00Z", "INGO · Olofdalsvägen", "INGO", "bensin_95", 84210, 51.4, 18.69, 0.0, 18.69, True, False, "Sample entry"),
            ("2026-09-06T11:30:00Z", "Preem · Örnäsvägen", "Preem", "bensin_95", 84890, 50.8, 18.54, 7.62, 18.39, True, False, "Sample · Preem member"),
            ("2026-09-22T18:05:00Z", "Circle K · Söndrumsvägen", "Circle K", "bensin_95", 85210, 22.0, 18.79, 3.30, 18.64, False, False, "Sample · partial top-up"),
            ("2026-10-05T15:40:00Z", "INGO · Sperlingholmsvägen", "INGO", "bensin_95", 85610, 31.2, 18.29, 0.0, 18.29, True, False, "Sample · closes partial"),
            ("2026-10-26T08:50:00Z", "Tanka · Kristinehedsvägen", "Tanka", "bensin_95", 86295, 51.9, 18.19, 5.19, 18.09, True, False, "Sample · CarPay"),
            ("2026-11-15T16:20:00Z", "INGO · Olofdalsvägen", "INGO", "bensin_95", 86980, 52.3, 18.14, 0.0, 18.14, True, False, "Sample entry"),
            ("2026-12-08T17:45:00Z", "OKQ8 · Olofdalsvägen", "OKQ8", "bensin_95", 87665, 51.6, 18.34, 0.0, 18.34, True, False, "Sample entry"),
            ("2026-12-27T13:15:00Z", "Preem · Örnäsvägen", "Preem", "bensin_95", 88320, 50.2, 18.34, 50.20, 17.34, True, False, "Sample · Preem 1 kr/l"),
        ]
        for dt, name, brand, ftype, odo, lit, pump, disc, eff, full, missed, note in samples:
            self.db.create_fill_up({
                "filled_at": dt,
                "station_name": name,
                "brand": brand,
                "fuel_type": ftype,
                "odometer_km": odo,
                "litres": lit,
                "pump_price_sek": pump,
                "discount_sek": disc,
                "effective_price_sek": eff,
                "total_paid_sek": round(lit * eff, 2),
                "is_full_tank": full,
                "missed_previous": missed,
                "notes": note,
                "is_sample": True,
            })

    def get_fuel_log_analytics(
        self,
        period: str = "all",
        start_date: str | None = None,
        end_date: str | None = None,
        vehicle_id: int | None = None,
    ) -> dict[str, Any]:
        # Pass ALL entries (scoped to vehicle if requested) so consumption intervals retain pre-period baselines (M03)
        all_entries = self.db.list_fill_ups(vehicle_id=vehicle_id)
        local_map = self.db.get_local_daily_avg_map()
        tank = float(self.get_user_settings().get("tank_size_l", 60.0))
        if vehicle_id is not None:
            veh = self.db.get_user_vehicle(vehicle_id)
            if veh and veh.get("tank_litres"):
                tank = float(veh["tank_litres"])
        return compute_fuel_analytics(
            all_entries,
            local_map,
            tank_size_l=tank,
            period=period,
            start_date=start_date,
            end_date=end_date,
        )

    def _seed_discount_rules(self) -> None:
        if not DISCOUNTS_SEED_PATH.is_file():
            raise RuntimeError(f"Discount seed file is missing: {DISCOUNTS_SEED_PATH}")
        if self.db.list_discount_rules():
            return
        rules = json.loads(DISCOUNTS_SEED_PATH.read_text(encoding="utf-8"))
        for r in rules:
            self.db.upsert_discount_rule(r)

    def get_discount_profile(self) -> dict[str, Any]:
        saved = self.db.get_setting("discount_profile", {})
        merged = dict(DEFAULT_DISCOUNT_PROFILE)
        merged["memberships"] = {**DEFAULT_DISCOUNT_PROFILE["memberships"], **(saved.get("memberships") or {})}
        merged["cards"] = {**DEFAULT_DISCOUNT_PROFILE["cards"], **(saved.get("cards") or {})}
        for k in (
            "circlek_visits_90d", "circlek_registered_date", "circlek_welcome_remaining",
            "ingo_free_litres", "tanka_bonus_balance_sek", "current_fuel_level_pct",
            "include_cashback_in_ranking",
        ):
            if k in saved:
                merged[k] = saved[k]
        return merged

    def update_discount_profile(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_discount_profile()
        if "memberships" in updates and isinstance(updates["memberships"], dict):
            cur["memberships"].update(updates["memberships"])
        if "cards" in updates and isinstance(updates["cards"], dict):
            cur["cards"].update(updates["cards"])
        for k in (
            "circlek_visits_90d", "circlek_registered_date", "circlek_welcome_remaining",
            "ingo_free_litres", "tanka_bonus_balance_sek", "current_fuel_level_pct",
            "include_cashback_in_ranking",
        ):
            if k in updates and updates[k] is not None:
                cur[k] = updates[k]
        self.db.set_setting("discount_profile", cur)
        return cur

    def get_fill_litres(
        self,
        tank_size_l: float | None = None,
        *,
        cfg: dict[str, Any] | None = None,
        profile: dict[str, Any] | None = None,
    ) -> float:
        resolved_cfg = cfg if cfg is not None else self.get_user_settings()
        tank = float(tank_size_l if tank_size_l is not None else resolved_cfg["tank_size_l"])
        prof = profile if profile is not None else self.get_discount_profile()
        lvl = max(0.0, min(95.0, float(prof.get("current_fuel_level_pct", 15.0))))
        return round(max(5.0, tank * (1.0 - lvl / 100.0)), 1)

    async def verify_discount_sources(self) -> list[dict[str, Any]]:
        urls = sorted({r.get("source_url") for r in self.db.list_discount_rules() if r.get("source_url")})
        results = []
        client = self._get_http_client()
        for url in urls:
            try:
                status, text = await read_limited_text(
                    client,
                    url,
                    headers={"User-Agent": "TankKoll/1.1 (discount check)"},
                    max_bytes=65536,
                    max_redirects=3,
                    require_https=self.settings.strict_outbound_urls,
                    resolve_dns=self.settings.strict_outbound_urls,
                )
                h = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()[:16] if status == 200 else None
                changed = self.db.record_discount_check(url, status, h)
                results.append({"source_url": url, "status": status, "changed": changed})
            except Exception as exc:
                err = safe_error_label(exc)
                self.db.record_discount_check(url, None, None, error=err)
                results.append({"source_url": url, "status": None, "changed": False, "error": err})
        return results

    async def ensure_road_distances(self, origin_lat: float | None = None, origin_lon: float | None = None) -> int:
        cfg = self.get_user_settings()
        olat = origin_lat if origin_lat is not None else cfg["origin_lat"]
        olon = origin_lon if origin_lon is not None else cfg["origin_lon"]
        okey = _origin_key(olat, olon)
        cached = self.db.get_road_distances(okey)
        stations = [s for s in self.db.list_stations() if s["id"] not in cached]
        if not stations:
            return 0
        coords = [(olon, olat)] + [(s["lon"], s["lat"]) for s in stations]
        coord_str = ";".join(f"{lon:.5f},{lat:.5f}" for lon, lat in coords)
        url = f"https://router.project-osrm.org/table/v1/driving/{coord_str}"
        try:
            resp = await self._get_http_client().get(url, params={"sources": "0", "annotations": "distance,duration"})
            if resp.status_code != 200:
                return 0
            data = resp.json()
            dists = (data.get("distances") or [[]])[0]
            durs = (data.get("durations") or [[]])[0]
            added = 0
            for idx, st in enumerate(stations, start=1):
                if idx < len(dists) and dists[idx] is not None:
                    self.db.upsert_road_distance(
                        okey, st["id"], dists[idx] / 1000.0, (durs[idx] or 0) / 60.0
                    )
                    added += 1
            return added
        except Exception as exc:
            logger.warning("OSRM road distance lookup failed (%s)", safe_error_label(exc))
            return 0

    def is_telegram_configured(self) -> bool:
        return bool(
            (self.settings.telegram_bot_token or "").strip()
            and (self.settings.telegram_chat_id or "").strip()
        )

    def has_notification_channel(self) -> bool:
        has_webhook = bool((self.get_user_settings(include_secrets=True).get("webhook_url") or "").strip())
        return self.is_telegram_configured() or has_webhook

    async def send_telegram_result(self, message: str) -> tuple[bool, str | None]:
        token = (self.settings.telegram_bot_token or "").strip()
        chat_id = (self.settings.telegram_chat_id or "").strip()
        if not token or not chat_id:
            return False, "telegram_not_configured"
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            client = self._get_http_client()
            resp = await client.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": message,
                    "disable_web_page_preview": True,
                },
                follow_redirects=False,
                timeout=8.0,
            )
            resp.raise_for_status()
            try:
                data = resp.json()
                if isinstance(data, dict) and data.get("ok") is False:
                    return False, "telegram_api_error"
            except ValueError:
                pass
            return True, None
        except Exception as exc:
            err = safe_error_label(exc, secrets=(token, chat_id))
            logger.warning("Telegram delivery failed (%s)", err)
            return False, err

    async def send_webhook_result(self, message: str) -> tuple[bool, str | None]:
        raw_url = (self.get_user_settings(include_secrets=True).get("webhook_url") or "").strip()
        if not raw_url:
            return False, "webhook_not_configured"
        try:
            url = validate_outbound_url(
                raw_url,
                require_https=self.settings.strict_outbound_urls,
                resolve_dns=self.settings.strict_outbound_urls,
            )
        except OutboundPolicyError as exc:
            return False, safe_error_label(exc)

        try:
            client = self._get_http_client()
            if "ntfy.sh" in url or url.endswith("/ntfy"):
                resp = await client.post(
                    url,
                    content=message.encode("utf-8"),
                    headers={"Title": "TankKoll Halmstad"},
                    follow_redirects=False,
                    timeout=8.0,
                )
            elif "discord.com/api/webhooks" in url:
                resp = await client.post(
                    url,
                    json={"content": message},
                    follow_redirects=False,
                    timeout=8.0,
                )
            else:
                resp = await client.post(
                    url,
                    json={"text": message, "source": "tankkoll-halmstad"},
                    follow_redirects=False,
                    timeout=8.0,
                )
            resp.raise_for_status()
            try:
                data = resp.json()
                if isinstance(data, dict) and data.get("ok") is False:
                    return False, "telegram_api_error"
            except ValueError:
                pass
            return True, None
        except Exception as exc:
            err = safe_error_label(exc)
            logger.warning("Webhook delivery failed (%s)", err)
            return False, err

    async def send_webhook(self, message: str) -> bool:
        ok, _ = await self.send_webhook_result(message)
        return ok

    def get_user_settings(self, *, include_secrets: bool = False) -> dict[str, Any]:
        defaults = {
            "origin_lat": self.settings.origin_lat,
            "origin_lon": self.settings.origin_lon,
            "origin_label": self.settings.origin_label,
            "tank_size_l": self.settings.tank_size_l,
            "consumption_l_per_100km": self.settings.consumption_l_per_100km,
            "default_fuel": "bensin_95",
            "max_distance_km": 15.0,
            "here_poll_interval_s": self.settings.here_poll_interval_s,
            "google_poll_interval_s": self.settings.google_poll_interval_s,
            "webhook_url": "",
        }
        data = self.db.get_all_settings(defaults)
        raw_webhook = (data.get("webhook_url") or "").strip()
        if not include_secrets:
            data.pop("webhook_url", None)
            data["webhook_configured"] = bool(raw_webhook)
            data["webhook_host"] = url_host_label(raw_webhook)
            data["telegram_configured"] = self.is_telegram_configured()
            data["here_enabled"] = bool(self.settings.here_enabled)
        return data

    def update_user_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "origin_lat", "origin_lon", "origin_label",
            "tank_size_l", "consumption_l_per_100km", "default_fuel",
            "max_distance_km", "here_poll_interval_s", "google_poll_interval_s",
            "webhook_url",
        }
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "webhook_url":
                if v is None:
                    continue
                cleaned = str(v).strip()
                if cleaned == "":
                    self.db.set_setting("webhook_url", "")
                else:
                    # Validate webhook destination before storing
                    validate_outbound_url(
                        cleaned,
                        require_https=self.settings.strict_outbound_urls,
                        resolve_dns=self.settings.strict_outbound_urls,
                    )
                    self.db.set_setting("webhook_url", cleaned)
                continue
            if v is not None:
                self.db.set_setting(k, v)
        return self.get_user_settings()

    def _prune_ephemeral(self) -> None:
        now = time.monotonic()
        expired = [k for k, (_, exp) in self._ephemeral_prices.items() if exp <= now]
        for k in expired:
            del self._ephemeral_prices[k]

    def effective_provider_budget(self, provider: FuelProvider) -> tuple[int | None, int | None]:
        budgets = self.sweden_db.get_source_settings()
        budget_key = {"google_places": "google", "here_fuel": "here", "tomtom_places": "tomtom"}.get(provider.name)
        monthly = provider.monthly_limit
        daily = None
        if budget_key:
            configured = budgets[f"{budget_key}_monthly_limit"]
            monthly = min(monthly, configured) if monthly is not None else configured
            daily = budgets.get(f"{budget_key}_daily_limit")
        return monthly, daily

    def _reserve_for_provider(self, provider: FuelProvider, calls: int) -> tuple[bool, str | None, str, str]:
        if provider.name == "here_fuel" and not self.settings.here_enabled:
            return False, "HERE Fuel Prices disabled (FUEL_HERE_ENABLED=false)", "", ""
        if not provider.is_configured():
            return False, "API key missing", "", ""
        monthly, daily = self.effective_provider_budget(provider)
        allowed, used, month, day = self.db.try_reserve_quota(
            provider.name, calls, monthly, daily_limit=daily
        )
        if not allowed:
            return False, f"Provider budget reached ({used}/{monthly} this month)", month, day
        return True, None, month, day

    async def refresh_provider(self, name: str) -> ProviderFetchResult:
        provider = self.providers.get(name)
        if not provider:
            return ProviderFetchResult(provider=name, ok=False, error="unknown_provider")
        if name == "here_fuel" and not self.settings.here_enabled:
            return ProviderFetchResult(
                provider=name,
                ok=False,
                skipped_reason="HERE Fuel Prices disabled (FUEL_HERE_ENABLED=false)",
            )
        est_calls = (
            len(
                build_search_circles(
                    self.settings.search_center_lat,
                    self.settings.search_center_lon,
                    self.settings.search_radius_m,
                )
            )
            if name == "google_places"
            else 1
        )
        allowed, reason, month, day = self._reserve_for_provider(provider, est_calls)
        if not allowed:
            return ProviderFetchResult(provider=name, ok=False, skipped_reason=reason)

        try:
            result = await provider.fetch(
                self.settings.search_center_lat,
                self.settings.search_center_lon,
                self.settings.search_radius_m,
                client=self._get_http_client(),
            )
        except Exception as exc:
            err = safe_error_label(exc)
            # Conservative: keep reservation because dispatch state is uncertain
            self.db.record_provider_outcome(
                name, latency_ms=0.0, ok=False, error=err, scope="local", month=month, day=day
            )
            self._record_provider_failure(name)
            return ProviderFetchResult(provider=name, ok=False, api_calls_dispatched=est_calls, error=err)

        # Release any demonstrably undispatched reserved calls (e.g. early abort before loop finished)
        dispatched = result.api_calls_dispatched if result.api_calls_dispatched else result.api_calls
        if 0 <= dispatched < est_calls:
            self.db.release_quota(name, est_calls - dispatched, month, day)

        stations_with_prices = sum(1 for s in result.stations if s.prices)
        self.db.record_provider_outcome(
            name,
            latency_ms=result.latency_ms,
            ok=result.ok,
            error=result.error,
            stations_returned=len(result.stations) or len(result.chain_prices),
            stations_with_prices=stations_with_prices,
            scope="local",
            month=month,
            day=day,
        )
        if result.ok:
            self._consecutive_failures[name] = 0
            self._next_retry_at.pop(name, None)
            if result.chain_prices:
                self.db.upsert_chain_prices(name, result.chain_prices)
            if result.stations:
                self._ingest_stations(provider, result.stations)
                self.sweden_db.sync_local_prices_into_sweden_layer()
            self.db.prune_stations_outside_radius(
                self.settings.search_center_lat,
                self.settings.search_center_lon,
                self.settings.search_radius_m / 1000.0,
            )
            self._evaluate_alerts()
            await self.dispatch_pending_alerts()
        else:
            self._record_provider_failure(name)
        return result

    def _record_provider_failure(self, name: str) -> None:
        self._consecutive_failures[name] += 1
        # Bounded exponential backoff: 5m, 10m, 20m, max 60m
        backoff_s = min(3600, 300 * (2 ** min(self._consecutive_failures[name] - 1, 4)))
        self._next_retry_at[name] = time.monotonic() + backoff_s

    def _ingest_stations(self, provider: FuelProvider, candidates: list[Any]) -> None:
        existing = self.db.list_stations()
        id_col = {
            "google_places": "google_place_id",
            "here_fuel": "here_id",
            "tomtom_places": "tomtom_id",
        }.get(provider.name)
        ttl_exp = time.monotonic() + self.settings.google_ephemeral_ttl_s

        for cand in candidates:
            if haversine_km(
                self.settings.search_center_lat,
                self.settings.search_center_lon,
                cand.lat,
                cand.lon,
            ) > (self.settings.search_radius_m / 1000.0):
                continue
            match = match_existing_station(
                existing,
                provider.name,
                cand.provider_id,
                cand.brand,
                cand.name,
                cand.address,
                cand.lat,
                cand.lon,
            )
            if match:
                station_id = match["id"]
                record = dict(match)
                # Never overwrite an existing non-empty provider ID with a different ID (M08)
                if id_col and cand.provider_id and not record.get(id_col):
                    record[id_col] = cand.provider_id
                if cand.google_maps_uri and not record.get("google_maps_uri"):
                    record["google_maps_uri"] = cand.google_maps_uri
                if cand.open_24x7 is not None:
                    record["open_24x7"] = cand.open_24x7
                if len(cand.address) > len(record.get("address", "")):
                    record["address"] = cand.address
                self.db.upsert_station(record)
                match.update(record)
            else:
                station_id = make_station_slug(cand.brand, cand.name, cand.lat, cand.lon)
                if any(s["id"] == station_id for s in existing):
                    station_id = f"{station_id}-{len(existing)}"
                record = {
                    "id": station_id,
                    "name": cand.name,
                    "brand": cand.brand,
                    "address": cand.address,
                    "lat": cand.lat,
                    "lon": cand.lon,
                    "open_24x7": cand.open_24x7,
                    "google_place_id": cand.provider_id if provider.name == "google_places" else None,
                    "here_id": cand.provider_id if provider.name == "here_fuel" else None,
                    "tomtom_id": cand.provider_id if provider.name == "tomtom_places" else None,
                    "google_maps_uri": cand.google_maps_uri,
                }
                self.db.upsert_station(record)
                existing.append(record)

            for obs in cand.prices:
                if provider.history_allowed and obs.history_allowed:
                    self.db.upsert_price(
                        station_id=station_id,
                        fuel_type=obs.fuel_type,
                        provider=obs.provider,
                        price_sek=obs.price_sek,
                        price_kind=obs.price_kind,
                        unit=obs.unit,
                        updated_at=obs.updated_at,
                        fetched_at=obs.fetched_at,
                        is_suspect=obs.is_suspect,
                        history_allowed=True,
                        raw_fuel_code=obs.raw_fuel_code,
                    )
                else:
                    self._ephemeral_prices[(station_id, obs.fuel_type, obs.provider)] = (obs, ttl_exp)

    async def search_sweden_locations(self, query: str) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if len(q) < 2:
            return []
        cache_key = q.lower()
        now_m = time.monotonic()
        cached = self._nominatim_cache.get(cache_key)
        if cached and cached[1] > now_m:
            return cached[0]

        async with self._nominatim_lock:
            # Re-check cache after acquiring lock
            now_m = time.monotonic()
            cached = self._nominatim_cache.get(cache_key)
            if cached and cached[1] > now_m:
                return cached[0]
            # Nominatim usage policy: max 1 request/sec globally
            elapsed = now_m - self._nominatim_last_call
            if self._nominatim_last_call > 0 and elapsed < 1.1:
                await asyncio.sleep(1.1 - elapsed)
            self._nominatim_last_call = time.monotonic()

            url = "https://nominatim.openstreetmap.org/search"
            params = {"q": q, "countrycodes": "se", "format": "json", "limit": "6"}
            try:
                r = await self._get_http_client().get(
                    url,
                    params=params,
                    headers={"User-Agent": "TankKoll/1.1 (self-hosted fuel price tracker)"},
                    timeout=8.0,
                )
                if r.status_code != 200:
                    return []
                out = []
                for item in r.json():
                    name = (item.get("name") or item.get("display_name", "").split(",")[0]).strip()
                    out.append({
                        "label": name,
                        "display_name": item.get("display_name", name),
                        "lat": float(item["lat"]),
                        "lon": float(item["lon"]),
                    })
                # Keep cache bounded
                if len(self._nominatim_cache) >= 100:
                    oldest_key = min(self._nominatim_cache, key=lambda k: self._nominatim_cache[k][1])
                    self._nominatim_cache.pop(oldest_key, None)
                self._nominatim_cache[cache_key] = (out, time.monotonic() + 600.0)
                return out
            except Exception as exc:
                logger.warning("Nominatim search failed (%s)", safe_error_label(exc))
                return []

    async def reverse_geocode_location(self, lat: float, lon: float) -> dict[str, Any]:
        """Reverse-geocode GPS coordinates to a concise Swedish place label."""
        cache_key = f"{round(lat, 3)}:{round(lon, 3)}"
        now_m = time.monotonic()
        cached = self._nominatim_rev_cache.get(cache_key)
        if cached and cached[1] > now_m:
            return cached[0]

        fallback = {"label": "My location", "display_name": f"{lat:.4f}, {lon:.4f}", "lat": lat, "lon": lon}
        async with self._nominatim_lock:
            now_m = time.monotonic()
            cached = self._nominatim_rev_cache.get(cache_key)
            if cached and cached[1] > now_m:
                return cached[0]
            elapsed = now_m - self._nominatim_last_call
            if self._nominatim_last_call > 0 and elapsed < 1.1:
                await asyncio.sleep(1.1 - elapsed)
            self._nominatim_last_call = time.monotonic()

            url = "https://nominatim.openstreetmap.org/reverse"
            params = {
                "lat": f"{lat:.5f}",
                "lon": f"{lon:.5f}",
                "format": "jsonv2",
                "zoom": "12",
                "addressdetails": "1",
            }
            try:
                r = await self._get_http_client().get(
                    url,
                    params=params,
                    headers={"User-Agent": "TankKoll/1.1 (self-hosted fuel price tracker)"},
                    timeout=8.0,
                )
                if r.status_code != 200:
                    return fallback
                data = r.json()
                addr = data.get("address") or {}
                label = (
                    addr.get("suburb")
                    or addr.get("neighbourhood")
                    or addr.get("village")
                    or addr.get("town")
                    or addr.get("city")
                    or addr.get("municipality")
                    or addr.get("county")
                    or (data.get("name") or "").strip()
                    or (data.get("display_name") or "").split(",")[0].strip()
                    or "My location"
                ).strip()[:60]
                out = {
                    "label": label or "My location",
                    "display_name": data.get("display_name") or f"{lat:.4f}, {lon:.4f}",
                    "lat": lat,
                    "lon": lon,
                }
                if len(self._nominatim_rev_cache) >= 100:
                    oldest_key = min(self._nominatim_rev_cache, key=lambda k: self._nominatim_rev_cache[k][1])
                    self._nominatim_rev_cache.pop(oldest_key, None)
                self._nominatim_rev_cache[cache_key] = (out, time.monotonic() + 600.0)
                return out
            except Exception as exc:
                logger.warning("Nominatim reverse geocode failed (%s)", safe_error_label(exc))
                return fallback

    def _find_remote_match(self, entries: list[dict[str, Any]], brand: str, lat: float, lon: float) -> dict[str, Any] | None:
        nb = (brand or "").strip().lower()
        for entry in entries:
            if nb and (entry.get("brand") or "").strip().lower() != nb:
                continue
            if haversine_km(lat, lon, entry["lat"], entry["lon"]) * 1000 <= 120:
                return entry
        return None

    async def lookup_remote_location(
        self, lat: float, lon: float, label: str, radius_m: int = 15000, use_google: bool = True
    ) -> dict[str, Any]:
        """On-demand travel lookup: 1 atomic HERE call (+ optional 1 atomic Google call)."""
        remote_entries: list[dict[str, Any]] = []
        calls_used: dict[str, int] = {}
        client = self._get_http_client()

        # 1. HERE Fuel Prices v3 (disabled by default via FUEL_HERE_ENABLED=false)
        here = self.providers.get("here_fuel")
        if self.settings.here_enabled and here and here.is_configured():
            ok, _, month, day = self._reserve_for_provider(here, 1)
            if ok:
                res = await here.fetch(lat, lon, radius_m, client=client)
                self.db.record_provider_outcome(
                    "here_fuel",
                    latency_ms=res.latency_ms,
                    ok=res.ok,
                    error=res.error,
                    scope="remote",
                    month=month,
                    day=day,
                )
                calls_used["here_fuel"] = res.api_calls_dispatched or res.api_calls
                if res.ok:
                    for st in res.stations:
                        if not st.prices:
                            continue
                        entry = self._find_remote_match(remote_entries, st.brand, st.lat, st.lon)
                        if entry is None:
                            slug = make_station_slug(st.brand, st.name, st.lat, st.lon)
                            entry = {
                                "id": f"remote-{slug}-{len(remote_entries)}",
                                "name": _display_name(st.brand, st.name, st.address),
                                "brand": st.brand,
                                "address": st.address,
                                "lat": st.lat,
                                "lon": st.lon,
                                "distance_km": round(haversine_km(lat, lon, st.lat, st.lon), 2),
                                "distance_source": "straight",
                                "open_24x7": st.open_24x7,
                                "station_type": infer_station_type({"brand": st.brand, "name": st.name, "open_24x7": st.open_24x7}),
                                "is_favourite": False,
                                "prices": {},
                                "all_observations": {},
                                "nav_links": _nav_links(st.lat, st.lon, st.google_maps_uri),
                            }
                            remote_entries.append(entry)
                        for obs in st.prices:
                            if obs.is_suspect:
                                continue
                            freshness, age_h = _freshness_bucket(obs.updated_at, obs.fetched_at)
                            o_dict = {
                                "provider": obs.provider,
                                "price_sek": obs.price_sek,
                                "price_kind": obs.price_kind,
                                "unit": obs.unit,
                                "updated_at": obs.updated_at,
                                "fetched_at": obs.fetched_at,
                                "is_suspect": obs.is_suspect,
                                "freshness": freshness,
                                "age_hours": age_h,
                            }
                            entry["prices"][obs.fuel_type] = o_dict
                            entry["all_observations"].setdefault(obs.fuel_type, []).append(o_dict)

        # 2. Optional 1 Google Nearby Search call (reuses GooglePlacesProvider & PriceObservation sanity bounds)
        google = self.providers.get("google_places")
        if use_google and isinstance(google, GooglePlacesProvider) and google.is_configured():
            ok, _, month, day = self._reserve_for_provider(google, 1)
            if ok:
                res = await google.fetch_circles([(lat, lon, float(radius_m))], client=client)
                dispatched = res.api_calls_dispatched or res.api_calls
                if 0 <= dispatched < 1:
                    self.db.release_quota("google_places", 1 - dispatched, month, day)
                self.db.record_provider_outcome(
                    "google_places",
                    latency_ms=res.latency_ms,
                    ok=res.ok,
                    error=res.error,
                    scope="remote",
                    month=month,
                    day=day,
                )
                calls_used["google_places"] = dispatched
                if res.ok:
                    for st in res.stations:
                        if not st.prices:
                            continue
                        entry = self._find_remote_match(remote_entries, st.brand, st.lat, st.lon)
                        if entry is None:
                            slug = make_station_slug(st.brand, st.name, st.lat, st.lon)
                            entry = {
                                "id": f"remote-{slug}-{len(remote_entries)}",
                                "name": _display_name(st.brand, st.name, st.address),
                                "brand": st.brand,
                                "address": st.address,
                                "lat": st.lat,
                                "lon": st.lon,
                                "distance_km": round(haversine_km(lat, lon, st.lat, st.lon), 2),
                                "distance_source": "straight",
                                "open_24x7": st.open_24x7,
                                "station_type": infer_station_type({"brand": st.brand, "name": st.name, "open_24x7": st.open_24x7}),
                                "is_favourite": False,
                                "prices": {},
                                "all_observations": {},
                                "nav_links": _nav_links(st.lat, st.lon, st.google_maps_uri),
                            }
                            remote_entries.append(entry)
                        for obs in st.prices:
                            if obs.is_suspect:
                                continue
                            freshness, age_h = _freshness_bucket(obs.updated_at, obs.fetched_at)
                            o_dict = {
                                "provider": obs.provider,
                                "price_sek": obs.price_sek,
                                "price_kind": obs.price_kind,
                                "unit": obs.unit,
                                "updated_at": obs.updated_at,
                                "fetched_at": obs.fetched_at,
                                "is_suspect": obs.is_suspect,
                                "freshness": freshness,
                                "age_hours": age_h,
                            }
                            entry["prices"].setdefault(obs.fuel_type, o_dict)
                            entry["all_observations"].setdefault(obs.fuel_type, []).append(o_dict)

        # Compute per-fuel discounts so remote diesel/E85/HVO never reuse petrol discounts (M10)
        rules = self.db.list_discount_rules()
        prof = self.get_discount_profile()
        fill_l = self.get_fill_litres(profile=prof)
        for entry in remote_entries:
            discounts_by_fuel: dict[str, dict[str, Any]] = {}
            for fkey, p_obs in entry["prices"].items():
                if not p_obs.get("is_suspect"):
                    discounts_by_fuel[fkey] = evaluate_station_discount(
                        entry, fkey, p_obs["price_sek"], fill_l, rules, prof
                    )
            entry["discounts_by_fuel"] = discounts_by_fuel
            if "bensin_95" in discounts_by_fuel:
                entry["discount"] = discounts_by_fuel["bensin_95"]

        remote_entries.sort(key=lambda x: x["distance_km"])
        return {
            "label": label,
            "lat": lat,
            "lon": lon,
            "calls_used": calls_used,
            "count": len(remote_entries),
            "stations": remote_entries,
        }

    async def refresh_all(self, providers: list[str] | None = None, manual: bool = False) -> dict[str, Any]:
        if manual:
            elapsed = time.monotonic() - self._last_manual_refresh
            if self._last_manual_refresh > 0 and elapsed < self.settings.manual_refresh_cooldown_s:
                wait_s = int(self.settings.manual_refresh_cooldown_s - elapsed) + 1
                return {
                    "ok": False,
                    "cooldown_s": wait_s,
                    "message": f"Wait {wait_s} s before the next manual refresh.",
                    "results": {},
                }
        async with self._refresh_lock:
            if manual:
                self._last_manual_refresh = time.monotonic()
            default_targets = ["google_places", "bensinstation_nu", "tomtom_places"]
            if self.settings.here_enabled:
                default_targets.insert(0, "here_fuel")
            targets = providers or default_targets
            results: dict[str, Any] = {}
            any_stations_ok = False
            for name in targets:
                res = await self.refresh_provider(name)
                if res.ok and res.stations:
                    any_stations_ok = True
                results[name] = {
                    "ok": res.ok,
                    "api_calls": res.api_calls_dispatched or res.api_calls,
                    "latency_ms": round(res.latency_ms, 1),
                    "stations": len(res.stations),
                    "with_prices": sum(1 for s in res.stations if s.prices),
                    "chain_prices": len(res.chain_prices),
                    "error": res.error,
                    "skipped_reason": res.skipped_reason,
                }
            if any_stations_ok:
                await self.ensure_road_distances()
            return {"ok": True, "refreshed_at": utcnow_iso(), "results": results}

    def submit_manual_report(
        self, station_id: str, fuel_type: str, price_sek: float
    ) -> dict[str, Any]:
        if fuel_type not in FUEL_TYPES:
            raise ValueError(f"Invalid fuel type: {fuel_type}")
        st = self.db.get_station(station_id)
        if not st:
            raise ValueError("Station not found")
        obs = PriceObservation(
            fuel_type=fuel_type,
            price_sek=float(price_sek),
            provider="manual",
            price_kind="manual",
            updated_at=utcnow_iso(),
            unit=FUEL_TYPES[fuel_type]["unit"].replace("kr/", ""),
            history_allowed=True,
        )
        self.db.upsert_price(
            station_id=station_id,
            fuel_type=fuel_type,
            provider="manual",
            price_sek=obs.price_sek,
            price_kind="manual",
            unit=obs.unit,
            updated_at=obs.updated_at,
            fetched_at=obs.fetched_at,
            is_suspect=obs.is_suspect,
            history_allowed=True,
        )
        self._evaluate_alerts()
        return {
            "station_id": station_id,
            "station_name": st["name"],
            "fuel_type": fuel_type,
            "price_sek": obs.price_sek,
            "is_suspect": obs.is_suspect,
            "updated_at": obs.updated_at,
        }

    def _collect_all_prices(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        self._prune_ephemeral()
        grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))

        for row in self.db.get_persisted_prices():
            freshness, age_h = _freshness_bucket(row["updated_at"], row["fetched_at"])
            grouped[row["station_id"]][row["fuel_type"]].append({
                "provider": row["provider"],
                "price_sek": row["price_sek"],
                "price_kind": row["price_kind"],
                "unit": row["unit"],
                "updated_at": row["updated_at"],
                "fetched_at": row["fetched_at"],
                "is_suspect": bool(row["is_suspect"]),
                "history_allowed": bool(row["history_allowed"]),
                "freshness": freshness,
                "age_hours": age_h,
            })

        for (sid, ftype, _prov), (obs, _) in self._ephemeral_prices.items():
            freshness, age_h = _freshness_bucket(obs.updated_at, obs.fetched_at)
            grouped[sid][ftype].append({
                "provider": obs.provider,
                "price_sek": obs.price_sek,
                "price_kind": obs.price_kind,
                "unit": obs.unit,
                "updated_at": obs.updated_at,
                "fetched_at": obs.fetched_at,
                "is_suspect": obs.is_suspect,
                "history_allowed": False,
                "freshness": freshness,
                "age_hours": age_h,
            })
        return grouped

    @staticmethod
    def _pick_best_price(observations: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not observations:
            return None
        kind_rank = {"manual": 0, "pump": 1, "crowdsourced": 2, "recommended": 3}

        def score(o: dict[str, Any]) -> tuple:
            suspect_pen = 1 if o["is_suspect"] else 0
            k_rank = kind_rank.get(o["price_kind"], 4)
            ts = _parse_iso(o.get("updated_at") or o.get("fetched_at"))
            age_s = (datetime.now(timezone.utc) - ts).total_seconds() if ts else 1e9
            return (suspect_pen, k_rank, age_s)

        return min(observations, key=score)

    def _build_snapshot(
        self,
        *,
        origin_lat: float | None = None,
        origin_lon: float | None = None,
        tank_size_l: float | None = None,
        consumption_l_per_100km: float | None = None,
    ) -> dict[str, Any]:
        """Load shared DB inputs once per request (L01, L02)."""
        cfg = self.get_user_settings()
        olat = origin_lat if origin_lat is not None else cfg["origin_lat"]
        olon = origin_lon if origin_lon is not None else cfg["origin_lon"]
        tank = tank_size_l if tank_size_l is not None else cfg["tank_size_l"]
        cons = consumption_l_per_100km if consumption_l_per_100km is not None else cfg["consumption_l_per_100km"]
        profile = self.get_discount_profile()
        fill_l = self.get_fill_litres(tank, cfg=cfg, profile=profile)
        return {
            "cfg": cfg,
            "olat": olat,
            "olon": olon,
            "tank": tank,
            "cons": cons,
            "prices_map": self._collect_all_prices(),
            "road_map": self.db.get_road_distances(_origin_key(olat, olon)),
            "rules": self.db.list_discount_rules(),
            "profile": profile,
            "fill_l": fill_l,
            "raw_stations": self.db.list_stations(),
        }

    def list_stations(
        self,
        fuel: str | None = None,
        brand: str | None = None,
        max_distance_km: float | None = None,
        max_price: float | None = None,
        freshness: str | None = None,
        favourite_only: bool = False,
        only_with_price: bool = False,
        sort: str = "price",
        origin_lat: float | None = None,
        origin_lon: float | None = None,
        tank_size_l: float | None = None,
        consumption_l_per_100km: float | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        snap = snapshot or self._build_snapshot(
            origin_lat=origin_lat,
            origin_lon=origin_lon,
            tank_size_l=tank_size_l,
            consumption_l_per_100km=consumption_l_per_100km,
        )
        olat = snap["olat"]
        olon = snap["olon"]
        cons = snap["cons"]
        prices_map = snap["prices_map"]
        road_map = snap["road_map"]
        rules = snap["rules"]
        profile = snap["profile"]
        fill_l = snap["fill_l"]
        out: list[dict[str, Any]] = []

        for st in snap["raw_stations"]:
            if brand and brand.lower() != "all" and st["brand"].lower() != brand.lower():
                continue
            if favourite_only and not st["is_favourite"]:
                continue
            rd = road_map.get(st["id"])
            straight_km = round(haversine_km(olat, olon, st["lat"], st["lon"]), 2)
            dist_km = rd["road_km"] if rd else straight_km
            dist_source = "road" if rd else "straight"
            drive_min = rd["duration_min"] if rd else None
            if max_distance_km is not None and dist_km > max_distance_km:
                continue

            st_prices_raw = prices_map.get(st["id"], {})
            best_by_fuel: dict[str, dict[str, Any]] = {}
            for fkey, obs_list in st_prices_raw.items():
                best = self._pick_best_price(obs_list)
                if best:
                    best_by_fuel[fkey] = best

            selected = best_by_fuel.get(fuel) if fuel else None
            if only_with_price and fuel and (not selected or selected["is_suspect"]):
                continue
            if max_price is not None and fuel:
                if not selected or selected["price_sek"] > max_price:
                    continue
            if freshness and freshness != "all" and fuel:
                if not selected:
                    continue
                allowed_fresh = {
                    "fresh": {"fresh"},
                    "today": {"fresh", "today"},
                    "recent": {"fresh", "today", "recent"},
                }.get(freshness, {"fresh", "today", "recent", "stale", "unknown"})
                if selected["freshness"] not in allowed_fresh:
                    continue

            discount_info = None
            drive_cost = None
            total_cost = None
            if selected and not selected["is_suspect"]:
                discount_info = evaluate_station_discount(
                    st, fuel or "bensin_95", selected["price_sek"], fill_l, rules, profile
                )
                round_trip_km = dist_km * 2.0
                extra_litres = round_trip_km * (cons / 100.0)
                drive_cost = round(extra_litres * discount_info["effective_price_sek"], 2)
                total_cost = round(discount_info["ranking_total_sek"] + drive_cost, 2)

            disp_name = _display_name(st["brand"], st["name"], st["address"])
            out.append({
                "id": st["id"],
                "name": disp_name,
                "raw_name": st["name"],
                "brand": st["brand"],
                "address": st["address"],
                "lat": st["lat"],
                "lon": st["lon"],
                "distance_km": dist_km,
                "straight_km": straight_km,
                "distance_source": dist_source,
                "drive_min": drive_min,
                "station_type": infer_station_type(st),
                "open_24x7": bool(st["open_24x7"]) if st["open_24x7"] is not None else None,
                "is_favourite": bool(st["is_favourite"]),
                "selected_fuel": fuel,
                "selected_price": selected,
                "discount": discount_info,
                "drive_cost_sek": drive_cost,
                "total_refuel_cost_sek": total_cost,
                "prices": best_by_fuel,
                "all_observations": {k: v for k, v in st_prices_raw.items()},
                "nav_links": _nav_links(st["lat"], st["lon"], st.get("google_maps_uri")),
            })

        if sort == "distance":
            out.sort(key=lambda s: s["distance_km"])
        elif sort == "net_cost":
            out.sort(key=lambda s: (s["total_refuel_cost_sek"] is None, s["total_refuel_cost_sek"] or 99999, s["distance_km"]))
        elif sort == "updated":
            def upd_key(s: dict[str, Any]) -> float:
                sp = s.get("selected_price")
                dt = _parse_iso(sp.get("updated_at") or sp.get("fetched_at")) if sp else None
                return -dt.timestamp() if dt else 0
            out.sort(key=upd_key)
        else:  # lowest effective kr/l
            out.sort(key=lambda s: (
                s["selected_price"] is None or s["selected_price"]["is_suspect"],
                (s["discount"]["effective_price_sek"] if s.get("discount") else (s["selected_price"]["price_sek"] if s["selected_price"] else 999)),
                s["distance_km"],
            ))
        return out

    def get_station_detail(self, station_id: str, *, include_history: bool = True) -> dict[str, Any] | None:
        all_st = self.list_stations()
        st = next((x for x in all_st if x["id"] == station_id), None)
        if not st:
            return None
        if include_history:
            history = {}
            for fkey in FUEL_TYPES:
                pts = self.db.get_price_history(fkey, days=30, station_id=station_id)
                if pts:
                    history[fkey] = pts
            st["history"] = history
        return st

    def _compute_delta(self, fuel_type: str, current_avg: float | None, hours: int) -> float | None:
        if current_avg is None:
            return None
        pts = self.db.get_price_history(fuel_type, days=max(1, (hours // 24) + 2))
        if not pts:
            return None
        target = datetime.now(timezone.utc) - timedelta(hours=hours)
        window = []
        for p in pts:
            dt = _parse_iso(p["recorded_at"])
            if dt and abs((dt - target).total_seconds()) <= max(6 * 3600, hours * 360):
                window.append(p["price_sek"])
        if not window:
            return None
        past_avg = sum(window) / len(window)
        return round(current_avg - past_avg, 2)

    def get_dashboard(self) -> dict[str, Any]:
        # Single request-scoped snapshot avoids reconstructing station data 5× (L01, L02)
        snap = self._build_snapshot()
        cfg = snap["cfg"]
        b95 = self.list_stations(fuel="bensin_95", only_with_price=True, sort="price", snapshot=snap)
        dsl = self.list_stations(fuel="diesel", only_with_price=True, sort="price", snapshot=snap)
        e85 = self.list_stations(fuel="e85", only_with_price=True, sort="price", snapshot=snap)
        hvo = self.list_stations(fuel="hvo100", only_with_price=True, sort="price", snapshot=snap)
        all_stations = self.list_stations(sort="distance", snapshot=snap)

        def summary(items: list[dict[str, Any]], fkey: str, max_km: float | None = None) -> dict[str, Any]:
            if not items:
                return {"cheapest": None, "average": None, "count": 0, "delta_24h": None, "delta_7d": None}
            local_items = [x for x in items if max_km is None or x["distance_km"] <= max_km]
            scoped = local_items if local_items else items
            fresh_items = [x for x in scoped if x["selected_price"]["freshness"] in ("fresh", "today", "recent")]
            pool = fresh_items if fresh_items else scoped
            vals = [x["selected_price"]["price_sek"] for x in pool]
            eff_vals = [x["discount"]["effective_price_sek"] if x.get("discount") else x["selected_price"]["price_sek"] for x in pool]
            avg = round(sum(vals) / len(vals), 2)
            top = min(pool, key=lambda x: x["discount"]["effective_price_sek"] if x.get("discount") else x["selected_price"]["price_sek"])
            return {
                "cheapest": {
                    "station_id": top["id"],
                    "name": top["name"],
                    "brand": top["brand"],
                    "distance_km": top["distance_km"],
                    "distance_source": top["distance_source"],
                    "price_sek": top["selected_price"]["price_sek"],
                    "effective_price_sek": top["discount"]["effective_price_sek"] if top.get("discount") else top["selected_price"]["price_sek"],
                    "discount_per_litre_sek": top["discount"]["discount_per_litre_sek"] if top.get("discount") else 0.0,
                    "campaign_label": top["discount"]["campaign_label"] if top.get("discount") else None,
                    "campaign_expires": top["discount"]["campaign_expires"] if top.get("discount") else None,
                    "provider": top["selected_price"]["provider"],
                    "price_kind": top["selected_price"]["price_kind"],
                    "updated_at": top["selected_price"]["updated_at"],
                    "freshness": top["selected_price"]["freshness"],
                    "age_hours": top["selected_price"]["age_hours"],
                },
                "average": avg,
                "min": min(eff_vals),
                "max": max(vals),
                "count": len(items),
                "delta_24h": self._compute_delta(fkey, avg, 24),
                "delta_7d": self._compute_delta(fkey, avg, 24 * 7),
            }

        best_stop = self.calculate_savings(fuel=cfg.get("default_fuel", "bensin_95"), snapshot=snap)

        usage = self.db.get_usage_summary()
        last_success_dates = [
            v.get("last_local_success_at") or v.get("last_success_at")
            for v in usage.values()
            if v.get("last_local_success_at") or v.get("last_success_at")
        ]
        last_updated = max(last_success_dates) if last_success_dates else None

        brands = sorted({s["brand"] for s in all_stations if s.get("brand")})

        return {
            "app_name": self.settings.app_name,
            "origin": {
                "label": cfg["origin_label"],
                "lat": cfg["origin_lat"],
                "lon": cfg["origin_lon"],
            },
            "last_updated": last_updated,
            "total_stations": len(all_stations),
            "brands": brands,
            "fuels": {
                "bensin_95": summary(b95, "bensin_95", max_km=10.0),
                "diesel": summary(dsl, "diesel", max_km=10.0),
                "e85": summary(e85, "e85", max_km=10.0),
                "hvo100": summary(hvo, "hvo100"),
            },
            "chain_prices": self.db.get_chain_prices(),
            "recent_alerts": self.db.list_alert_events(limit=5),
            "best_stop": best_stop.get("best_net"),
            "fill_litres": snap["fill_l"],
            "settings": cfg,
            "discount_profile": snap["profile"],
            "scheduler": self.get_scheduler_status(),
        }

    def get_history_analysis(self, fuel_type: str = "bensin_95", days: int = 30, station_id: str | None = None) -> dict[str, Any]:
        rows = self.db.get_price_history(fuel_type, days=days, station_id=station_id)
        buckets: dict[str, list[float]] = defaultdict(list)
        by_weekday: dict[int, list[float]] = defaultdict(list)
        for r in rows:
            dt = _parse_iso(r["recorded_at"])
            if not dt:
                continue
            day_key = dt.strftime("%Y-%m-%d %H:00") if days <= 3 else dt.strftime("%Y-%m-%d")
            buckets[day_key].append(r["price_sek"])
            by_weekday[dt.weekday()].append(r["price_sek"])

        series = [
            {
                "t": k,
                "avg": round(sum(v) / len(v), 2),
                "min": round(min(v), 2),
                "max": round(max(v), 2),
                "samples": len(v),
            }
            for k, v in sorted(buckets.items())
        ]
        unique_days = {k[:10] for k in buckets.keys()}
        cheapest_day = None
        weekday_avgs = []
        if by_weekday:
            for d in range(7):
                if d in by_weekday:
                    weekday_avgs.append({
                        "weekday": d,
                        "label": WEEKDAYS_EN[d],
                        "avg": round(sum(by_weekday[d]) / len(by_weekday[d]), 2),
                        "samples": len(by_weekday[d]),
                    })
            if len(unique_days) >= 7 and weekday_avgs:
                cheapest_day = min(weekday_avgs, key=lambda x: x["avg"])

        return {
            "fuel_type": fuel_type,
            "days": days,
            "station_id": station_id,
            "sample_count": len(rows),
            "unique_days": len(unique_days),
            "series": series,
            "weekday_avgs": weekday_avgs,
            "cheapest_day": cheapest_day,
            "note": "Price history stored locally in SQLite (HERE, Google Places, bensinstation.nu, and manual reports).",
        }

    async def sync_benchmarks(self, *, force: bool = False) -> dict[str, Any]:
        """Synchronize EU WOB D1, OKQ8 B2B history, Brent crude, and USD/SEK macro context."""
        http = self._get_http_client()
        strict = self.settings.strict_outbound_urls
        d1_res = await sync_eu_wob_d1(self.db, client=http, force=force, strict_urls=strict)
        okq8_res = await sync_okq8_b2b(self.db, client=http, force=force, strict_urls=strict)
        macro_res = await sync_macro_context(self.db, client=http, force=force, strict_urls=strict)
        return {
            "ok": bool(d1_res.get("ok") or okq8_res.get("ok")),
            "eu_wob_d1": d1_res,
            "okq8_b2b": okq8_res,
            "macro": macro_res,
        }

    def get_history_dashboard(
        self,
        fuel_type: str = "bensin_95",
        range_key: str = "1y",
        weekday_period: str = "3y",
        station_id: str | None = None,
    ) -> dict[str, Any]:
        """Return strictly separated local pump, national benchmark, tax, event, and seasonality data."""
        rk = range_key.lower() if range_key.lower() in RANGE_TO_DAYS else "1y"
        days = RANGE_TO_DAYS[rk]
        now_dt = datetime.now(timezone.utc)
        since_date = (now_dt - timedelta(days=days)).strftime("%Y-%m-%d") if rk != "all" else "2005-01-01"

        cfg = self.get_user_settings()
        tank_size_l = float(cfg.get("tank_size_l", 60.0))

        # 1. Live local Halmstad pump summary (exclude suspect rows)
        local_live_prices: list[float] = []
        latest_local_ts: str | None = None
        for r in self.db.get_persisted_prices():
            if r["fuel_type"] != fuel_type or r.get("is_suspect") or r.get("price_kind") != "pump":
                continue
            local_live_prices.append(float(r["price_sek"]))
            ts = r.get("fetched_at") or r.get("updated_at")
            if ts and (not latest_local_ts or ts > latest_local_ts):
                latest_local_ts = ts
        local_live_prices.sort()
        local_summary = None
        if local_live_prices:
            n = len(local_live_prices)
            mid = n // 2
            med = local_live_prices[mid] if n % 2 == 1 else (local_live_prices[mid - 1] + local_live_prices[mid]) / 2.0
            local_summary = {
                "min": round(local_live_prices[0], 2),
                "median": round(med, 2),
                "avg": round(sum(local_live_prices) / n, 2),
                "max": round(local_live_prices[-1], 2),
                "count": n,
                "latest_at": latest_local_ts,
            }

        # 2. Separate benchmark & local time series
        okq8_full = self.db.get_benchmark_series(fuel_type, source="okq8_b2b")
        wob_full = self.db.get_benchmark_series(fuel_type, source="eu_wob_d1")
        local_daily = self.db.get_local_pump_history_daily(fuel_type, since_date=since_date, station_id=station_id)
        local_daily_full = self.db.get_local_pump_history_daily(fuel_type, station_id=station_id)
        fill_ups = self.db.get_fill_ups_for_chart(fuel_type, since_date=since_date)

        # Downsample very long daily series slightly for snappy chart rendering on 3y/5y/all
        okq8_win = [r for r in okq8_full if r["obs_date"] >= since_date]
        wob_win = [r for r in wob_full if r["obs_date"] >= since_date]

        def _downsample(pts: list[dict[str, Any]], max_pts: int = 450) -> list[dict[str, Any]]:
            if len(pts) <= max_pts:
                return pts
            step = max(1, len(pts) // max_pts)
            out = pts[::step]
            if out[-1]["obs_date"] != pts[-1]["obs_date"]:
                out.append(pts[-1])
            return out

        # 3. Primary reference series for period deltas & anomaly detection
        ref_full = okq8_full if okq8_full else wob_full
        ref_source = "okq8_b2b" if okq8_full else ("eu_wob_d1" if wob_full else "none")
        period_changes = compute_period_changes(ref_full, ref_source)

        # Latest national reference (prefer EU WOB for 95/diesel comparison label, keep OKQ8 too)
        latest_okq8 = okq8_full[-1] if okq8_full else None
        latest_wob = wob_full[-1] if wob_full else None
        national_ref = None
        if latest_wob:
            national_ref = {
                "source": "eu_wob_d1",
                "label": "SE avg (EU WOB)",
                "price_sek": round(float(latest_wob["price_sek"]), 2),
                "obs_date": latest_wob["obs_date"],
                "tax_share_pct": latest_wob.get("tax_share_pct"),
                "price_excl_vat_sek": latest_wob.get("price_excl_vat_sek"),
                "delta_vs_local_median": (
                    round(local_summary["median"] - float(latest_wob["price_sek"]), 2)
                    if local_summary else None
                ),
            }
        elif latest_okq8:
            national_ref = {
                "source": "okq8_b2b",
                "label": "OKQ8 B2B list",
                "price_sek": round(float(latest_okq8["price_sek"]), 2),
                "obs_date": latest_okq8["obs_date"],
                "tax_share_pct": None,
                "price_excl_vat_sek": latest_okq8.get("price_excl_vat_sek"),
                "delta_vs_local_median": (
                    round(local_summary["median"] - float(latest_okq8["price_sek"]), 2)
                    if local_summary else None
                ),
            }

        # 4. Macro context + curated events + anomaly detection
        brent_full = self.db.get_macro_series("brent_usd")
        fx_full = self.db.get_macro_series("usd_sek")
        event_bundle = build_annotated_events(
            fuel_type=fuel_type,
            range_key=rk,
            since_date=since_date,
            ref_points=ref_full,
            brent_series=brent_full,
            fx_series=fx_full,
        )

        # 5. Timing & seasonality
        wp_days = RANGE_TO_DAYS.get(weekday_period.lower(), 365 * 3)
        weekday_okq8 = compute_weekday_stats(
            okq8_full,
            source_name="okq8_b2b",
            tank_size_l=tank_size_l,
            period_days=wp_days,
            exclude_jumps=True,
        )
        local_as_bench = [{"obs_date": r["day"], "price_sek": r["avg_price"]} for r in local_daily_full]
        weekday_local = compute_weekday_stats(
            local_as_bench,
            source_name="local_pump",
            tank_size_l=tank_size_l,
            period_days=wp_days,
            exclude_jumps=True,
        )
        seasonality_src = wob_full if len(wob_full) >= 150 else okq8_full
        seasonality_name = "eu_wob_d1" if len(wob_full) >= 150 else "okq8_b2b"
        seasonality = compute_monthly_seasonality(seasonality_src, source_name=seasonality_name)

        # 6. Freshness & caveats
        sync_states = {r["source"]: r for r in self.db.get_benchmark_sync_state()}
        caveats: list[str] = []
        if fuel_type == "bensin_98":
            caveats.append("OKQ8 B2B list for Bensin 98 typically runs ~0.30 kr/l above Halmstad pump prices and Preem list prices.")
        if fuel_type == "hvo100":
            caveats.append("OKQ8 HVO100 list prices vary noticeably vs. Preem and local pumps (avg +0.25 kr/l in 2026).")
        if latest_wob and latest_okq8 and latest_wob["obs_date"] < latest_okq8["obs_date"]:
            caveats.append(f"EU WOB reports Mondays (latest {latest_wob['obs_date']}) and can lag mid-week tax jumps; OKQ8 B2B updates weekdays after 13:00.")

        return {
            "fuel_type": fuel_type,
            "range": rk,
            "since_date": since_date,
            "tank_size_l": tank_size_l,
            "local_summary": local_summary,
            "national_ref": national_ref,
            "latest_okq8": (
                {
                    "price_sek": round(float(latest_okq8["price_sek"]), 2),
                    "price_excl_vat_sek": latest_okq8.get("price_excl_vat_sek"),
                    "obs_date": latest_okq8["obs_date"],
                }
                if latest_okq8 else None
            ),
            "series": {
                "okq8_b2b": [
                    {
                        "d": r["obs_date"],
                        "p": round(float(r["price_sek"]), 3),
                        "net": round(float(r["price_excl_vat_sek"]), 3) if r.get("price_excl_vat_sek") is not None else None,
                    }
                    for r in _downsample(okq8_win, 500)
                ],
                "eu_wob_d1": [
                    {
                        "d": r["obs_date"],
                        "p": round(float(r["price_sek"]), 3),
                        "net": round(float(r["price_excl_vat_sek"]), 3) if r.get("price_excl_vat_sek") is not None else None,
                        "tax_pct": r.get("tax_share_pct"),
                    }
                    for r in _downsample(wob_win, 400)
                ],
                "local_pump": [
                    {
                        "d": r["day"],
                        "avg": r["avg_price"],
                        "min": r["min_price"],
                        "max": r["max_price"],
                        "n": r["samples"],
                    }
                    for r in local_daily
                ],
                "fill_ups": fill_ups,
            },
            "period_changes": period_changes,
            "events": event_bundle["events"],
            "event_counts": {
                "curated": event_bundle["curated_count"],
                "anomalies": event_bundle["anomaly_count"],
            },
            "timing": {
                "weekday_period": weekday_period,
                "weekday_okq8": weekday_okq8,
                "weekday_local": weekday_local,
                "seasonality": seasonality,
            },
            "sources": {
                "eu_wob_d1": sync_states.get("eu_wob_d1"),
                "okq8_b2b": sync_states.get("okq8_b2b"),
                "brent_usd": sync_states.get("brent_usd"),
                "usd_sek": sync_states.get("usd_sek"),
                "local_unique_days": len(local_daily_full),
                "attribution": "EU Weekly Oil Bulletin, European Commission; compiled by fuel-prices.eu (CC BY 4.0). Daily B2B reference: OKQ8 Företag. Macro: EIA/datasets/oil-prices, ECB/Frankfurter, Riksbanken.",
            },
            "caveats": caveats,
        }

    def calculate_savings(
        self,
        fuel: str = "bensin_95",
        tank_size_l: float | None = None,
        consumption_l_per_100km: float | None = None,
        origin_lat: float | None = None,
        origin_lon: float | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snap = snapshot or self._build_snapshot(
            origin_lat=origin_lat,
            origin_lon=origin_lon,
            tank_size_l=tank_size_l,
            consumption_l_per_100km=consumption_l_per_100km,
        )
        tank = snap["tank"]
        cons = snap["cons"]
        stations = self.list_stations(
            fuel=fuel,
            only_with_price=True,
            sort="net_cost",
            snapshot=snap,
        )
        if not stations:
            return {"fuel": fuel, "tank_size_l": tank, "consumption_l_per_100km": cons, "items": []}

        nearest = min(stations, key=lambda s: s["distance_km"])
        baseline_total = nearest["total_refuel_cost_sek"]
        items = []
        for s in stations[:15]:
            net_saving = round(baseline_total - s["total_refuel_cost_sek"], 2) if baseline_total and s["total_refuel_cost_sek"] else 0.0
            disc = s.get("discount") or {}
            eff_price = disc.get("effective_price_sek", s["selected_price"]["price_sek"])
            nearest_eff = (nearest.get("discount") or {}).get("effective_price_sek", nearest["selected_price"]["price_sek"])
            extra_1w = max(0.0, float(s["distance_km"]) - float(nearest["distance_km"]))
            fill_l = float(disc.get("fill_litres", tank))
            detour = compute_detour_check(
                baseline_price_sek=nearest_eff,
                target_price_sek=eff_price,
                fill_litres=fill_l,
                cons_l_per_100km=cons,
                extra_one_way_km=extra_1w,
                total_one_way_km=s["distance_km"],
                baseline_one_way_km=nearest["distance_km"],
            )
            items.append({
                "station_id": s["id"],
                "name": s["name"],
                "brand": s["brand"],
                "distance_km": s["distance_km"],
                "distance_source": s.get("distance_source", "straight"),
                "drive_min": s.get("drive_min"),
                "price_sek": s["selected_price"]["price_sek"],
                "effective_price_sek": eff_price,
                "discount_per_litre_sek": disc.get("discount_per_litre_sek", 0.0),
                "immediate_savings_sek": disc.get("immediate_savings_sek", 0.0),
                "cashback_total_sek": disc.get("cashback_total_sek", 0.0),
                "campaign_label": disc.get("campaign_label"),
                "campaign_expires": disc.get("campaign_expires"),
                "fill_litres": fill_l,
                "provider": s["selected_price"]["provider"],
                "drive_cost_sek": s["drive_cost_sek"],
                "total_refuel_cost_sek": s["total_refuel_cost_sek"],
                "net_saving_vs_nearest_sek": net_saving,
                "is_nearest": s["id"] == nearest["id"],
                "detour": detour,
            })
        return {
            "fuel": fuel,
            "tank_size_l": tank,
            "consumption_l_per_100km": cons,
            "nearest_baseline": {
                "station_id": nearest["id"],
                "name": nearest["name"],
                "distance_km": nearest["distance_km"],
                "distance_source": nearest.get("distance_source", "straight"),
                "price_sek": nearest["selected_price"]["price_sek"],
                "total_cost_sek": baseline_total,
            },
            "best_net": items[0] if items else None,
            "items": items,
        }

    # ---- Vehicle Database & Personalized Fuel Cost Dashboard ----

    def _ensure_vehicle_catalog_loaded(self) -> None:
        if self.db.count_vehicle_catalog() > 0:
            return
        rows = load_catalog_rows()
        if rows:
            meta = get_catalog_meta()
            self.db.replace_vehicle_catalog(
                rows,
                source=str(meta.get("source") or "cardata.wiki"),
                source_version=str(meta.get("version") or ""),
            )

    def reload_vehicle_catalog_from_bundle(self) -> dict[str, Any]:
        rows = load_catalog_rows()
        meta = get_catalog_meta()
        loaded = self.db.replace_vehicle_catalog(
            rows,
            source=str(meta.get("source") or "cardata.wiki"),
            source_version=str(meta.get("version") or ""),
        )
        (self.db.db_path.parent / "vehicle_catalog" / "vehicles_catalog_meta.json").unlink(missing_ok=True)
        return {"loaded": loaded, "meta": meta}

    async def sync_vehicle_catalog_remote(self) -> dict[str, Any]:
        catalog_dir = self.db.db_path.parent / "vehicle_catalog"
        catalog_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=catalog_dir) as temporary:
            csv_path = Path(temporary) / "vehicles_catalog.csv.gz"
            meta_path = Path(temporary) / "vehicles_catalog_meta.json"
            meta = await fetch_and_write_cardata_catalog(out_csv_gz=csv_path, out_meta=meta_path)
            rows = load_catalog_rows(csv_path)
            if not rows:
                raise ValueError("Remote catalog contained no valid vehicle rows.")
            loaded = self.db.replace_vehicle_catalog(
                rows, source=str(meta.get("source") or "cardata.wiki"), source_version=str(meta.get("version") or ""),
            )
            meta_path.replace(catalog_dir / meta_path.name)
        return {"ok": True, "loaded": loaded, "meta": meta}

    def get_vehicle_catalog_info(self) -> dict[str, Any]:
        local_meta = self.db.db_path.parent / "vehicle_catalog" / "vehicles_catalog_meta.json"
        meta = dict(get_catalog_meta(local_meta) if local_meta.is_file() else get_catalog_meta())
        meta["db_rows"] = self.db.count_vehicle_catalog()
        return meta

    def _enrich_user_vehicle(
        self,
        v: dict[str, Any],
        *,
        fuel_log_avg_l100: float | None = None,
        snap: dict[str, Any] | None = None,
        hist_cache: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        tracker_fuel = tracker_fuel_for_vehicle(v.get("fuel_type"))
        eff_cons, cons_source = resolve_effective_consumption(v, fuel_log_avg_l100=fuel_log_avg_l100)

        local_avg: float | None = None
        local_cheapest: float | None = None
        local_cheapest_station: dict[str, Any] | None = None
        if snap is not None and tracker_fuel in FUEL_TYPES:
            stations = self.list_stations(fuel=tracker_fuel, only_with_price=True, sort="price", snapshot=snap)
            fresh = [s for s in stations if s["selected_price"]["freshness"] in ("fresh", "today", "recent")]
            pool = fresh if fresh else stations
            if pool:
                vals = [s["discount"]["effective_price_sek"] if s.get("discount") else s["selected_price"]["price_sek"] for s in pool]
                local_avg = round(sum(vals) / len(vals), 2)
                local_cheapest = round(min(vals), 2)
                top = min(pool, key=lambda s: s["discount"]["effective_price_sek"] if s.get("discount") else s["selected_price"]["price_sek"])
                local_cheapest_station = {
                    "id": top["id"],
                    "name": top["name"],
                    "brand": top["brand"],
                    "distance_km": top["distance_km"],
                    "price_sek": top["selected_price"]["price_sek"],
                    "effective_price_sek": local_cheapest,
                }

        national_avg: float | None = None
        weekday_info: dict[str, Any] | None = None
        historical_costs: dict[str, Any] = {}
        if tracker_fuel in FUEL_TYPES:
            if hist_cache is not None and tracker_fuel in hist_cache:
                h = hist_cache[tracker_fuel]
            else:
                eu_series = self.db.get_benchmark_series("eu_wob_d1", tracker_fuel)
                ok_series = self.db.get_benchmark_series("okq8_b2b", tracker_fuel)
                wk = compute_weekday_stats(ok_series, period="3y", tank_size_l=float(v.get("tank_litres") or 60.0)) if ok_series else None
                h = {"eu": eu_series, "ok": ok_series, "wk": wk}
                if hist_cache is not None:
                    hist_cache[tracker_fuel] = h

            eu = h["eu"]
            if eu:
                national_avg = round(float(eu[-1]["price_sek"]), 2)
            # Historical annual fuel cost estimate using vehicle consumption * period average price
            for label, days in (("1y", 365), ("3y", 1095), ("5y", 1825)):
                series = h["eu"] or h["ok"]
                if not series:
                    continue
                cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
                pts = [float(p["price_sek"]) for p in series if p["obs_date"] >= cutoff]
                if pts and eff_cons:
                    avg_p = sum(pts) / len(pts)
                    annual_l = float(v.get("annual_distance_km") or 15000.0) * (eff_cons / 100.0)
                    historical_costs[label] = {
                        "avg_price_sek": round(avg_p, 2),
                        "annual_cost_sek": round(annual_l * avg_p, 0),
                        "source": "eu_wob_d1" if h["eu"] else "okq8_b2b",
                    }
            if h["wk"] and h["wk"].get("available"):
                spread = float(h["wk"].get("spread_sek_per_l") or 0.0)
                weekday_info = {
                    "cheapest_day": h["wk"].get("cheapest_day"),
                    "most_expensive_day": h["wk"].get("most_expensive_day"),
                    "spread_sek_per_l": spread,
                    "practical_impact": h["wk"].get("practical_impact"),
                    "note": h["wk"].get("summary"),
                }

        active_price = local_cheapest or local_avg or national_avg
        latest_odo = None
        if hasattr(self, "ownership_db") and v.get("id") is not None:
            latest_odo = self.ownership_db.get_latest_odometers().get(int(v["id"]))
        metrics = compute_vehicle_metrics(
            tank_litres=v.get("tank_litres"),
            cons_l_per_100km=eff_cons,
            fuel_price_sek=active_price,
            annual_distance_km=float(v.get("annual_distance_km") or 15000.0),
            current_fuel_level_pct=float(v.get("current_fuel_level_pct") or 25.0),
            desired_fill_l=v.get("desired_fill_l"),
            local_avg_sek=local_avg,
            local_cheapest_sek=local_cheapest,
            national_avg_sek=national_avg,
            weekday_spread_sek=weekday_info["spread_sek_per_l"] if weekday_info else None,
            weekday_practical=(weekday_info["practical_impact"] == "meaningful") if weekday_info else False,
        )

        return {
            **v,
            "fuel_type_label": FUEL_TYPE_LABELS.get(v.get("fuel_type", "unknown"), v.get("fuel_type", "Unknown")),
            "supported_fuels": supported_fuels_for_type(v.get("fuel_type")),
            "tracker_fuel": tracker_fuel,
            "cons_cycle_label": CYCLE_LABELS.get(v.get("cons_cycle", ""), ""),
            "effective_cons_l100": eff_cons,
            "effective_cons_source": cons_source,
            "fuel_log_avg_l100": round(fuel_log_avg_l100, 2) if fuel_log_avg_l100 else None,
            "reference_prices": {
                "local_cheapest_sek": local_cheapest,
                "local_cheapest_station": local_cheapest_station,
                "local_avg_sek": local_avg,
                "national_avg_sek": national_avg,
                "active_price_sek": active_price,
            },
            "weekday_context": weekday_info,
            "historical_costs": historical_costs,
            "latest_odometer_km": latest_odo,
            "metrics": metrics,
        }

    def _get_real_fuel_log_consumption(self, vehicle_id: int) -> float | None:
        try:
            analytics = compute_fuel_analytics([row for row in self.db.list_fill_ups(vehicle_id=vehicle_id) if not row.get("is_sample")])
            entries = analytics.get("entries_enriched") or []
            if analytics.get("has_sample_data") and not any(not e.get("is_sample") for e in entries):
                return None
            val = analytics.get("avg_consumption_l_per_100km")
            return float(val) if val and float(val) > 0 else None
        except Exception:
            return None

    def get_my_vehicles_dashboard(self) -> dict[str, Any]:
        vehicles = self.db.list_user_vehicles()
        active_vehicle = next((v for v in vehicles if v["is_active"]), vehicles[0] if vehicles else None)
        real_cons = self._get_real_fuel_log_consumption(active_vehicle["id"]) if active_vehicle else None
        snap = self._build_snapshot()
        hist_cache: dict[str, dict[str, Any]] = {}
        enriched = [
            self._enrich_user_vehicle(v, fuel_log_avg_l100=self._get_real_fuel_log_consumption(v["id"]), snap=snap, hist_cache=hist_cache)
            for v in vehicles
        ]
        active = next((v for v in enriched if v["is_active"]), enriched[0] if enriched else None)

        # Comparison list across saved vehicles
        comparison = [
            {
                "id": v["id"],
                "name": v["nickname"] or f"{v['make']} {v['model']}".strip(),
                "year": v.get("year"),
                "fuel_type_label": v["fuel_type_label"],
                "cons_l_per_100km": v["effective_cons_l100"],
                "cons_source": v["effective_cons_source"],
                "tank_litres": v.get("tank_litres"),
                "annual_distance_km": v.get("annual_distance_km"),
                "annual_litres": v["metrics"]["annual_litres"],
                "monthly_cost_sek": v["metrics"]["monthly_cost_sek"],
                "annual_cost_sek": v["metrics"]["annual_cost_sek"],
                "cost_per_mil_sek": v["metrics"]["cost_per_mil_sek"],
                "est_range_km": v["metrics"]["est_range_km"],
                "is_active": v["is_active"],
            }
            for v in enriched
        ]

        return {
            "active_vehicle": active,
            "vehicles": enriched,
            "comparison": comparison,
            "fuel_log_avg_l100": round(real_cons, 2) if real_cons else None,
            "catalog": self.get_vehicle_catalog_info(),
            "app_defaults": {
                "tank_size_l": snap["tank"],
                "consumption_l_per_100km": snap["cons"],
            },
        }

    def save_user_vehicle(self, payload: dict[str, Any], *, sync_app_defaults: bool = True) -> dict[str, Any]:
        cat_id = payload.get("catalog_id")
        base: dict[str, Any] = {}
        overrides: dict[str, Any] = {}
        is_custom = cat_id is None
        if cat_id is not None:
            cat = self.db.get_vehicle_catalog_item(int(cat_id))
            if not cat:
                raise ValueError(f"Catalog vehicle #{cat_id} not found")
            base = {
                "catalog_id": cat["id"],
                "catalog_key": cat.get("catalog_key", ""),
                "make": cat["make"],
                "model": cat["model"],
                "year": payload.get("year") or cat.get("year_from"),
                "variant": cat.get("variant", ""),
                "body_type": cat.get("body_type", ""),
                "fuel_type": cat.get("fuel_type", "petrol"),
                "tank_litres": cat.get("tank_litres"),
                "tank_source": "official" if cat.get("tank_litres") is not None else "missing",
                "cons_combined_l100": cat.get("cons_combined_l100"),
                "cons_combined_source": "official" if cat.get("cons_combined_l100") is not None else "missing",
                "cons_urban_l100": cat.get("cons_urban_l100"),
                "cons_extra_urban_l100": cat.get("cons_extra_urban_l100"),
                "cons_cycle": cat.get("cons_cycle", ""),
                "co2_g_km": cat.get("co2_g_km"),
                "emissions_standard": cat.get("emissions_standard", ""),
                "displacement_cc": cat.get("displacement_cc"),
                "cylinders": cat.get("cylinders"),
                "power_kw": cat.get("power_kw"),
                "power_hp": cat.get("power_hp"),
                "torque_nm": cat.get("torque_nm"),
                "transmission": cat.get("transmission", ""),
                "gears": cat.get("gears"),
                "drivetrain": cat.get("drivetrain", ""),
                "battery_kwh": cat.get("battery_kwh"),
                "electric_range_km": cat.get("electric_range_km"),
                "weight_kg": cat.get("weight_kg"),
                "boot_litres": cat.get("boot_litres"),
            }
            # Track user overrides explicitly against catalog values
            for field in (
                "tank_litres", "cons_combined_l100", "cons_urban_l100",
                "cons_extra_urban_l100", "co2_g_km", "fuel_type", "power_hp",
            ):
                if field in payload and payload[field] is not None and payload[field] != base.get(field):
                    overrides[field] = base.get(field)
                    base[field] = payload[field]
                    if field == "tank_litres":
                        base["tank_source"] = "user"
                    if field == "cons_combined_l100":
                        base["cons_combined_source"] = "user"
        else:
            make = (payload.get("make") or "").strip()
            model = (payload.get("model") or "").strip()
            if not make or not model:
                raise ValueError("make and model are required for manual vehicles")
            base = {
                "catalog_id": None,
                "catalog_key": "",
                "make": make,
                "model": model,
                "year": payload.get("year"),
                "variant": (payload.get("variant") or "").strip(),
                "body_type": (payload.get("body_type") or "").strip(),
                "fuel_type": payload.get("fuel_type") or "petrol",
                "tank_litres": payload.get("tank_litres"),
                "tank_source": "user" if payload.get("tank_litres") is not None else "missing",
                "cons_combined_l100": payload.get("cons_combined_l100"),
                "cons_combined_source": "user" if payload.get("cons_combined_l100") is not None else "missing",
                "cons_urban_l100": payload.get("cons_urban_l100"),
                "cons_extra_urban_l100": payload.get("cons_extra_urban_l100"),
                "cons_cycle": "user",
                "co2_g_km": payload.get("co2_g_km"),
                "emissions_standard": (payload.get("emissions_standard") or "").strip(),
                "displacement_cc": payload.get("displacement_cc"),
                "cylinders": payload.get("cylinders"),
                "power_kw": payload.get("power_kw"),
                "power_hp": payload.get("power_hp"),
                "torque_nm": payload.get("torque_nm"),
                "transmission": (payload.get("transmission") or "").strip(),
                "gears": payload.get("gears"),
                "drivetrain": (payload.get("drivetrain") or "").strip(),
                "battery_kwh": payload.get("battery_kwh"),
                "electric_range_km": payload.get("electric_range_km"),
                "weight_kg": payload.get("weight_kg"),
                "boot_litres": payload.get("boot_litres"),
            }

        base["is_custom"] = is_custom
        base["nickname"] = (payload.get("nickname") or "").strip()
        base["is_active"] = bool(payload.get("is_active", False))
        base["cons_real_l100"] = payload.get("cons_real_l100")
        base["cons_real_source"] = payload.get("cons_real_source") or ("user_real" if payload.get("cons_real_l100") else "")
        base["annual_distance_km"] = float(payload.get("annual_distance_km") if payload.get("annual_distance_km") is not None else 15000.0)
        base["current_fuel_level_pct"] = float(payload.get("current_fuel_level_pct") if payload.get("current_fuel_level_pct") is not None else 25.0)
        base["desired_fill_l"] = payload.get("desired_fill_l")
        base["notes"] = (payload.get("notes") or "").strip()
        base["overrides"] = overrides
        for extra in (
            "current_odometer_km", "purchase_date", "purchase_price_sek",
            "estimated_value_sek", "ownership_type", "monthly_lease_sek",
            "reg_number", "engine_label",
        ):
            if extra in payload:
                base[extra] = payload[extra]
        if base.get("estimated_value_sek") is not None:
            base["estimated_value_updated_at"] = utcnow_iso()

        created = self.db.create_user_vehicle(base)
        if sync_app_defaults and created["is_active"]:
            self._sync_app_defaults_from_vehicle(created)
        return self._enrich_user_vehicle(created, fuel_log_avg_l100=self._get_real_fuel_log_consumption(created["id"]), snap=self._build_snapshot())

    def _sync_app_defaults_from_vehicle(self, vehicle: dict[str, Any]) -> None:
        updates: dict[str, Any] = {}
        if vehicle.get("tank_litres") and 10 <= float(vehicle["tank_litres"]) <= 200:
            updates["tank_size_l"] = round(float(vehicle["tank_litres"]), 1)
        cons, _ = resolve_effective_consumption(vehicle)
        if cons and 1.0 <= float(cons) <= 30.0:
            updates["consumption_l_per_100km"] = round(float(cons), 2)
        if updates:
            self.update_user_settings(updates)

    def update_user_vehicle_with_overrides(
        self, vehicle_id: int, updates: dict[str, Any], *, sync_app_defaults: bool = True
    ) -> dict[str, Any] | None:
        existing = self.db.get_user_vehicle(vehicle_id)
        if not existing:
            return None
        if updates.get("reset_to_catalog") and (existing.get("catalog_key") or existing.get("catalog_id")):
            cat = self.db.get_vehicle_catalog_by_key(existing.get("catalog_key") or "")
            if not cat and existing.get("catalog_id"):
                cat = self.db.get_vehicle_catalog_item(int(existing["catalog_id"]))
            if cat:
                reset_fields = {
                    "tank_litres": cat.get("tank_litres"),
                    "tank_source": "official" if cat.get("tank_litres") is not None else "missing",
                    "cons_combined_l100": cat.get("cons_combined_l100"),
                    "cons_combined_source": "official" if cat.get("cons_combined_l100") is not None else "missing",
                    "cons_urban_l100": cat.get("cons_urban_l100"),
                    "cons_extra_urban_l100": cat.get("cons_extra_urban_l100"),
                    "cons_cycle": cat.get("cons_cycle", ""),
                    "co2_g_km": cat.get("co2_g_km"),
                    "power_hp": cat.get("power_hp"),
                    "fuel_type": cat.get("fuel_type", existing.get("fuel_type", "petrol")),
                    "overrides": {},
                }
                updated = self.db.update_user_vehicle(vehicle_id, reset_fields)
                if updated and sync_app_defaults and updated["is_active"]:
                    self._sync_app_defaults_from_vehicle(updated)
                return self._enrich_user_vehicle(updated, fuel_log_avg_l100=self._get_real_fuel_log_consumption(updated["id"]), snap=self._build_snapshot()) if updated else None

        clean = {k: v for k, v in updates.items() if k != "reset_to_catalog"}
        overrides = dict(existing.get("overrides") or {})
        for field in (
            "tank_litres", "cons_combined_l100", "cons_urban_l100",
            "cons_extra_urban_l100", "co2_g_km", "fuel_type", "power_hp",
        ):
            if field in clean and clean[field] != existing.get(field):
                if not existing.get("is_custom") and field not in overrides:
                    overrides[field] = existing.get(field)
                if field == "tank_litres":
                    clean["tank_source"] = "user" if clean[field] is not None else "missing"
                if field == "cons_combined_l100":
                    clean["cons_combined_source"] = "user" if clean[field] is not None else "missing"
        if "cons_real_l100" in clean:
            if clean["cons_real_l100"] is None:
                clean["cons_real_source"] = ""
            elif "cons_real_source" not in clean or not clean["cons_real_source"]:
                clean["cons_real_source"] = "user_real"
        if "estimated_value_sek" in clean and clean["estimated_value_sek"] is not None:
            clean["estimated_value_updated_at"] = utcnow_iso()
        clean["overrides"] = overrides
        updated = self.db.update_user_vehicle(vehicle_id, clean)
        if not updated:
            return None
        if sync_app_defaults and updated["is_active"]:
            self._sync_app_defaults_from_vehicle(updated)
        return self._enrich_user_vehicle(updated, fuel_log_avg_l100=self._get_real_fuel_log_consumption(updated["id"]), snap=self._build_snapshot())

    def activate_user_vehicle(self, vehicle_id: int, *, sync_app_defaults: bool = True) -> dict[str, Any] | None:
        updated = self.db.set_active_user_vehicle(vehicle_id)
        if not updated:
            return None
        if sync_app_defaults:
            self._sync_app_defaults_from_vehicle(updated)
        return self._enrich_user_vehicle(updated, fuel_log_avg_l100=self._get_real_fuel_log_consumption(updated["id"]), snap=self._build_snapshot())

    def get_provider_status(self) -> list[dict[str, Any]]:
        usage = self.db.get_usage_summary()
        out = []
        for name, prov in self.providers.items():
            if name == "here_fuel" and not self.settings.here_enabled:
                continue
            u = usage.get(name, {})
            used = int(u.get("month_calls", 0))
            limit, _ = self.effective_provider_budget(prov)
            remaining = max(0, limit - used) if limit is not None else None
            out.append({
                "name": name,
                "display_name": prov.display_name,
                "configured": prov.is_configured(),
                "provides_prices": prov.provides_prices,
                "history_allowed": prov.history_allowed,
                "price_kind": prov.price_kind,
                "tos_note": prov.tos_note,
                "month": u.get("month"),
                "month_calls": used,
                "today_calls": int(u.get("today_calls", 0)),
                "month_errors": int(u.get("month_errors", 0)),
                "monthly_limit": limit,
                "quota_remaining": remaining,
                "last_run_at": u.get("last_run_at"),
                "last_success_at": u.get("last_success_at"),
                "last_local_success_at": u.get("last_local_success_at"),
                "last_latency_ms": u.get("last_latency_ms"),
                "last_error": u.get("last_error"),
                "consecutive_failures": self._consecutive_failures.get(name, 0),
                "stations_returned": u.get("stations_returned", 0),
                "stations_with_prices": u.get("stations_with_prices", 0),
            })
        return out

    def _compute_drop_baseline(
        self,
        fuel_type: str,
        alert_type: str,
        window_days: int | None,
        station_id: str | None = None,
    ) -> tuple[float | None, str]:
        """Return (baseline_price_sek, human_label) from price_history.

        - drop_1d: average price in the window 18h..36h ago (approx. yesterday)
        - drop_nd: highest daily average in the past `window_days` days (excluding today)
        """
        now = datetime.now(timezone.utc)
        if alert_type == "drop_1d":
            pts = self.db.get_price_history(fuel_type, days=3, station_id=station_id)
            start = now - timedelta(hours=36)
            end = now - timedelta(hours=18)
            vals = []
            for p in pts:
                dt = _parse_iso(p["recorded_at"])
                if dt and start <= dt <= end:
                    vals.append(float(p["price_sek"]))
            if not vals:
                return None, "24h avg"
            return round(sum(vals) / len(vals), 3), "24h avg"

        sthlm = ZoneInfo("Europe/Stockholm")
        now_local = now.astimezone(sthlm)
        days = max(2, min(14, int(window_days or 3)))
        pts = self.db.get_price_history(fuel_type, days=days + 1, station_id=station_id)
        today_key = now_local.strftime("%Y-%m-%d")
        cutoff_key = (now_local - timedelta(days=days)).strftime("%Y-%m-%d")
        by_day: dict[str, list[float]] = defaultdict(list)
        for p in pts:
            dt = _parse_iso(p["recorded_at"])
            if not dt:
                continue
            dkey = dt.astimezone(sthlm).strftime("%Y-%m-%d")
            if cutoff_key <= dkey < today_key:
                by_day[dkey].append(float(p["price_sek"]))
        if not by_day:
            return None, f"{days}d high"
        day_avgs = [sum(v) / len(v) for v in by_day.values()]
        return round(max(day_avgs), 3), f"{days}d high"

    def _evaluate_alerts(self) -> list[dict[str, Any]]:
        alerts = self.db.list_alerts()
        if not alerts:
            return []
        has_channel = self.has_notification_channel()
        created_events: list[dict[str, Any]] = []
        snap = self._build_snapshot()
        tank_l = float(snap["tank"])
        now = datetime.now(timezone.utc)

        for a in alerts:
            if not a["enabled"]:
                continue
            stations = self.list_stations(fuel=a["fuel_type"], only_with_price=True, sort="price", snapshot=snap)
            if a.get("station_id"):
                stations = [s for s in stations if s["id"] == a["station_id"]]
            if not stations:
                continue
            # Sort by raw pump price (not discounted effective price) so alerts match pump-price history
            cheapest = min(stations, key=lambda s: (float(s["selected_price"]["price_sek"]), s["distance_km"]))
            price = float(cheapest["selected_price"]["price_sek"])
            fuel_lbl = FUEL_TYPES.get(a["fuel_type"], {}).get("label", a["fuel_type"])
            alert_type = a.get("alert_type") or "threshold"
            last_p = a.get("last_triggered_price")
            last_at = _parse_iso(a.get("last_triggered_at"))
            cooldown_h = max(1, int(a.get("cooldown_hours") or 24))
            in_cooldown = last_at is not None and (now - last_at) < timedelta(hours=cooldown_h)

            if alert_type == "threshold":
                if price <= float(a["threshold_sek"]):
                    # Re-trigger if cooldown expired OR price dropped meaningfully further
                    if not in_cooldown or last_p is None or price < float(last_p) - 0.05:
                        msg = (
                            f"⛽ TankKoll Price Alert — {fuel_lbl}\n"
                            f"{cheapest['name']} ({cheapest['distance_km']:.1f} km): "
                            f"{price:.2f} kr/l (target ≤ {float(a['threshold_sek']):.2f} kr/l)\n"
                            f"Source: {cheapest['selected_price']['provider']}"
                        )
                        event = self.db.record_alert_event(
                            a["id"],
                            cheapest["id"],
                            cheapest["name"],
                            a["fuel_type"],
                            price,
                            cheapest["selected_price"]["provider"],
                            delivery_status="pending" if has_channel else "skipped",
                            message=msg,
                        )
                        created_events.append(event)
                continue

            if alert_type in ("drop_1d", "drop_nd"):
                required_drop = float(a.get("drop_sek") or 0.0)
                if required_drop <= 0:
                    continue
                baseline, label = self._compute_drop_baseline(
                    a["fuel_type"], alert_type, a.get("window_days"), a.get("station_id")
                )
                if baseline is None:
                    continue
                actual_drop = round(baseline - price, 3)
                if actual_drop < required_drop:
                    continue
                # Anti-spam: respect cooldown unless the price dropped at least 0.05 kr/l further
                if in_cooldown and last_p is not None and price >= float(last_p) - 0.05:
                    continue
                est_savings = round(actual_drop * tank_l)
                msg = (
                    f"📉 Good time to refuel — {fuel_lbl}\n"
                    f"Dropped {actual_drop:.2f} kr/l vs {label} ({baseline:.2f} → {price:.2f} kr/l)\n"
                    f"Cheapest: {cheapest['name']} ({cheapest['distance_km']:.1f} km)\n"
                    f"Est. saving: ~{est_savings} kr on {tank_l:.0f} L\n"
                    f"Source: {cheapest['selected_price']['provider']}"
                )
                event = self.db.record_alert_event(
                    a["id"],
                    cheapest["id"],
                    cheapest["name"],
                    a["fuel_type"],
                    price,
                    cheapest["selected_price"]["provider"],
                    delivery_status="pending" if has_channel else "skipped",
                    reference_price_sek=baseline,
                    drop_sek=actual_drop,
                    message=msg,
                )
                created_events.append(event)
        return created_events

    async def dispatch_pending_alerts(self, max_attempts: int = 5) -> int:
        """Retry each configured channel independently and persist acknowledgments."""
        async with self._alert_dispatch_lock:
            channels = {}
            if self.is_telegram_configured():
                channels["telegram"] = self.send_telegram_result
            if (self.get_user_settings(include_secrets=True).get("webhook_url") or "").strip():
                channels["webhook"] = self.send_webhook_result
            if not channels or max_attempts < 1:
                return 0
            sent = 0
            for event in self.db.list_pending_alert_events(max_attempts=max_attempts, limit=20):
                states = json.loads(event["delivery_channels"])
                message = _format_alert_message(event)
                status = event["delivery_status"]
                for channel, send in channels.items():
                    state = states.get(channel, {})
                    if state.get("sent") or state.get("attempts", 0) >= max_attempts:
                        continue
                    ok, error = await send(message)
                    status = self.db.record_alert_channel(event["id"], channel, ok, error, tuple(channels))
                if status == "sent":
                    sent += 1
            return sent

    async def start_scheduler(self) -> None:
        if not self.settings.enable_scheduler:
            return
        self._get_http_client()
        self._bg_task = asyncio.create_task(self._scheduler_loop())

    async def stop_scheduler(self) -> None:
        self.scheduler_running = False
        if self._bg_task:
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
            self._bg_task = None
        await self.aclose()

    async def lookup_corridor(
        self, from_q: str, to_q: str, radius_m: int = 8000
    ) -> dict[str, Any]:
        """Find cheapest priced stations along sampled route circles (1 OSRM route + max 3 HERE calls)."""
        from_hits = await self.search_sweden_locations(from_q)
        to_hits = await self.search_sweden_locations(to_q)
        if not from_hits or not to_hits:
            return {"ok": False, "error": "Could not geocode start or destination."}
        start, end = from_hits[0], to_hits[0]
        points: list[tuple[float, float]] = [(start["lat"], start["lon"]), (end["lat"], end["lon"])]
        route_km = round(haversine_km(start["lat"], start["lon"], end["lat"], end["lon"]), 1)
        route_source = "straight"
        try:
            url = f"https://router.project-osrm.org/route/v1/driving/{start['lon']:.5f},{start['lat']:.5f};{end['lon']:.5f},{end['lat']:.5f}"
            r = await self._get_http_client().get(
                url,
                params={"overview": "simplified", "geometries": "geojson"},
                timeout=10.0,
            )
            if r.status_code == 200:
                routes = r.json().get("routes") or []
                if routes:
                    route_km = round(routes[0]["distance"] / 1000.0, 1)
                    coords = routes[0]["geometry"]["coordinates"]
                    if len(coords) >= 2:
                        points = _sample_route_points_by_distance(coords, max_points=3)
                        route_source = "osrm"
        except Exception as exc:
            logger.warning("Corridor OSRM failed (%s)", safe_error_label(exc))

        here = self.providers.get("here_fuel")
        seen: dict[str, dict[str, Any]] = {}
        calls = 0
        if self.settings.here_enabled and here and here.is_configured():
            for plat, plon in points:
                ok, _, month, day = self._reserve_for_provider(here, 1)
                if not ok:
                    break
                res = await here.fetch(plat, plon, radius_m, client=self._get_http_client())
                self.db.record_provider_outcome(
                    "here_fuel",
                    latency_ms=res.latency_ms,
                    ok=res.ok,
                    error=res.error,
                    scope="remote",
                    month=month,
                    day=day,
                )
                calls += res.api_calls_dispatched or res.api_calls
                if res.ok:
                    for st in res.stations:
                        if not st.prices:
                            continue
                        key = st.provider_id or f"{st.brand}-{round(st.lat,3)}-{round(st.lon,3)}"
                        if key in seen:
                            continue
                        prices = {o.fuel_type: o.price_sek for o in st.prices if not o.is_suspect}
                        if not prices:
                            continue
                        seen[key] = {
                            "name": _display_name(st.brand, st.name, st.address),
                            "brand": st.brand,
                            "address": st.address,
                            "prices": prices,
                            "nav_url": f"https://www.google.com/maps/dir/?api=1&destination={st.lat},{st.lon}",
                        }
        items = list(seen.values())
        items.sort(key=lambda x: x["prices"].get("bensin_95") or x["prices"].get("diesel") or 999)
        if not self.settings.here_enabled:
            return {
                "ok": True,
                "here_enabled": False,
                "from": start["label"],
                "to": end["label"],
                "route_km": route_km,
                "route_distance_source": route_source,
                "coverage_note": "Live route corridor pump prices are disabled while HERE Fuel Prices is turned off.",
                "here_calls": 0,
                "stations": [],
            }
        return {
            "ok": True,
            "here_enabled": True,
            "from": start["label"],
            "to": end["label"],
            "route_km": route_km,
            "route_distance_source": route_source,
            "coverage_note": f"Sampled {len(points)} search circles along route (radius {radius_m / 1000:.0f} km); gaps may exist on long routes.",
            "here_calls": calls,
            "stations": items[:12],
        }

    def _local_provider_age_s(self, name: str) -> float | None:
        u = self.db.get_usage_summary().get(name, {})
        ts = _parse_iso(u.get("last_local_success_at") or u.get("last_success_at"))
        if not ts:
            return None
        return max(0.0, (datetime.now(timezone.utc) - ts).total_seconds())

    def _is_provider_fresh(self, name: str, max_age_s: int) -> bool:
        age = self._local_provider_age_s(name)
        return age is not None and age < max_age_s

    def _initial_last_run_monotonic(self, name: str, interval_s: int) -> float:
        """Compute initial monotonic timestamp so next run respects remaining local freshness interval."""
        age = self._local_provider_age_s(name)
        if age is None:
            return time.monotonic() - interval_s
        return time.monotonic() - min(age, float(interval_s))

    async def _run_scheduled_job(self, name: str, job) -> None:
        """Execute one scheduled job in isolation while preserving asyncio.CancelledError (H05)."""
        try:
            await job()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err = safe_error_label(exc)
            self.last_scheduler_error = f"{name}: {err}"
            self._record_provider_failure(name)
            logger.error("Scheduled job %s failed (%s)", name, err)

    async def _scheduler_loop(self) -> None:
        self.scheduler_running = True
        self.last_scheduler_tick = utcnow_iso()
        try:
            due = []
            if self.settings.here_enabled and not self._is_provider_fresh("here_fuel", 3 * 3600):
                due.append("here_fuel")
            if not self._is_provider_fresh("google_places", 3 * 3600):
                due.append("google_places")
            if not self._is_provider_fresh("bensinstation_nu", 5 * 3600):
                due.append("bensinstation_nu")
            if not self._is_provider_fresh("tomtom_places", 20 * 3600):
                due.append("tomtom_places")
            if due:
                await self._run_scheduled_job("startup_refresh", lambda: self.refresh_all(due, manual=False))
            await self._run_scheduled_job("osrm_distances", self.ensure_road_distances)
            await self._run_scheduled_job("alert_delivery", self.dispatch_pending_alerts)
            # Initial historical benchmark backfill if empty
            if self.db.get_benchmark_row_count("eu_wob_d1") == 0 or self.db.get_benchmark_row_count("okq8_b2b") == 0:
                await self._run_scheduled_job("benchmark_sync", lambda: self.sync_benchmarks(force=False))

            cfg = self.get_user_settings()
            last_here = self._initial_last_run_monotonic("here_fuel", max(900, int(cfg["here_poll_interval_s"])))
            last_google = self._initial_last_run_monotonic("google_places", max(1800, int(cfg["google_poll_interval_s"])))
            last_bs = self._initial_last_run_monotonic("bensinstation_nu", self.settings.bensinstation_poll_interval_s)
            last_tomtom = self._initial_last_run_monotonic("tomtom_places", 86400)
            last_bench = time.monotonic()
            last_discount_check = 0.0

            while True:
                await asyncio.sleep(60)
                self.last_scheduler_tick = utcnow_iso()
                now = time.monotonic()
                cfg = self.get_user_settings()

                if (
                    self.settings.here_enabled
                    and now - last_here >= max(900, int(cfg["here_poll_interval_s"]))
                    and now >= self._next_retry_at.get("here_fuel", 0.0)
                ):
                    last_here = now
                    await self._run_scheduled_job("here_fuel", lambda: self.refresh_provider("here_fuel"))
                if (
                    now - last_google >= max(1800, int(cfg["google_poll_interval_s"]))
                    and now >= self._next_retry_at.get("google_places", 0.0)
                ):
                    last_google = now
                    await self._run_scheduled_job("google_places", lambda: self.refresh_provider("google_places"))
                if (
                    now - last_bs >= self.settings.bensinstation_poll_interval_s
                    and now >= self._next_retry_at.get("bensinstation_nu", 0.0)
                ):
                    last_bs = now
                    await self._run_scheduled_job("bensinstation_nu", lambda: self.refresh_provider("bensinstation_nu"))
                if (
                    now - last_tomtom >= 86400
                    and now >= self._next_retry_at.get("tomtom_places", 0.0)
                ):
                    last_tomtom = now
                    await self._run_scheduled_job("tomtom_places", lambda: self.refresh_provider("tomtom_places"))
                if last_discount_check == 0.0 or now - last_discount_check >= 86400:
                    last_discount_check = now
                    await self._run_scheduled_job("discount_verify", self.verify_discount_sources)
                if now - last_bench >= 12 * 3600:
                    last_bench = now
                    await self._run_scheduled_job("benchmark_sync", lambda: self.sync_benchmarks(force=False))
                await self._run_scheduled_job("alert_delivery", self.dispatch_pending_alerts)
                await self._run_scheduled_job("recurring_expenses", lambda: asyncio.to_thread(self.ownership_db.generate_due_recurring_expenses))
        finally:
            self.scheduler_running = False
