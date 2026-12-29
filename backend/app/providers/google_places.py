from __future__ import annotations

import math
import time
from typing import Any

import httpx

from ..matcher import normalize_brand
from ..models import PriceObservation, ProviderFetchResult, StationCandidate, utcnow_iso
from ..net import safe_error_label
from .base import FuelProvider

GOOGLE_FUEL_CODE_MAP: dict[str, tuple[str, str]] = {
    "SP95": ("bensin_95", "l"),
    "SP98": ("bensin_98", "l"),
    "DIESEL": ("diesel", "l"),
    "DIESEL_PLUS": ("diesel_plus", "l"),
    "E85": ("e85", "l"),
    "METHANE": ("biogas", "kg"),
}

# Default 4 overlapping circles cover Halmstad, Frösakull, Laholm/Östra, and Harplinge/Getinge (~25 km)
# Nearby Search (New) caps at 20 results per call; 4 calls × 6/day × 30d = 720 calls/mo (<1000 free)
SEARCH_CIRCLES: list[tuple[float, float, float]] = [
    (56.6745, 12.8578, 12000.0),  # Halmstad centrum
    (56.6525, 12.7422, 12000.0),  # Frösakull / Söndrum / Tylösand
    (56.5120, 13.0440, 12000.0),  # Laholm / Östra
    (56.7850, 12.7350, 12000.0),  # Harplinge / Getinge
]


def build_search_circles(lat: float, lon: float, radius_m: int) -> list[tuple[float, float, float]]:
    """Return Google Nearby Search circles covering the configured city.

    Uses the tuned 4-circle layout when centered on default Halmstad; otherwise
    generates a compact center + offset pattern around the configured coordinates.
    """
    if abs(lat - 56.6745) < 0.02 and abs(lon - 12.8578) < 0.02:
        return SEARCH_CIRCLES
    r = max(2000.0, min(float(radius_m), 50000.0))
    if r <= 12000.0:
        return [(lat, lon, r)]
    sub_r = min(12000.0, r * 0.55)
    offset_km = max(4.0, (r - sub_r) / 1000.0 * 0.75)
    dlat = offset_km / 111.32
    dlon = offset_km / (111.32 * max(0.2, math.cos(math.radians(lat))))
    return [
        (lat, lon, sub_r),
        (lat + dlat, lon, sub_r),
        (lat - dlat, lon + dlon * 0.8, sub_r),
        (lat - dlat, lon - dlon * 0.8, sub_r),
    ]


def parse_google_place_prices(
    place: dict[str, Any],
    fetched_at: str,
    provider_name: str = "google_places",
    history_allowed: bool = True,
) -> list[PriceObservation]:
    """Parse Google Places fuelOptions consistently for both local and remote lookups."""
    prices: list[PriceObservation] = []
    for fp in (place.get("fuelOptions") or {}).get("fuelPrices", []) or []:
        ftype = fp.get("type", "")
        mapping = GOOGLE_FUEL_CODE_MAP.get(ftype)
        if not mapping:
            continue
        pr = fp.get("price") or {}
        raw_cc = pr.get("currencyCode")
        if raw_cc is not None and str(raw_cc).strip().upper() != "SEK":
            continue
        currency_assumed = raw_cc is None or not str(raw_cc).strip()
        try:
            units = int(pr.get("units", 0) or 0)
            nanos = int(pr.get("nanos", 0) or 0)
            val = units + nanos / 1e9
        except (TypeError, ValueError):
            continue
        if not math.isfinite(val) or val <= 0:
            continue
        fuel_key, unit = mapping
        prices.append(
            PriceObservation(
                fuel_type=fuel_key,
                price_sek=round(val, 3),
                provider=provider_name,
                price_kind="pump",
                updated_at=fp.get("updateTime"),
                fetched_at=fetched_at,
                currency="SEK",
                unit=unit,
                history_allowed=history_allowed,
                raw_fuel_code=ftype,
                currency_assumed=currency_assumed,
            )
        )
    return prices


