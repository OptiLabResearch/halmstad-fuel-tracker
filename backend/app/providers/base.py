from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any
from ..models import ProviderFetchResult


class FuelProvider(ABC):
    name: str
    display_name: str
    provides_prices: bool = True
    history_allowed: bool = True
    price_kind: str = "pump"
    monthly_limit: int | None = None
    tos_note: str = ""

    @abstractmethod
    def is_configured(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def fetch(
        self, lat: float, lon: float, radius_m: int, client: Any | None = None
    ) -> ProviderFetchResult:
        raise NotImplementedError
