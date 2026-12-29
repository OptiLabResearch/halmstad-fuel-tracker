from __future__ import annotations

import math
import time
import httpx

from ..matcher import normalize_brand
from ..models import PriceObservation, ProviderFetchResult, StationCandidate, utcnow_iso
from ..net import safe_error_label
from .base import FuelProvider

# Official HERE Fuel Prices API v3 fuelType codes verified against live /v3/fuelTypes response
HERE_FUEL_CODE_MAP: dict[str, tuple[str, str]] = {
    "1": ("diesel", "l"),
    "5": ("e85", "l"),
    "6": ("diesel", "l"),        # Bio-Diesel (mapped to diesel group; raw_fuel_code preserved)
    "10": ("diesel_plus", "l"),
    "40": ("bensin_98", "l"),    # Unleaded 100
    "53": ("bensin_95", "l"),    # Super E5
    "54": ("bensin_95", "l"),    # Super E10
    "55": ("diesel_plus", "l"),  # Premium Diesel
    "59": ("bensin_98", "l"),    # Super Unleaded 98
    "69": ("bensin_98", "l"),    # Super E5 Premium
    "71": ("adblue", "l"),       # AdBlue Car
    "72": ("adblue", "l"),       # AdBlue Truck
    "73": ("hvo100", "l"),       # Hydrotreated vegetable oil (HVO100)
}


class HereFuelProvider(FuelProvider):
    name = "here_fuel"
    display_name = "HERE Fuel Prices v3"
    provides_prices = True
    history_allowed = True
    price_kind = "pump"
    tos_note = "Real-time pump prices via HERE Fuel Prices v3. Hard monthly quota cap enabled."

    def __init__(self, api_key: str, monthly_limit: int = 500, enabled: bool = False) -> None:
        self.api_key = api_key
        self.monthly_limit = monthly_limit
        self.enabled = bool(enabled)

    def is_configured(self) -> bool:
        return bool(self.enabled and self.api_key)

    def _parse_stations(
        self,
        data: dict,
        *,
        sweden_only: bool = False,
    ) -> list[StationCandidate]:
        fetched_at = utcnow_iso()
        candidates: list[StationCandidate] = []
        for st in data.get("stations", []):
            addr_obj = st.get("address") or {}
            if sweden_only:
                cc = str(addr_obj.get("countryCode") or "").strip().upper()
                if cc and cc != "SWE":
                    continue
            pos = st.get("position") or {}
            slat = pos.get("lat")
            slon = pos.get("lng")
            if slat is None or slon is None:
                continue
            try:
                slat_f = float(slat)
                slon_f = float(slon)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(slat_f) and math.isfinite(slon_f)):
                continue
            raw_name = (st.get("name") or "").strip()
            brand = normalize_brand(st.get("brand"), raw_name)
            addr = addr_obj.get("label", "")
            name = raw_name.title() if raw_name.isupper() else raw_name
            if brand == "Circle K" and "Circle K" not in name:
                name = f"Circle K {name}"
            elif brand == "OKQ8":
                name = name.replace("Okq8", "OKQ8")
            elif brand == "St1":
                name = name.replace("St1", "St1")
            elif brand == "INGO":
                name = name.replace("Ingo", "INGO")

            prices: list[PriceObservation] = []
            for p in st.get("prices", []) or []:
                code = str(p.get("fuelType", ""))
                mapping = HERE_FUEL_CODE_MAP.get(code)
                raw_val = p.get("price")
                if not mapping or raw_val is None:
                    continue
                raw_cc = p.get("currency")
                if raw_cc is not None and str(raw_cc).strip().upper() != "SEK":
                    continue
                currency_assumed = raw_cc is None or not str(raw_cc).strip()
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(val) or val <= 0:
                    continue
                fuel_key, unit = mapping
                prices.append(
                    PriceObservation(
                        fuel_type=fuel_key,
                        price_sek=val,
                        provider=self.name,
                        price_kind="pump",
                        updated_at=p.get("modified"),
                        fetched_at=fetched_at,
                        currency="SEK",
                        unit=unit,
                        history_allowed=True,
                        raw_fuel_code=code,
                        currency_assumed=currency_assumed,
                    )
                )
            candidates.append(
                StationCandidate(
                    provider=self.name,
                    provider_id=str(st.get("id", "")),
                    name=name or brand,
                    brand=brand,
                    address=addr,
                    lat=slat_f,
                    lon=slon_f,
                    open_24x7=st.get("open24x7"),
                    prices=prices,
                )
            )
        return candidates

    async def fetch_bbox(
        self,
        west: float,
        south: float,
        east: float,
        north: float,
        *,
        limit: int = 2500,
        sweden_only: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> ProviderFetchResult:
        """Bulk geographic bbox query (HERE max 400 km × 400 km, up to 2,500 stations/call)."""
        if not self.enabled:
            return ProviderFetchResult(
                provider=self.name,
                ok=False,
                skipped_reason="HERE Fuel Prices disabled (FUEL_HERE_ENABLED=false)",
            )
        if not self.api_key:
            return ProviderFetchResult(provider=self.name, ok=False, error="HERE_API missing")
        url = "https://fuel.hereapi.com/v3/stations"
        params = {
            "in": f"bbox:{west},{south},{east},{north}",
            "limit": str(max(1, min(limit, 2500))),
            "apiKey": self.api_key,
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
                candidates = self._parse_stations(resp.json(), sweden_only=sweden_only)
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
        async with httpx.AsyncClient(timeout=25.0) as local_client:
            return await _run(local_client)

    async def fetch(
        self, lat: float, lon: float, radius_m: int, client: httpx.AsyncClient | None = None
    ) -> ProviderFetchResult:
        if not self.enabled:
            return ProviderFetchResult(
                provider=self.name,
                ok=False,
                skipped_reason="HERE Fuel Prices disabled (FUEL_HERE_ENABLED=false)",
            )
        if not self.api_key:
            return ProviderFetchResult(provider=self.name, ok=False, error="HERE_API missing")

        url = "https://fuel.hereapi.com/v3/stations"
        params = {
            "in": f"circle:{lat},{lon};r={radius_m}",
            "limit": "100",
            "apiKey": self.api_key,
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
                candidates = self._parse_stations(resp.json(), sweden_only=False)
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
        async with httpx.AsyncClient(timeout=15.0) as local_client:
            return await _run(local_client)
