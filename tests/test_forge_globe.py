"""The 3D globe: one copy of its code, carried into the build and wired up.

publisher/static/{js,css}/forge-globe.* is the only copy. tools/publish.py
copies it into dist/static for ForgeMap; the local Map Explorer serves the
same files through /map/globe/<name>.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

GLOBE_JS = ROOT / "publisher" / "static" / "js" / "forge-globe.js"
GLOBE_CSS = ROOT / "publisher" / "static" / "css" / "forge-globe.css"
MAP_TEMPLATE = (ROOT / "publisher" / "templates" / "map.html").read_text(encoding="utf-8")
EXPLORER_TEMPLATE = (ROOT / "templates" / "map.html").read_text(encoding="utf-8")


def test_one_copy_of_the_globe_code():
    copies = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("forge-globe.*")
              if not set(p.relative_to(ROOT).parts) & {"dist", "node_modules", ".git"}
              and "venv" not in p.as_posix()]
    assert sorted(copies) == ["publisher/static/css/forge-globe.css", "publisher/static/js/forge-globe.js"]


def test_published_map_loads_the_globe_and_wires_its_control():
    assert re.search(r'<link[^>]+static/css/forge-globe\.css', MAP_TEMPLATE)
    assert re.search(r'<script[^>]+static/js/forge-globe\.js', MAP_TEMPLATE)
    assert 'id="open-globe"' in MAP_TEMPLATE
    assert "attachForgeGlobe(map," in MAP_TEMPLATE
    js = GLOBE_JS.read_text(encoding="utf-8")
    assert "window.attachForgeGlobe" in js
    assert re.search(r"getElementById\('open-globe'\)", js)


def test_map_explorer_uses_the_same_globe_files():
    assert "url_for('map_routes.globe_asset', name='forge-globe.js')" in EXPLORER_TEMPLATE
    assert "url_for('map_routes.globe_asset', name='forge-globe.css')" in EXPLORER_TEMPLATE
    assert "map/forge-globe" not in EXPLORER_TEMPLATE


def test_explorer_route_serves_the_published_source():
    import app as forge_app

    application = forge_app.create_app()
    application.config["TESTING"] = True
    client = application.test_client()
    for name, path in (("forge-globe.js", GLOBE_JS), ("forge-globe.css", GLOBE_CSS)):
        r = client.get(f"/map/globe/{name}")
        assert r.status_code == 200
        assert r.data == path.read_bytes()
        r.close()
    assert client.get("/map/globe/../../app.py").status_code == 404
    assert client.get("/map/globe/secret.js").status_code == 404


def test_station_layers_sit_under_the_event_layers_and_stay_quiet():
    js = GLOBE_JS.read_text(encoding="utf-8")
    order = re.findall(r"\{id: '([a-z-]+)'", js)
    station = [i for i, name in enumerate(order) if name.startswith("station-")]
    events = [i for i, name in enumerate(order) if name in ("clusters", "pins", "cluster-glow")]
    assert station and events and max(station) < min(events)
    assert "station-cluster-glow" not in js, "no glow on the reference layer"


def test_phone_layout_keeps_credits_off_the_status_and_zoom():
    css = GLOBE_CSS.read_text(encoding="utf-8")
    phone = css[css.index("@media (max-width: 640px)"):]
    assert re.search(r"\.fg-status\s*\{[^}]*max-width:", phone)
    assert re.search(r"maplibregl-ctrl-bottom-right\s*\{[^}]*bottom:\s*76px", phone), "credits above the status line"
    assert "maplibregl-ctrl-attrib" in phone
    assert "collapseCredits()" in GLOBE_JS.read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_globe_script_parses():
    r = subprocess.run(["node", "--check", str(GLOBE_JS)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_build_copies_the_globe_into_dist(tmp_path, monkeypatch):
    from tests.test_checked_signals import _fresh_db, _publish_to
    from tools.checked_signals import run_import

    conn, db_file = _fresh_db(tmp_path, monkeypatch)
    conn.close()
    run_import(db_file, write=True, out=lambda m: None)
    dist = _publish_to(tmp_path, monkeypatch, db_file)
    assert (dist / "static" / "js" / "forge-globe.js").read_bytes() == GLOBE_JS.read_bytes()
    assert (dist / "static" / "css" / "forge-globe.css").read_bytes() == GLOBE_CSS.read_bytes()
    page = (dist / "index.html").read_text(encoding="utf-8")
    assert 'id="open-globe"' in page and "attachForgeGlobe(map," in page
    assert (dist / "osm" / "police-stations.geojson").is_file()
