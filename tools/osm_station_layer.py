"""Prepare the ODbL OpenStreetMap station points for the public map.

The saved Overpass exports in data/osm/ are source data. This module keeps only
named fields needed by the map, drops point features outside the South Africa
outline, and writes a small GeoJSON asset to dist/osm/ during publishing.
"""
from __future__ import annotations

import json
import math
import pathlib
from functools import lru_cache

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "osm"
STATIONS_PATH = DATA_DIR / "sa_police_stations.geojson"
BOUNDARY_PATH = DATA_DIR / "south_africa_boundary.geojson"
OUTPUT_DIR = "osm"
OUTPUT_NAME = "police-stations.geojson"
ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
OSM_COPYRIGHT_URL = "https://www.openstreetmap.org/copyright"


def _read_geojson(path: pathlib.Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read OpenStreetMap GeoJSON {path}: {exc}") from exc
    if doc.get("type") != "FeatureCollection" or not isinstance(doc.get("features"), list):
        raise ValueError(f"{path} is not a GeoJSON FeatureCollection")
    if "ODbL" not in str(doc.get("copyright", "")):
        raise ValueError(f"{path} does not identify the OpenStreetMap ODbL")
    return doc


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    for i, (x1, y1) in enumerate(ring):
        x2, y2 = ring[(i + 1) % len(ring)]
        if (y1 > lat) != (y2 > lat):
            cross_x = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if cross_x > lon:
                inside = not inside
    return inside


def _contains(geometry: dict, lon: float, lat: float) -> bool:
    kind = geometry.get("type")
    coords = geometry.get("coordinates") or []
    polygons = [coords] if kind == "Polygon" else coords if kind == "MultiPolygon" else []
    for polygon in polygons:
        if not polygon or not _point_in_ring(lon, lat, polygon[0]):
            continue
        if not any(_point_in_ring(lon, lat, hole) for hole in polygon[1:]):
            return True
    return False


@lru_cache(maxsize=1)
def load_station_data() -> tuple[dict, int, int]:
    """Return the named station layer plus outside and unnamed exclusion counts."""
    stations_doc = _read_geojson(STATIONS_PATH)
    boundary_doc = _read_geojson(BOUNDARY_PATH)
    borders = [
        f for f in boundary_doc["features"]
        if (f.get("properties") or {}).get("ISO3166-1") == "ZA"
        and (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")
    ]
    if len(borders) != 1:
        raise ValueError(f"expected one South Africa outline, found {len(borders)}")
    country = borders[0]["geometry"]

    output = []
    outside = 0
    unnamed = 0
    seen = set()
    for feature in stations_doc["features"]:
        props = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates")
        if props.get("amenity") != "police" or geometry.get("type") != "Point":
            continue
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        lon, lat = coords[:2]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lon, lat)):
            continue
        if not _contains(country, float(lon), float(lat)):
            outside += 1
            continue

        osm_id = str(props.get("@id") or "")
        if not osm_id or osm_id in seen:
            continue
        osm_type, _, raw_id = osm_id.partition("/")
        if osm_type not in {"node", "way", "relation"} or not raw_id.isdigit():
            continue
        name = str(props.get("name") or props.get("name:en") or props.get("alt_name") or "").strip()
        if not name:
            unnamed += 1
            continue
        seen.add(osm_id)
        output.append({
            "type": "Feature",
            "id": osm_id,
            "geometry": {"type": "Point", "coordinates": [round(float(lon), 7), round(float(lat), 7)]},
            "properties": {
                "osm_id": osm_id,
                "name": name,
                "osm_url": f"https://www.openstreetmap.org/{osm_type}/{raw_id}",
            },
        })

    output.sort(key=lambda f: (f["properties"]["name"].casefold(), f["id"]))
    return ({
        "type": "FeatureCollection",
        "schema": "forge.osm.police-stations/1",
        "source": "OpenStreetMap contributors, queried through Overpass Turbo",
        "source_timestamp": stations_doc.get("timestamp", ""),
        "copyright": "© OpenStreetMap contributors",
        "license": "ODbL-1.0",
        "license_url": ODBL_URL,
        "attribution_url": OSM_COPYRIGHT_URL,
        "feature_count": len(output),
        "excluded_unnamed_count": unnamed,
        "features": output,
    }, outside, unnamed)


def write_station_layer(dist: pathlib.Path) -> tuple[int, int, int]:
    """Write the named station marker asset; return count and exclusion counts."""
    collection, outside, unnamed = load_station_data()
    output_dir = pathlib.Path(dist) / OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / OUTPUT_NAME
    out_path.write_text(
        json.dumps(collection, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return collection["feature_count"], outside, unnamed


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance: the nearest-site rule for the geodesic Voronoi."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def enrich_pin_details(dist: pathlib.Path, markers: list[dict]) -> int:
    """Add nearest OSM point context to static pin details, without changing pins."""
    stations, _, _ = load_station_data()
    boundary_doc = _read_geojson(BOUNDARY_PATH)
    country = next(
        f["geometry"] for f in boundary_doc["features"]
        if (f.get("properties") or {}).get("ISO3166-1") == "ZA"
        and (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")
    )
    station_features = stations["features"]
    count = 0
    for pin in markers:
        lat, lon = pin.get("lat"), pin.get("lng")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        if not _contains(country, float(lon), float(lat)):
            continue
        best, best_distance = None, math.inf
        for station in station_features:
            slon, slat = station["geometry"]["coordinates"]
            distance = _distance_km(float(lat), float(lon), slat, slon)
            if distance < best_distance:
                best, best_distance = station, distance
        if best is None:
            continue
        props = best["properties"]
        name = str(props.get("name") or "").strip()
        if not name:
            continue
        detail_path = pathlib.Path(dist) / "pins" / f"{str(pin.get('signal_id') or '')[:8].lower()}.json"
        if not detail_path.is_file():
            # A missing detail file is the build's own problem to report:
            # publish.py's after-build guard (map_data.problems) refuses with
            # code 3. Adding context is optional, so leave it to that guard
            # rather than crash here first.
            continue
        try:
            detail = json.loads(detail_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot add station context to {detail_path}: {exc}") from exc
        detail["nearest_station"] = {
            "osm_id": props["osm_id"],
            "name": name,
            "lat": best["geometry"]["coordinates"][1],
            "lng": best["geometry"]["coordinates"][0],
            "distance_km": round(best_distance, 1),
            "method": "nearest-point Voronoi assignment by great-circle distance",
            "source": "OpenStreetMap contributors",
            "source_timestamp": stations["source_timestamp"],
            "license": "ODbL-1.0",
        }
        detail_path.write_text(
            json.dumps(detail, ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        count += 1
    return count
