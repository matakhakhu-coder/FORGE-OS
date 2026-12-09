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
