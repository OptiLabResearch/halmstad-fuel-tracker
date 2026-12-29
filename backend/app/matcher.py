from __future__ import annotations

import math
import re
import unicodedata

BRAND_ALIASES: dict[str, str] = {
    "circle k": "Circle K",
    "circlek": "Circle K",
    "statoil": "Circle K",
    "okq8": "OKQ8",
    "ok/q8": "OKQ8",
    "preem": "Preem",
    "st1": "St1",
    "shell": "St1",
    "ingo": "INGO",
    "tanka": "Tanka",
    "qstar": "Qstar",
    "din-x": "Din-X",
    "dinx": "Din-X",
    "ps energi": "PS Energi",
    "gulf": "Gulf",
    "bilisten": "Bilisten",
    "energifabriken": "Energifabriken",
    "biofuel express": "Biofuel Express",
    "gasum": "Gasum",
    "såifa": "Såifa",
    "saifa": "Såifa",
}


def normalize_text(value: str) -> str:
    value = value.strip().lower()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9\s-]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_brand(brand: str | None, name: str = "") -> str:
    combined = normalize_text(brand or "")
    for key, canonical in BRAND_ALIASES.items():
        if key in combined:
            return canonical
    name_norm = normalize_text(name)
    for key, canonical in BRAND_ALIASES.items():
        if key in name_norm:
            return canonical
    return (brand or "").strip() or (name.split()[0] if name.strip() else "Övrig")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def make_station_slug(brand: str, name: str, lat: float, lon: float) -> str:
    b = normalize_text(brand).replace(" ", "-")[:18] or "station"
    n = normalize_text(name).replace(" ", "-")[:24] or "halmstad"
    return f"{b}-{n}-{int(round(lat * 1000))}-{int(round(lon * 1000))}"


def _normalize_street_key(address: str) -> tuple[str, str]:
    """Return (street_name, street_number) from the first comma-separated segment."""
    if not address:
        return "", ""
    part = normalize_text(address.split(",")[0])
    m = re.match(r"^(.+?)\s+(\d+[a-z]?)$", part)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return part, ""


def _is_unknown_brand(norm_brand: str) -> bool:
    return not norm_brand or norm_brand in ("ovrig", "other", "station", "bensinstation")


def match_existing_station(
    existing: list[dict],
    provider: str,
    provider_id: str,
    brand: str,
    name: str,
    address: str,
    lat: float,
    lon: float,
) -> dict | None:
    """Match a provider station candidate to an existing canonical station safely."""
    id_col = {
        "google_places": "google_place_id",
        "here_fuel": "here_id",
        "tomtom_places": "tomtom_id",
    }.get(provider)

    # 1. Exact stable provider ID match
    if id_col and provider_id:
        for st in existing:
            if st.get(id_col) == provider_id:
                return st

    # 2. Brand + proximity / exact street-number match; never merge conflicting IDs or brands
    norm_b = normalize_text(brand)
    cand_street, cand_num = _normalize_street_key(address)
    best: tuple[float, dict] | None = None
    for st in existing:
        # Reject conflicting existing stable ID from the same provider
        if id_col and provider_id and st.get(id_col) and st.get(id_col) != provider_id:
            continue

        dist_m = haversine_km(lat, lon, st["lat"], st["lon"]) * 1000
        if dist_m > 220:
            continue

        st_b = normalize_text(st.get("brand", ""))
        brands_known = not _is_unknown_brand(norm_b) and not _is_unknown_brand(st_b)
        if brands_known and norm_b != st_b:
            # Never merge conflicting known brands even when physically close
            continue

        same_brand = bool(brands_known and norm_b == st_b)
        st_street, st_num = _normalize_street_key(st.get("address") or "")
        same_addr = bool(
            cand_street
            and st_street
            and cand_street == st_street
            and (not cand_num or not st_num or cand_num == st_num)
        )

        if (same_brand and dist_m <= 180) or (same_addr and cand_num and st_num and dist_m <= 120):
            score = dist_m - (50 if same_brand else 0) - (30 if same_addr else 0)
            if best is None or score < best[0]:
                best = (score, st)
    return best[1] if best else None
