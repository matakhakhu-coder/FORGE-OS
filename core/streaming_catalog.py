"""Shared featured-station settings for the local workbench and static publisher."""
import json
import re
from urllib.parse import urlsplit, parse_qs

DEFAULTS = (
    {"name": "Radio Atlantis 107.9 FM", "link": "https://edge.iono.fm/xice/127_medium.aac",
     "detail": "Radio · Western Cape", "source": "https://iono.fm/s/127"},
    {"name": "FRANCE 24 English", "link": "https://www.youtube.com/watch?v=HvZt-nh9sGg",
     "detail": "Video · World news"},
)


def read(conn):
    if conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='streaming_catalog'"
    ).fetchone():
        row = conn.execute("SELECT revision, stations FROM streaming_catalog WHERE id=1").fetchone()
        if row:
            return row[0], json.loads(row[1])
    return 0, [dict(s) for s in DEFAULTS]


def validate(rows):
    seen = set()
    for index, row in enumerate(rows, 1):
        name, link = row["name"], row["link"]
        if not name or len(name) > 90:
            raise ValueError(f"Station {index} needs a name of up to 90 characters.")
        try:
            u = urlsplit(link)
            host = u.hostname
            _ = u.port
        except ValueError:
            host = None
        if (not host or u.scheme != "https" or u.username is not None or u.password is not None
                or re.search(r"[\s\\\x00-\x1f]", link)):
            raise ValueError(f"Station {index} needs a valid HTTPS stream link.")
        youtube = host in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtube-nocookie.com"}
        if youtube and u.path.rstrip("/") == "/embed/live_stream":
            # A channel's current live broadcast: stays current, unlike a link
            # to one day's broadcast.
            channel = parse_qs(u.query).get("channel", [""])[0]
            if not re.fullmatch(r"UC[\w-]{22}", channel, re.ASCII):
                raise ValueError(f"Station {index} needs a YouTube video or live broadcast link.")
        elif youtube:
            video = (u.path[1:] if host == "youtu.be" else parse_qs(u.query).get("v", [""])[0]
                     if u.path == "/watch" else re.sub(r"^/(embed|live|shorts)/", "", u.path).rstrip("/"))
            if not re.fullmatch(r"[\w-]{11}", video, re.ASCII):
                raise ValueError(f"Station {index} needs a YouTube video or live broadcast link.")
        elif (u.path in ("", "/") and not u.query) or u.path.lower().endswith((".htm", ".html")):
            raise ValueError(f"Station {index} needs a media link rather than a homepage.")
        if link in seen:
            raise ValueError(f"Station {index} repeats a stream link.")
        seen.add(link)


def save(conn, expected, rows):
    validate(rows)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        revision, previous = read(conn)
        if revision != expected:
            raise ValueError("Another tab saved changes. Reload before editing again.")
        sources = {r["link"]: r["source"] for r in previous if r.get("source")}
        for r in rows:
            if r["link"] in sources:
                r["source"] = sources[r["link"]]
        conn.execute("CREATE TABLE IF NOT EXISTS streaming_catalog (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, stations TEXT NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO streaming_catalog VALUES(1,?,?)",
                     (revision + 1, json.dumps(rows, ensure_ascii=False)))
