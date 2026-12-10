"""Workbench catalog edits reach the shared player without writing the FORGE database."""
import json
import re
import sqlite3
from pathlib import Path

import pytest
from flask import Flask
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from core import streaming_catalog as catalog
from core.web.blueprints import admin

ROOT = Path(__file__).resolve().parents[1]


def test_lineup_workflow(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "test.db")
    app = Flask(__name__, template_folder=str(ROOT / "templates"))
    app.secret_key = "test-only"
    app.register_blueprint(admin.admin_bp)
    app.jinja_loader = ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}), app.jinja_loader])
    monkeypatch.setattr(admin, "get_db", lambda: conn)
    monkeypatch.setattr(admin, "ADMIN_PASSWORD", "test")
    client = app.test_client()
    url = "/admin/streaming"
    assert client.get(url).status_code == 200
    with client.session_transaction() as session:
        token = session["streaming_csrf"]
    fields = dict(name=["Two", "One"], detail=["Radio", ""],
                  link=["https://radio.example/two.mp3", "https://radio.example/one.m3u8"],
                  revision="0", token=token, password="test")
    assert client.post(url, data=dict(fields, token="wrong")).status_code == 403
    assert client.post(url, data=dict(fields, password="wrong")).status_code == 400
    assert client.post(url, data=fields).status_code == 302
    assert client.post(url, data=fields).status_code == 400
    html = client.get(url + "/preview").get_data(as_text=True)
    def embedded(html):
        return json.loads(re.search(r'id="fm-catalog" type="application/json">(.*?)</script>', html, re.S)[1])
    revision, rows = catalog.read(conn)
    assert revision == 1 and [s["name"] for s in rows] == ["Two", "One"]
    assert embedded(html) == rows
    assert client.get(url + "/assets/streaming.js").status_code == 200
    with sqlite3.connect(tmp_path / "test.db") as publisher:
        env = Environment(loader=FileSystemLoader(ROOT / "publisher/templates"), autoescape=True)
        assert embedded(env.get_template("_streaming.html").render(featured_streams=catalog.read(publisher)[1])) == rows
    assert client.post(url, data=dict(token=token, revision=1, password="test")).status_code == 302
    assert embedded(client.get(url + "/preview").get_data(as_text=True)) == []
    conn.close()


@pytest.mark.parametrize("link", ["http://bad.test/r.mp3", "https://youtube.com/live/no",
                                 "https://user:pass@example.com/r.mp3", "https://example.com/"])
def test_bad_link(link):
    with pytest.raises(ValueError):
        catalog.validate([{"name": "Station", "link": link}])


SABC_LIVE = "https://www.youtube.com/embed/live_stream?channel=UC8yH-uI81UUtEMDsowQyx1g"


def test_channel_live_link_is_accepted():
    """A channel's live broadcast link stays current, unlike one day's video."""
    catalog.validate([{"name": "SABC News live", "link": SABC_LIVE}])


@pytest.mark.parametrize("link", ["https://www.youtube.com/embed/live_stream",
                                 "https://www.youtube.com/embed/live_stream?channel=nope",
                                 "https://www.youtube.com/embed/live_stream?channel=UC8yH-uI81UUtEMDsowQyx1g%22x"])
def test_bad_channel_live_link(link):
    with pytest.raises(ValueError):
        catalog.validate([{"name": "Station", "link": link}])


def test_player_handles_channel_live_links():
    js = (ROOT / "publisher/static/js/streaming.js").read_text(encoding="utf-8")
    assert "embed/live_stream?channel=' + spec.channel" in js


def test_hls_player_script_is_pinned_with_integrity():
    """hls.js from jsDelivr: a pinned version, an SRI hash and CORS mode."""
    js = (ROOT / "publisher/static/js/streaming.js").read_text(encoding="utf-8")
    src = re.search(r"HLS_SRC = '([^']+)'", js)[1]
    assert re.fullmatch(r"https://cdn\.jsdelivr\.net/npm/hls\.js@\d+\.\d+\.\d+/dist/hls\.min\.js", src)
    assert re.search(r"HLS_SRI = 'sha384-[A-Za-z0-9+/]{64}'", js)
    assert "s.integrity = HLS_SRI" in js and "s.crossOrigin = 'anonymous'" in js
    assert js.count("cdn.jsdelivr.net") == 1, "every load goes through the pinned constant"
