"""Pure-Python point-in-polygon mapper for Sweden's 21 counties and 290 municipalities.

Uses bundled simplified SCB/OKFSE GeoJSON (swedish_regions.geojson: 15.8 KB,
swedish_municipalities.geojson: 327.5 KB). Zero native GIS dependencies required.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
REGIONS_GEOJSON = DATA_DIR / "swedish_regions.geojson"
MUNICIPALITIES_GEOJSON = DATA_DIR / "swedish_municipalities.geojson"


def _iter_polygons(geom: dict[str, Any]) -> list[list[list[list[float]]]]:
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        return [coords]
    if gtype == "MultiPolygon":
        return coords
    return []


def _bbox_of_polygons(polys: list[list[list[list[float]]]]) -> tuple[float, float, float, float]:
    min_lon = min_lat = float("inf")
    max_lon = max_lat = float("-inf")
    for poly in polys:
        if not poly:
            continue
        for lon, lat in poly[0]:
            if lon < min_lon:
                min_lon = lon
            if lon > max_lon:
                max_lon = lon
            if lat < min_lat:
                min_lat = lat
            if lat > max_lat:
                max_lat = lat
    return (min_lon, min_lat, max_lon, max_lat)


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_polygons(lon: float, lat: float, polys: list[list[list[list[float]]]]) -> bool:
    for poly in polys:
        if not poly:
            continue
        if not _point_in_ring(lon, lat, poly[0]):
            continue
        # Exclude holes if present
        in_hole = any(_point_in_ring(lon, lat, hole) for hole in poly[1:])
        if not in_hole:
            return True
    return False


def _clamp_bbox_for_here(west: float, south: float, east: float, north: float, pad_deg: float = 0.04) -> tuple[float, float, float, float]:
    """Pad bbox slightly so border stations aren't clipped, while staying strictly under HERE's 400km limit."""
    w = max(10.8, west - pad_deg)
    s = max(55.2, south - pad_deg)
    e = min(24.3, east + pad_deg)
    n = min(69.2, north + pad_deg)
    mid_lat = (s + n) / 2.0
    max_lat_span = 3.3  # ~367 km (< 400 km)
    max_lon_span = 360.0 / max(1.0, 111.32 * math.cos(math.radians(mid_lat)))
    if (n - s) > max_lat_span:
        c = (s + n) / 2.0
        s, n = c - max_lat_span / 2.0, c + max_lat_span / 2.0
    if (e - w) > max_lon_span:
        c = (w + e) / 2.0
        w, e = c - max_lon_span / 2.0, c + max_lon_span / 2.0
    return (round(w, 4), round(s, 4), round(e, 4), round(n, 4))


class SwedenGeoIndex:
    """In-memory index of Sweden's 21 counties & 290 municipalities."""

    def __init__(self, regions_path: Path | None = None, munis_path: Path | None = None) -> None:
        r_path = regions_path or REGIONS_GEOJSON
        m_path = munis_path or MUNICIPALITIES_GEOJSON
        self.regions: list[dict[str, Any]] = []
        self.municipalities: list[dict[str, Any]] = []
        self._muni_polys: list[tuple[str, str, tuple[float, float, float, float], list[list[list[list[float]]]], float, float]] = []
        self._region_polys: list[tuple[str, tuple[float, float, float, float], list[list[list[list[float]]]]]] = []
        self.raw_regions_geojson: dict[str, Any] = {"type": "FeatureCollection", "features": []}

        if r_path.is_file():
            data = json.loads(r_path.read_text(encoding="utf-8"))
            self.raw_regions_geojson = data
            for feat in data.get("features", []):
                props = feat.get("properties") or {}
                code = str(props.get("l_id") or "").zfill(2)
                name = str(props.get("name") or "").strip()
                polys = _iter_polygons(feat.get("geometry") or {})
                if not code or not name or not polys:
                    continue
                bbox = _bbox_of_polygons(polys)
                self.regions.append({
                    "code": code,
                    "name": name,
                    "bbox": [round(x, 4) for x in bbox],
                    "here_bbox": list(_clamp_bbox_for_here(*bbox)),
                })
                self._region_polys.append((code, bbox, polys))
            self.regions.sort(key=lambda x: x["name"])

        if m_path.is_file():
            mdata = json.loads(m_path.read_text(encoding="utf-8"))
            for feat in mdata.get("features", []):
                props = feat.get("properties") or {}
                code = str(props.get("id") or "").zfill(4)
                reg_code = str(props.get("lan_code") or "").zfill(2)
                name = str(props.get("kom_namn") or "").strip()
                polys = _iter_polygons(feat.get("geometry") or {})
                if not code or not reg_code or not name or not polys:
                    continue
                bbox = _bbox_of_polygons(polys)
                gp = props.get("geo_point_2d")
                if isinstance(gp, list) and len(gp) == 2:
                    clat, clon = float(gp[0]), float(gp[1])
                else:
                    clon = (bbox[0] + bbox[2]) / 2.0
                    clat = (bbox[1] + bbox[3]) / 2.0
                self.municipalities.append({
                    "code": code,
                    "region_code": reg_code,
                    "name": name,
                    "centroid_lat": round(clat, 5),
                    "centroid_lon": round(clon, 5),
                    "bbox": [round(x, 4) for x in bbox],
                    "here_bbox": list(_clamp_bbox_for_here(*bbox, pad_deg=0.05)),
                })
                self._muni_polys.append((code, reg_code, bbox, polys, clat, clon))
            self.municipalities.sort(key=lambda x: x["name"])

    def locate(self, lat: float, lon: float) -> tuple[str | None, str | None]:
        """Return (region_code, municipality_code) for a WGS84 point in Sweden."""
        # Fast pass: exact polygon containment with bbox pre-filter
        for mcode, rcode, (w, s, e, n), polys, _, _ in self._muni_polys:
            if w <= lon <= e and s <= lat <= n and _point_in_polygons(lon, lat, polys):
                return rcode, mcode
        # Fallback for simplified-coastline edge points (e.g. piers/islands): nearest centroid within 25 km
        best_m = None
        best_r = None
        best_d2 = (0.25) ** 2
        cos_lat = math.cos(math.radians(lat))
        for mcode, rcode, _, _, clat, clon in self._muni_polys:
            dy = lat - clat
            dx = (lon - clon) * cos_lat
            d2 = dx * dx + dy * dy
            if d2 < best_d2:
                best_d2 = d2
                best_m = mcode
                best_r = rcode
        if best_m is not None:
            return best_r, best_m
        # Last fallback: county polygon
        for rcode, (w, s, e, n), polys in self._region_polys:
            if w <= lon <= e and s <= lat <= n and _point_in_polygons(lon, lat, polys):
                return rcode, None
        return None, None
