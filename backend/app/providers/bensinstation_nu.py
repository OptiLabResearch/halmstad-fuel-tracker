from __future__ import annotations

import re
import time
from urllib.parse import quote

import httpx

from ..models import ProviderFetchResult
from ..net import safe_error_label
from .base import FuelProvider

CHAIN_NAMES = ("St1", "Preem", "OKQ8", "Circle K", "INGO", "Tanka")
_SAFE_CITY_RE = re.compile(r"^[A-Za-zÅÄÖåäö0-9_-]{2,40}$")


class BensinstationNuProvider(FuelProvider):
    name = "bensinstation_nu"
    display_name = "bensinstation.nu (list prices)"
    provides_prices = True
    history_allowed = True
    price_kind = "recommended"
    monthly_limit = None

    def __init__(self, city: str = "Halmstad") -> None:
        raw = (city or "").strip()
        self.city = raw if _SAFE_CITY_RE.match(raw) else ""
        city_lbl = self.city or "disabled"
        self.tos_note = (
            f"Public recommended chain list prices for {city_lbl} (not individual pump prices). Low frequency (max 4/day)."
        )

    def is_configured(self) -> bool:
        return bool(self.city)

    async def fetch(
        self, lat: float, lon: float, radius_m: int, client: httpx.AsyncClient | None = None
    ) -> ProviderFetchResult:
        if not self.city:
            return ProviderFetchResult(provider=self.name, ok=False, skipped_reason="FUEL_BENSINSTATION_CITY disabled")
        url = f"https://www.bensinstation.nu/{quote(self.city, safe='')}/"
        headers = {"User-Agent": "TankKoll/1.1 (self-hosted fuel price tracker)"}

        async def _run(http: httpx.AsyncClient) -> ProviderFetchResult:
            t0 = time.perf_counter()
            try:
                resp = await http.get(url, headers=headers, follow_redirects=True)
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
                html = resp.text[:250_000]
                text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
                text = re.sub(r"<[^>]+>", " ", text)
                text = re.sub(r"\s+", " ", text)

                chain_prices: list[dict] = []
                for chain in CHAIN_NAMES:
                    pat = rf"\b{re.escape(chain)}\s+(\d{{2}}[.,]\d{{2}})\s+(\d{{2}}[.,]\d{{2}})\s+(\d{{2}}[.,]\d{{2}})\s+(\w+)"
                    m = re.search(pat, text)
                    if not m:
                        continue
                    b95 = float(m.group(1).replace(",", "."))
                    dsl = float(m.group(2).replace(",", "."))
                    e85 = float(m.group(3).replace(",", "."))
                    date_lbl = m.group(4)
                    for fuel_key, val in (("bensin_95", b95), ("diesel", dsl), ("e85", e85)):
                        chain_prices.append({
                            "chain": chain,
                            "fuel_type": fuel_key,
                            "price_sek": val,
                            "updated_label": date_lbl,
                        })
                if not chain_prices:
                    return ProviderFetchResult(
                        provider=self.name,
                        ok=False,
                        api_calls=1,
                        api_calls_dispatched=1,
                        latency_ms=ms,
                        error="parse_empty",
                    )
                return ProviderFetchResult(
                    provider=self.name,
                    ok=True,
                    api_calls=1,
                    api_calls_dispatched=1,
                    latency_ms=ms,
                    chain_prices=chain_prices,
                )
            except Exception as exc:
                ms = (time.perf_counter() - t0) * 1000
                return ProviderFetchResult(
                    provider=self.name,
                    ok=False,
                    api_calls=1,
                    api_calls_dispatched=1,
                    latency_ms=ms,
                    error=safe_error_label(exc),
                )

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as local_client:
            return await _run(local_client)
