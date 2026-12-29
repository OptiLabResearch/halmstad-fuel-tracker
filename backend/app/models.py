from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

# Canonical fuel keys used throughout backend, API, UI, CLI, and MCP
FUEL_TYPES: dict[str, dict[str, str]] = {
    "bensin_95": {"label": "Bensin 95 / E10", "short": "95 / E10", "unit": "kr/l"},
    "bensin_98": {"label": "Bensin 98", "short": "98", "unit": "kr/l"},
    "diesel": {"label": "Diesel", "short": "Diesel", "unit": "kr/l"},
    "e85": {"label": "E85", "short": "E85", "unit": "kr/l"},
    "hvo100": {"label": "HVO100", "short": "HVO100", "unit": "kr/l"},
    "diesel_plus": {"label": "Diesel Plus", "short": "Diesel+", "unit": "kr/l"},
    "biogas": {"label": "Biogas / CNG", "short": "Biogas", "unit": "kr/kg"},
    "adblue": {"label": "AdBlue", "short": "AdBlue", "unit": "kr/l"},
}

# Sanity bounds (SEK) to flag likely upstream feed mis-tags (never silently drop, mark is_suspect=True)
FUEL_SANITY_BOUNDS: dict[str, tuple[float, float]] = {
    "bensin_95": (15.8, 28.0),
    "bensin_98": (16.5, 30.0),
    "diesel": (16.5, 32.0),
    "diesel_plus": (17.0, 34.0),
    "e85": (10.0, 22.0),
    "hvo100": (18.0, 40.0),
    "biogas": (15.0, 45.0),
    "adblue": (5.0, 25.0),
}

PRIMARY_FUEL_FILTERS = ["bensin_95", "bensin_98", "diesel", "e85", "hvo100"]


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def is_price_suspect(fuel_type: str, price_sek: float) -> bool:
    bounds = FUEL_SANITY_BOUNDS.get(fuel_type)
    if not bounds:
        return price_sek <= 0 or price_sek > 100
    low, high = bounds
    return not (low <= price_sek <= high)


@dataclass
class PriceObservation:
    fuel_type: str
    price_sek: float
    provider: str
    price_kind: str  # "pump" | "recommended" | "manual" | "crowdsourced"
    updated_at: Optional[str] = None
    fetched_at: str = field(default_factory=utcnow_iso)
    currency: str = "SEK"
    unit: str = "l"
    history_allowed: bool = True
    is_suspect: bool = False
    raw_fuel_code: str = ""
    currency_assumed: bool = False

    def __post_init__(self) -> None:
        if not self.is_suspect:
            self.is_suspect = is_price_suspect(self.fuel_type, self.price_sek)


@dataclass
class StationCandidate:
    provider: str
    provider_id: str
    name: str
    brand: str
    address: str
    lat: float
    lon: float
    open_24x7: Optional[bool] = None
    google_maps_uri: Optional[str] = None
    prices: list[PriceObservation] = field(default_factory=list)


@dataclass
class ProviderFetchResult:
    provider: str
    ok: bool
    stations: list[StationCandidate] = field(default_factory=list)
    api_calls: int = 0
    api_calls_dispatched: int = 0
    latency_ms: float = 0.0
    error: Optional[str] = None
    skipped_reason: Optional[str] = None
    chain_prices: list[dict] = field(default_factory=list)