class GooglePlacesProvider(FuelProvider):
    name = "google_places"
    display_name = "Google Places API (New)"
    provides_prices = True
    history_allowed = True  # User enabled local personal storage
    price_kind = "pump"
    tos_note = "Stored locally in SQLite for personal use. Hard monthly cap protects free tier."

    def __init__(self, api_key: str, monthly_limit: int = 800, history_allowed: bool = False) -> None:
        self.api_key = api_key
        self.monthly_limit = monthly_limit
        self.history_allowed = history_allowed
        self.tos_note = (
            "Stored locally in SQLite (FUEL_GOOGLE_STORE_HISTORY=true). Review Google Platform Terms."
            if history_allowed
            else "Ephemeral in-memory cache only (default). Hard monthly cap protects free tier."
        )

    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def fetch_circles(
        self,
        circles: list[tuple[float, float, float]],
        client: httpx.AsyncClient | None = None,
    ) -> ProviderFetchResult:
        if not self.is_configured():
            return ProviderFetchResult(provider=self.name, ok=False, error="GOOGLE_MAPS_API_KEY missing")

        url = "https://places.googleapis.com/v1/places:searchNearby"
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": (
                "places.id,places.displayName,places.formattedAddress,"
                "places.location,places.fuelOptions,places.googleMapsUri"
            ),
        }
        seen: dict[str, StationCandidate] = {}
        api_calls = 0
        dispatched = 0
        total_ms = 0.0
        last_error: str | None = None
        fetched_at = utcnow_iso()

        async def _run(http: httpx.AsyncClient) -> ProviderFetchResult:
            nonlocal api_calls, dispatched, total_ms, last_error
            try:
                for clat, clon, crad in circles:
                    body = {
                        "includedTypes": ["gas_station"],
                        "maxResultCount": 20,
                        "rankPreference": "DISTANCE",
                        "locationRestriction": {
                            "circle": {
                                "center": {"latitude": clat, "longitude": clon},
                                "radius": float(crad),
                            }
                        },
                    }
                    t0 = time.perf_counter()
                    # Count as dispatched BEFORE awaiting so timeouts still account conservatively
                    dispatched += 1
                    resp = await http.post(url, headers=headers, json=body)
                    total_ms += (time.perf_counter() - t0) * 1000
                    api_calls += 1
                    if resp.status_code != 200:
                        last_error = f"http_{resp.status_code}"
                        continue
                    for p in resp.json().get("places", []):
                        pid = p.get("id")
                        if not pid or pid in seen:
                            continue
                        loc = p.get("location") or {}
                        plat = loc.get("latitude")
                        plon = loc.get("longitude")
                        if plat is None or plon is None:
                            continue
                        try:
                            plat_f = float(plat)
                            plon_f = float(plon)
                        except (TypeError, ValueError):
                            continue
                        if not (math.isfinite(plat_f) and math.isfinite(plon_f)):
                            continue
                        name = (p.get("displayName") or {}).get("text", "").strip()
                        brand = normalize_brand("", name)
                        addr = (p.get("formattedAddress") or "").replace(", Sweden", "").strip()
                        prices = parse_google_place_prices(
                            p, fetched_at, provider_name=self.name, history_allowed=self.history_allowed
                        )
                        seen[pid] = StationCandidate(
                            provider=self.name,
                            provider_id=pid,
                            name=name or brand,
                            brand=brand,
                            address=addr,
                            lat=plat_f,
                            lon=plon_f,
                            google_maps_uri=p.get("googleMapsUri"),
                            prices=prices,
                        )
                ok = len(seen) > 0 or last_error is None
                return ProviderFetchResult(
                    provider=self.name,
                    ok=ok,
                    stations=list(seen.values()),
                    api_calls=api_calls,
                    api_calls_dispatched=dispatched,
                    latency_ms=total_ms,
                    error=last_error if not ok else None,
                )
            except Exception as exc:
                return ProviderFetchResult(
                    provider=self.name,
                    ok=False,
                    api_calls=api_calls,
                    api_calls_dispatched=dispatched,
                    latency_ms=total_ms,
                    error=safe_error_label(exc, (self.api_key,)),
                )

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=15.0) as local_client:
            return await _run(local_client)

    async def fetch(
        self, lat: float, lon: float, radius_m: int, client: httpx.AsyncClient | None = None
    ) -> ProviderFetchResult:
        return await self.fetch_circles(build_search_circles(lat, lon, radius_m), client=client)
