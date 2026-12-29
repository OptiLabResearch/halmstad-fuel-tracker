from __future__ import annotations

import math
import time
import httpx

from ..matcher import normalize_brand
from ..models import ProviderFetchResult, StationCandidate
from ..net import safe_error_label
from .base import FuelProvider


class TomTomPlacesProvider(FuelProvider):
    name = "tomtom_places"
    display_name = "TomTom Places (discovery only)"
    provides_prices = False
    history_allowed = True
    price_kind = "none"
    price_endpoint_enabled = False  # Disabled: Fuel Prices API returns HTTP 403 without separate approval
    tos_note = (
        "Fuel Prices API requires separate TomTom approval (HTTP 403 on Freemium/PAYG). "
        "Search API active for station discovery only — never fabricates prices. "
        "Local app cap: 200/mo (provider free tier: 2,500 non-tile req/day)."
    )

    def __init__(self, api_key: str, monthly_limit: int = 200) -> None:
        self.api_key = api_key
        self.monthly_limit = monthly_limit

    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def fetch(
        self, lat: float, lon: float, radius_m: int, client: httpx.AsyncClient | None = None
    ) -> ProviderFetchResult:
        if not self.is_configured():
            return ProviderFetchResult(provider=self.name, ok=False, error="TOMTOM_API_KEY missing")
        url = "https://api.tomtom.com/search/2/categorySearch/petrol%20station.json"
        params = {
            "lat": str(lat),
            "lon": str(lon),
            "radius": str(radius_m),
            "categorySet": "7311",
            "limit": "50",
            "key": self.api_key,
        }

        async def _run(http: httpx.AsyncClient) -> ProviderFetchResult:
            t0 = time.perf_counter()
            try:
                resp = await http.get(url, params=params)
                ms = (time.perf_counter() - t0) * 1000
                if resp.status_code != 200:
                    return ProviderFetchResult(
                        provider=self.name,
                        ok=False,
                        api_calls=1,
                        api_calls_dispatched=1,
                        latency_ms=ms,
                        error=f"http_{resp.status_code}",
                    )
                data = resp.json()
                candidates: list[StationCandidate] = []
                for r in data.get("results", []):
                    pos = r.get("position") or {}
                    if "lat" not in pos or "lon" not in pos:
                        continue
                    try:
                        plat = float(pos["lat"])
                        plon = float(pos["lon"])
                    except (TypeError, ValueError):
                        continue
                    if not (math.isfinite(plat) and math.isfinite(plon)):
                        continue
                    poi = r.get("poi") or {}
                    raw_name = poi.get("name") or "Bensinstation"
                    brands = poi.get("brands") or []
                    brand = normalize_brand(brands[0]["name"] if brands else "", raw_name)
                    addr = (r.get("address") or {}).get("freeformAddress", "")
                    candidates.append(
                        StationCandidate(
                            provider=self.name,
                            provider_id=str(r.get("id", "")),
                            name=raw_name,
                            brand=brand,
                            address=addr,
                            lat=plat,
                            lon=plon,
                        )
                    )
                return ProviderFetchResult(
                    provider=self.name,
                    ok=True,
                    stations=candidates,
                    api_calls=1,
                    api_calls_dispatched=1,
                    latency_ms=ms,
                )
            except Exception as exc:
                ms = (time.perf_counter() - t0) * 1000
                return ProviderFetchResult(
                    provider=self.name,
                    ok=False,
                    api_calls=1,
                    api_calls_dispatched=1,
                    latency_ms=ms,
                    error=safe_error_label(exc, (self.api_key,)),
                )

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=12.0) as local_client:
            return await _run(local_client)
