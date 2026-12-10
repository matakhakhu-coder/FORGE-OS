"""The police-station layer (tools/osm_station_layer.py) and its publish step.

The layer keeps OpenStreetMap police points that are inside South Africa and
have a name, writes them to dist/data/stations.geojson for the Stations
button, and adds the nearest named station to each pin's detail file. It is
reference context only: it never adds, removes or edits a pin.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import osm_station_layer as osl  # noqa: E402

# A square "country" from 20E to 30E, 20S to 30S.
SQUARE = {"type": "FeatureCollection", "copyright": "OpenStreetMap contributors, ODbL", "features": [{"type": "Feature", "properties": {"ISO3166-1": "ZA"},
          "geometry": {"type": "Polygon", "coordinates": [[[20, -30], [30, -30], [30, -20], [20, -20], [20, -30]]]}}]}


def _station(osm_id, lng, lat, name="", **extra):
    tags = {"amenity": "police", **({"name": name} if name else {}), **extra}
    return {"type": "Feature", "properties": {"@id": osm_id, **tags},
            "geometry": {"type": "Point", "coordinates": [lng, lat]}}


@pytest.fixture
def layer(tmp_path, monkeypatch):
    stations = tmp_path / "stations.geojson"
    boundary = tmp_path / "za.geojson"
    boundary.write_text(json.dumps(SQUARE), encoding="utf-8")
    stations.write_text(json.dumps({"type": "FeatureCollection", "copyright": "OpenStreetMap contributors, ODbL", "features": [
        _station("node/1", 25.0, -25.0, "Inside SAPS"),
        _station("node/2", 26.0, -26.0),                       # unnamed: dropped
        _station("node/3", 35.0, -25.0, "Over the border"),     # outside: dropped
        _station("node/4", 28.0, -28.0, "Far SAPS"),
    ]}), encoding="utf-8")
    monkeypatch.setattr(osl, "STATIONS_PATH", stations)
    monkeypatch.setattr(osl, "BOUNDARY_PATH", boundary)
    osl.load_station_data.cache_clear()
    yield osl
    osl.load_station_data.cache_clear()


def _names(collection):
    return sorted(f["properties"]["name"] for f in collection["features"])


def test_layer_keeps_named_stations_inside_the_country(layer):
    collection, outside, unnamed = layer.load_station_data()
    assert _names(collection) == ["Far SAPS", "Inside SAPS"]
    assert (outside, unnamed) == (1, 1)
    assert collection["feature_count"] == 2 and collection["license"] == "ODbL-1.0"


def test_publish_step_writes_the_layer_asset(layer, tmp_path):
    count, outside, unnamed = layer.write_station_layer(tmp_path)
    assert (count, outside, unnamed) == (2, 1, 1)
    written = json.loads((tmp_path / "osm" / "police-stations.geojson").read_text(encoding="utf-8"))
    assert _names(written) == ["Far SAPS", "Inside SAPS"]


def test_layer_features_are_points_with_a_name(layer):
    for f in layer.load_station_data()[0]["features"]:
        assert f["geometry"]["type"] == "Point"
        assert str(f["properties"]["name"]).strip()


def test_nearest_station_is_added_to_each_pin_detail(layer, tmp_path):
    dist = tmp_path / "dist"
    (dist / "pins").mkdir(parents=True)
    pin = {"signal_id": "ABCDEF12-0000", "lat": -25.1, "lng": 25.1}
    (dist / "pins" / "abcdef12.json").write_text(json.dumps({"title": "t"}), encoding="utf-8")
    layer.enrich_pin_details(dist, [pin])
    detail = json.loads((dist / "pins" / "abcdef12.json").read_text(encoding="utf-8"))
    assert detail["title"] == "t", "the pin's own record is left as it was"
    assert detail["nearest_station"]["name"] == "Inside SAPS"
    assert pin == {"signal_id": "ABCDEF12-0000", "lat": -25.1, "lng": 25.1}


def test_missing_detail_file_is_left_to_the_build_guard(layer, tmp_path):
    """No crash here: publish.py's own after-build check refuses the build."""
    dist = tmp_path / "dist"
    (dist / "pins").mkdir(parents=True)
    pin = {"signal_id": "deadbeef-0000", "lat": -25.1, "lng": 25.1}
    layer.enrich_pin_details(dist, [pin])
    assert not (dist / "pins" / "deadbeef.json").exists()


def test_broken_detail_file_still_fails_loudly(layer, tmp_path):
    dist = tmp_path / "dist"
    (dist / "pins").mkdir(parents=True)
    (dist / "pins" / "abcdef12.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        layer.enrich_pin_details(dist, [{"signal_id": "abcdef12", "lat": -25.1, "lng": 25.1}])


def test_committed_station_data_is_all_named_and_inside_south_africa():
    osl.load_station_data.cache_clear()
    collection, _, _ = osl.load_station_data()
    feats = collection["features"]
    assert len(feats) > 500
    assert all(str(f["properties"].get("name") or "").strip() for f in feats)
    for f in feats:
        lng, lat = f["geometry"]["coordinates"][:2]
        assert 16 <= lng <= 33 and -35 <= lat <= -22
