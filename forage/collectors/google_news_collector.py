#!/usr/bin/env python3
from __future__ import annotations
"""
FORGE — Generalized News Monitor (Google News RSS)
═══════════════════════════════════════════════════

Dynamically generates Google News RSS search queries from FORGE's actor
database, providing continuous broad-spectrum media monitoring across
South African and regional open-source intelligence domains.

Collection strategy:
  1. Load actor names from the `actors` table (filter: length > 4, skip
     generic labels). Accepts --keywords CLI override.
  2. Build localized Google News RSS URL per query term:
     https://news.google.com/rss/search?q={query}&hl=en-ZA&gl=ZA&ceid=ZA:en
  3. Parse RSS XML using stdlib xml.etree.ElementTree
  4. Apply 3-second courteous delay between fetches
  5. Deduplicate via sha256(title + pubdate) → external_id

Stream routing:
  CRIME_INTEL  — if query actor matches a crime/security keyword context
  GLOBAL       — all other news articles

Gravity scoring:
  Base: 0.30 (news article, unverified provenance)

Stable 1.1/1.2 compliance:
  source = manifest["id"] = "google_news_monitor"
  Zero new DB tables. All columns present in Stable 1.1 schema.

Usage:
  python forage/collectors/google_news_collector.py
  python forage/collectors/google_news_collector.py --dry-run
  python forage/collectors/google_news_collector.py --keywords "Zuma,Eskom,HAWKS"
  python forage/collectors/google_news_collector.py --max-queries 5 --days 3
"""

__manifest__ = {
    "id":          "google_news_monitor",
    "name":        "Generalized News Monitor",
    "description": "Polls localized RSS keyword configurations to trace emergent regional alerts, corporate naming events, and actor network mentions.",
    "icon":        "📰",
    "entry":       "forage/collectors/google_news_collector.py",
    "args":        [],
    "job_key":     "google_news_monitor",
    "version":     "1.0.0",
}

# ── Windows CP1252 safety ────────────────────────────────────────────────────
import sys as _sys
if hasattr(_sys.stdout, "reconfigure"):
    try:
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ── Standard library ─────────────────────────────────────────────────────────
import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
import uuid
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# ── Path setup ───────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent.parent.parent
SOURCE_ID = __manifest__["id"]

_FORGE_DB_ENV = os.environ.get("FORGE_DB")
DB_PATH = Path(_FORGE_DB_ENV) if _FORGE_DB_ENV else BASE_DIR / "database.db"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from forage.collectors import infra_signals as _infra  # noqa: E402
from forage.collectors import pi_signals as _pi  # noqa: E402
from forage.collectors import crime_signals as _crime  # noqa: E402
from forage.collectors import place_signals as _place  # noqa: E402
from forage.collectors import story_merge as _story  # noqa: E402
from forage.collectors import run_window as _rw  # noqa: E402
from forage.collectors import article_step as _art  # noqa: E402

# ── Sanitizer (Stable 1.1 compliance) ────────────────────────────────────────
try:
    from core.pipeline.ingest import sanitize_text
except ImportError:
    def sanitize_text(t):
        return re.sub(r"<[^>]{0,500}>", " ", t or "").strip()

# ── Pipeline logger ──────────────────────────────────────────────────────────
try:
    from forage.utils.pipeline_logger import log_run
except ImportError:
    def log_run(*_a, **_kw):
        pass


# ══════════════════════════════════════════════════════════════════════════════
# Configuration
# ══════════════════════════════════════════════════════════════════════════════

GNEWS_RSS_BASE = "https://news.google.com/rss/search"
REQUEST_DELAY = 3.0      # seconds between RSS fetches (courteous)
CONTENT_CAP = 3000       # chars stored in signal.content
DEFAULT_MAX_QUERIES = 10
DEFAULT_DAYS = 7
MAX_RSS_BYTES = 2_000_000

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# Generic labels to skip when loading actor names from DB
_GENERIC_LABELS = frozenset({
    "unknown", "other", "unnamed", "n/a", "none", "test",
    "person", "institution", "organization", "government",
    "media", "movement", "location", "political party",
    "south africa", "south african",
})

# Crime/security context keywords — if an actor query term appears alongside
# these in the DB or matches these patterns, route to CRIME_INTEL stream
_CRIME_KEYWORDS = frozenset({
    "police", "crime", "criminal", "corrupt", "fraud", "murder",
    "arrest", "prosecut", "npa", "hawks", "saps", "siu", "gang",
    "terror", "extremis", "smuggl", "traffick", "launder", "theft",
    "scopa", "intelligence", "security", "prison", "incarcerat",
    "syndicate", "cartel", "heist", "extort", "brib", "embezzl",
})

# ── HTML stripping ───────────────────────────────────────────────────────────
_HTML_TAG_RE = re.compile(r"<[^>]{0,2000}>", re.DOTALL)
_WHITESPACE_RE = re.compile(r"[ \t]{2,}")


def _strip_html(raw: str) -> str:
    """Remove HTML tags and collapse whitespace."""
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


# ══════════════════════════════════════════════════════════════════════════════
# Actor Loading
# ══════════════════════════════════════════════════════════════════════════════

def _load_actor_queries(max_queries: int) -> list[str]:
    """
    Load actor names from the database for query generation.
    Filters: length > 4, not in generic labels set.
    Returns up to max_queries actor names sorted by most recently created.
    """
    conn = sqlite3.connect(str(DB_PATH), timeout=60)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT name FROM actors
            WHERE length(name) > 4
            ORDER BY created_at DESC
            """
        ).fetchall()
    except Exception as e:
        print(f"[gnews] Actor query failed: {e}")
        rows = []
    finally:
        conn.close()

    queries = []
    for row in rows:
        name = row[0].strip()
        if name.lower() in _GENERIC_LABELS:
            continue
        if len(name) <= 4:
            continue
        queries.append(name)
        if len(queries) >= max_queries:
            break

    return queries


def _is_crime_context(query: str) -> bool:
    """
    Determine if a query term is in a crime/security context.
    Checks if any crime keyword appears as a substring of the query.
    """
    q_lower = query.lower()
    for kw in _CRIME_KEYWORDS:
        if kw in q_lower:
            return True
    return False


# ══════════════════════════════════════════════════════════════════════════════
# RSS Fetching & Parsing
# ══════════════════════════════════════════════════════════════════════════════

def _build_rss_url(query: str) -> str:
    """Build a Google News RSS search URL localized to ZA."""
    encoded = urllib.parse.quote(query)
    return f"{GNEWS_RSS_BASE}?q={encoded}&hl=en-ZA&gl=ZA&ceid=ZA:en"


def _fetch_rss(url: str) -> bytes | None:
    """Fetch RSS XML content from a URL. Returns raw bytes or None on error."""
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    })

    try:
        with urlopen(req, timeout=30) as resp:
            length = resp.headers.get("Content-Length")
            if length and int(length) > MAX_RSS_BYTES:
                print(f"[gnews] RSS response exceeds {MAX_RSS_BYTES} bytes — skipping")
                return None
            raw = resp.read(MAX_RSS_BYTES + 1)
            if len(raw) > MAX_RSS_BYTES:
                print(f"[gnews] RSS response exceeds {MAX_RSS_BYTES} bytes — skipping")
                return None
            return raw
    except HTTPError as e:
        if e.code == 429:
            print(f"[gnews] Rate limited (429) — backing off")
        elif e.code == 403:
            print(f"[gnews] Access denied (403) for URL")
        else:
            print(f"[gnews] HTTP {e.code}: {e.reason}")
        return None
    except URLError as e:
        print(f"[gnews] Network error: {e.reason}")
        return None
    except Exception as e:
        print(f"[gnews] Fetch error: {e}")
        return None


def _parse_pubdate(raw: str) -> str:
    """Parse RFC 2822 / ISO pubDate strings to ISO format."""
    if not raw:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Try RFC 2822 (standard RSS format)
    try:
        dt = parsedate_to_datetime(raw)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        pass
    # Try ISO variants
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw[:19], fmt).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_rss_items(xml_bytes: bytes, query: str, days: int,
                     cutoff: datetime | None = None) -> list[dict]:
    """
    Parse Google News RSS XML into a list of raw item dicts.
    Filters items to those published within the last N days, or from
    ``cutoff`` (UTC) when a fixed window start is given (Batch 6 step 2).
    """
    items = []
    if cutoff is None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        print(f"[gnews] XML parse error for query '{query}': {e}")
        return []

    # Google News RSS structure: <rss><channel><item>...</item></channel></rss>
    channel = root.find("channel")
    if channel is None:
        return []

    for item in channel.findall("item"):
        try:
            title_el = item.find("title")
            link_el = item.find("link")
            pubdate_el = item.find("pubDate")
            desc_el = item.find("description")
            source_el = item.find("source")

            title = (title_el.text or "").strip() if title_el is not None else ""
            link = (link_el.text or "").strip() if link_el is not None else ""
            pubdate = (pubdate_el.text or "").strip() if pubdate_el is not None else ""
            description = (desc_el.text or "").strip() if desc_el is not None else ""
            source_name = (source_el.text or "").strip() if source_el is not None else ""

            if not title:
                continue

            # Parse and filter by date
            parsed_ts = _parse_pubdate(pubdate)
            try:
                item_dt = datetime.strptime(parsed_ts[:19], "%Y-%m-%dT%H:%M:%S")
                item_dt = item_dt.replace(tzinfo=timezone.utc)
                if item_dt < cutoff:
                    continue
            except ValueError:
                # If we can't parse the date, include the item anyway, flagged
                parsed_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                date_unparsed = True
            else:
                date_unparsed = False

            items.append({
                "title": title,
                "link": link,
                "pubdate": pubdate,
                "pubdate_parsed": parsed_ts,
                "description": description,
                "source_name": source_name,
                "query": query,
                "date_unparsed": date_unparsed,
            })
        except Exception:
            continue

    return items


# ══════════════════════════════════════════════════════════════════════════════
# Signal Construction
# ══════════════════════════════════════════════════════════════════════════════

def _build_external_id(title: str, pubdate: str) -> str:
    """Generate a stable external_id from title + pubdate."""
    raw = (title + pubdate).encode("utf-8")
    return "gnews:" + hashlib.sha256(raw).hexdigest()[:16]


def build_signal(item: dict, is_crime: bool, province: str | None = None,
                 reading: dict | None = None, fixture: dict | None = None,
                 window_start=None) -> dict:
    """Convert a parsed RSS item into a FORGE signal dict.

    Batch 6 step 3: ``reading`` is the article reader's result for this
    item (a dict). When its status is 'read', the PI rules also read the
    article text and the metadata carries the article's dates. Every signal
    gets the court-step check (metadata only). ``fixture`` (hand-checked
    dates) is for the bench only.

    Infrastructure events (23 Oct 2026): a story infra_signals.classify()
    reads as an infrastructure event goes to INFRASTRUCTURE whatever the
    query was, with its event type, kind and a location candidate in
    metadata. Lat/lng stay empty; the candidate is for review.
    """
    title_raw = item["title"]
    description_raw = item.get("description", "")
    source_name = item.get("source_name", "")
    query = item.get("query", "")

    # Stream routing
    stream = "CRIME_INTEL" if is_crime else "GLOBAL"
    is_infra, infra_meta = _infra.infra_metadata(
        _strip_html(title_raw), _strip_html(description_raw), province=province)
    if is_infra and infra_meta.get("infra_role") != "context":
        stream = "INFRASTRUCTURE"
    # Crime & Security (Batch 2, 23 Oct 2026): killings, attempted murders and
    # unresolved deaths go by the story's words, not the query. Road crashes,
    # drownings and accidents the query put in CRIME_INTEL move out.
    stream, crime_hit, crime_meta = _crime.route(
        stream, _strip_html(title_raw), _strip_html(description_raw), province=province)
    crime_moved_out = crime_meta.get("crime_route") == "moved_out"
    # Priority Intelligence (23 Oct 2026): the story's own words decide,
    # not the query. Overlaps follow FORGE_PI_MODE (see pi_signals).
    stream, pi_hit, pi_meta = _pi.route(
        stream, _strip_html(title_raw), _strip_html(description_raw), province=province,
        infra_meta=infra_meta if is_infra else None, article_text=reading)

    # Clean content
    title_clean = sanitize_text(_strip_html(title_raw))[:300]
    desc_clean = _strip_html(description_raw)
    content_raw = f"{title_clean}\n\n{desc_clean}".strip() if desc_clean else title_clean
    content = sanitize_text(content_raw)[:CONTENT_CAP]

    # External ID
    external_id = _build_external_id(title_raw, item.get("pubdate", ""))

    # Metadata
    metadata = {
        "query": query,
        "source_outlet": source_name,
        "link": item.get("link", ""),
        "stream_reason": "crime_context_match" if is_crime else "general_media",
        "pubdate_raw": item.get("pubdate", ""),
    }
    if infra_meta:
        metadata.update(infra_meta)
    if crime_meta:
        metadata.update(crime_meta)
        if crime_meta.get("crime_route") in ("moved_in", "kept", "moved_out"):
            metadata["stream_reason"] = "crime: " + crime_meta["crime_reason"]
    if pi_meta:
        metadata.update(pi_meta)
        if stream == _pi.STREAM:
            metadata["stream_reason"] = "pi: " + pi_meta["pi_reason"]
    if item.get("date_unparsed"):
        metadata["date_unparsed"] = True
    # Batch 3 (23 Oct 2026): Crime & Security and Africa & World get the same
    # place estimate as Infrastructure and PI; every placed signal gets a
    # suggested precinct. Existing candidates are not moved.
    _place.add_place(stream, metadata, _strip_html(title_raw), _strip_html(description_raw),
                     province=province)
    # Batch 6 step 3: article dates and the court-step check (metadata only).
    _art.annotate(metadata, _strip_html(title_raw), _strip_html(description_raw), reading,
                  feed_date=(item.get("pubdate_parsed") or "")[:10] or None, fixture=fixture,
                  window_start=window_start)

    return {
        "signal_id": str(uuid.uuid4()),
        "source": SOURCE_ID,
        "external_id": external_id,
        "title": title_clean,
        "content": content,
        "lat": None,
        "lng": None,
        "timestamp": item.get("pubdate_parsed", datetime.now(timezone.utc).isoformat()),
        "status": "raw",
        "metadata_json": json.dumps(metadata, ensure_ascii=False),
        "stream": stream,
        "relevance_score": 1.5,
        "source_type": "live",
        "is_priority": 1 if ((is_crime and not crime_moved_out) or crime_hit or pi_hit
                             or (stream == "INFRASTRUCTURE"
                                                    and infra_meta.get("location_candidate"))) else 0,
        "gravity_score": 0.30,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Database Persistence
# ══════════════════════════════════════════════════════════════════════════════

INSERT_SQL = """
    INSERT OR IGNORE INTO signals (
        signal_id, source, external_id, title, content,
        lat, lng, timestamp, status, metadata_json,
        stream, relevance_score, source_type, is_priority,
        gravity_score
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def persist_signals(signals: list[dict], dry_run: bool = False) -> int:
    """Write signals to the database. Returns count of new insertions."""
    if dry_run:
        print(f"[gnews] DRY RUN — {len(signals)} signals would be inserted")
        for s in signals[:5]:
            print(f"  {s['external_id']:28s} | {s['stream']:12s} | {s['title'][:60]}")
        if len(signals) > 5:
            print(f"  ... and {len(signals) - 5} more")
        return 0

    if not signals:
        return 0

    conn = sqlite3.connect(str(DB_PATH), timeout=60)
    inserted = 0
    errors = 0
    try:
        for sig in signals:
            try:
                if sig["stream"] == "INFRASTRUCTURE":
                    m = json.loads(sig["metadata_json"] or "{}")
                    m = _infra.link_supporting(conn, m, sig["timestamp"])
                    sig["metadata_json"] = json.dumps(m, ensure_ascii=False)
                # Batch 5: one story, one record (any stream, either collector).
                m = _story.safe_link_story(conn, sig["signal_id"], sig["title"], sig["stream"],
                                           sig["timestamp"], json.loads(sig["metadata_json"] or "{}"))
                # Batch 6 step 3: one story, one court-step flag.
                m = _art.share_story_step(conn, sig["signal_id"], sig["timestamp"], m)
                sig["metadata_json"] = json.dumps(m, ensure_ascii=False)
                conn.execute(INSERT_SQL, (
                    sig["signal_id"],
                    sig["source"],
                    sig["external_id"],
                    sig["title"],
                    sig["content"],
                    sig["lat"],
                    sig["lng"],
                    sig["timestamp"],
                    sig["status"],
                    sig["metadata_json"],
                    sig["stream"],
                    sig["relevance_score"],
                    sig["source_type"],
                    sig["is_priority"],
                    sig["gravity_score"],
                ))
                if conn.execute("SELECT changes()").fetchone()[0] > 0:
                    inserted += 1
            except Exception as e:
                errors += 1
                if errors <= 3:
                    print(f"[gnews] Insert error for {sig.get('external_id', '?')}: {e}")

        conn.commit()
    finally:
        conn.close()

    if errors:
        print(f"[gnews] {errors} insert errors encountered")
    return inserted


# ══════════════════════════════════════════════════════════════════════════════
# Main Entry Point
# ══════════════════════════════════════════════════════════════════════════════

# ── Infrastructure preset (23 Oct 2026) ──────────────────────────────────────
# The manual method that found the Limpopo infrastructure incidents ran
# town x keyword Google News queries for the province's towns; the baseline
# default (actor names from the DB) produced 0 queries on the authoritative
# copy, and hand-typed province-level keywords found 6 of 11.
INFRA_TERMS = ("cable theft", "water outage", "power outage")
INFRA_PROVINCE_TERMS = ("cable theft", "substation vandalism", "transformer theft",
                        "Eskom outage", "water crisis", "sewage spill", "bridge collapse",
                        "pothole road", "infrastructure vandalism", "copper cable arrested",
                        # Batch 8: words the four town sweeps relied on
                        "borehole", "without water", "sewage")


_WHEN = re.compile(r"\bwhen:\d+[hdmy]\b", re.I)


def recent(query: str, days: int) -> str:
    """Batch 8: add Google News' recent-only limit (when:Nd) unless the
    query already has one. Without it a search mostly returns months-old
    coverage that the run window then drops."""
    q = (query or "").strip()
    if not q or _WHEN.search(q):
        return q
    return f"{q} when:{max(1, int(days))}d"


# District seats and service hubs the manual Limpopo method searched. Other
# provinces fall back to the gazetteer's administrative seats and big towns.
INFRA_HUBS = {
    "Limpopo": ["Polokwane", "Seshego", "Mankweng", "Lebowakgomo", "Tzaneen", "Phalaborwa",
                "Giyani", "Thohoyandou", "Malamulele", "Louis Trichardt", "Musina", "Mokopane",
                "Modimolle", "Bela-Bela", "Lephalale", "Thabazimbi", "Burgersfort", "Jane Furse",
                "Groblersdal", "Marble Hall"],
}


def infra_queries(province: str, max_towns: int = 20) -> list[str]:
    """Town x keyword queries for a province."""
    towns = list(INFRA_HUBS.get(province, []))[:max_towns]
    if not towns:
        ranked = {}
        for rows in _infra._places().values():
            for p in rows:
                fc = str(p.get("feature_code", ""))
                if p["province"] == province and (fc.startswith(("PPLA", "PPLC"))
                                                  or (p.get("population") or 0) >= 10000):
                    ranked[p["name"]] = max(ranked.get(p["name"], 0), int(p.get("population") or 0))
        towns = sorted(ranked, key=lambda n: -ranked[n])[:max_towns]
    q = [f"{province} {t}" for t in INFRA_PROVINCE_TERMS]
    for t in towns:
        q += [f"{t} {term}" for term in INFRA_TERMS]
    return q


def blocked_outlet(item: dict) -> bool:
    """Batch 4: outlets that cover one foreign city (Newcastle Herald,
    Belfast Telegraph...) are dropped before a signal is built."""
    return _infra.foreign_outlet(item.get("title", ""), item.get("source_name", ""))


def keep_for_town(item: dict, query: str | None = None, area_town: dict | None = None) -> bool:
    """Batch 4: a town keyword search drops stories that are about somewhere
    else. "Musina protest" also returns Durban and Tunisia protests;
    "Newcastle murder" returns Newcastle NSW. Stories that name no place are
    kept, and a query with no recognisable town keeps everything.

    Batch 8: in town mode a query with no recognisable town ("Beitbridge
    border", "Tshamutumbu") is checked against the run's own town instead
    of keeping everything."""
    town = _infra.query_town(query if query is not None else item.get("query", "")) or area_town
    if not town:
        return True
    text = f"{item.get('title', '')} {_strip_html(item.get('description', ''))}"
    return _infra.town_search_off_target(text, town) is None


def run_collector(days: int = DEFAULT_DAYS, max_queries: int = DEFAULT_MAX_QUERIES,
                  keywords: list[str] | None = None,
                  dry_run: bool = False,
                  infra_province: str | None = None,
                  pi: bool = False, pi_province: str | None = None,
                  start_date: str | None = None,
                  area_town: dict | None = None) -> dict:
    """
    Main collection function.
    Returns a summary dict for pipeline telemetry.

    start_date ("1 October" or YYYY-MM-DD, SAST) replaces the count-back
    window with a fixed start (Batch 6 step 2, G12). FORGE_WINDOW_START sets
    it too. Unset, the run behaves exactly as before.

    Batch 8: keyword and infrastructure searches get the recent-only limit
    (when:Nd) the PI preset already used. area_town (a gazetteer place, set
    by town mode) is the town the area check falls back to. Actor mode, the
    scheduled default, is unchanged.
    """
    start_time = time.time()
    window = _rw.RunWindow.build(days=days, start=start_date)
    cutoff = None
    if window.start:
        days = window.query_days(default=days)
        cutoff = window.cutoff()
    print(f"[gnews] Generalized News Monitor starting")
    print(f"[gnews] DB: {DB_PATH}")
    print(f"[gnews] Days: {days} | Max queries: {max_queries} | Dry run: {dry_run}")
    print(f"[gnews] Publication window: {window.describe()}")

    # Resolve query list
    pi_query_set: set = set()
    if pi or pi_province:
        # when:Nd asks Google News for recent stories; PI searches without it
        # mostly return months-old coverage, which the window then drops.
        pi_list = [f"{q} when:{days}d" for q in _pi.pi_queries(pi_province)]
        pi_query_set = set(pi_list)
        queries = ([recent(q, days) for q in (keywords or [])] + pi_list)[:max_queries]
        print(f"[gnews] Priority Intelligence preset{' for ' + pi_province if pi_province else ''}: "
              f"{len(queries)} queries")
    elif infra_province:
        queries = [recent(q, days) for q in (keywords or []) + infra_queries(infra_province)]
        queries = queries[:max_queries]
        print(f"[gnews] Infrastructure preset for {infra_province}: {len(queries)} queries")
    elif keywords:
        queries = [recent(q, days) for q in keywords][:max_queries]
        print(f"[gnews] Using {len(queries)} CLI keyword(s): {queries}")
    else:
        queries = _load_actor_queries(max_queries)
        print(f"[gnews] Loaded {len(queries)} actor queries from database")

    if not queries:
        print("[gnews] No queries to process — exiting. Actor mode needs actors in "
              "the DB; pass --keywords or --infra-province to search anyway.")
        duration = time.time() - start_time
        log_run(DB_PATH, SOURCE_ID, "success", 0, 0, duration)
        return {"status": "done", "fetched": 0, "inserted": 0, "duration_s": duration}

    # Collect from Google News RSS
    all_signals: list[dict] = []
    total_articles = 0
    off_province = 0
    foreign_dropped = 0
    off_town = 0
    articles_tried = articles_read = before_start = 0
    seen_ids: set[str] = set()

    for i, query in enumerate(queries):
        print(f"[gnews] [{i+1}/{len(queries)}] Searching for: {query}")

        url = _build_rss_url(query)
        xml_bytes = _fetch_rss(url)

        if xml_bytes is None:
            print(f"[gnews]   Fetch failed — skipping")
            if i < len(queries) - 1:
                time.sleep(REQUEST_DELAY)
            continue

        items = (_parse_rss_items(xml_bytes, query, days, cutoff=cutoff) if cutoff
                 else _parse_rss_items(xml_bytes, query, days))
        print(f"[gnews]   Found {len(items)} articles")
        total_articles += len(items)

        # Determine crime context for the entire query
        # PI preset searches return many foreign and unrelated stories; they
        # must not land in the killings queue (CRIME_INTEL) just because the
        # query had a crime word. PI routing still sends a PI story that is
        # also a killing home to CRIME_INTEL as an escalation candidate.
        is_crime = False if query in pi_query_set else _is_crime_context(query)
        town_run = bool(keywords) and not infra_province and not pi_query_set

        # Build signals from items
        for item in items:
            try:
                if blocked_outlet(item):
                    foreign_dropped += 1
                    continue
                if town_run and not keep_for_town(item, query, area_town):
                    off_town += 1
                    continue
                if infra_province and not _infra.province_mentioned(
                        f"{item['title']} {_strip_html(item.get('description', ''))}", infra_province):
                    off_province += 1
                    continue
                sig = build_signal(item, is_crime, province=infra_province,
                                   window_start=window.start)
                # Batch 6 step 3: read the article of a shortlisted signal
                # (off unless --read-articles / FORGE_ARTICLE_READER=1).
                reading = _art.read(item.get("link", ""), (item.get("pubdate_parsed") or "")[:10] or None,
                                    sig["stream"], json.loads(sig["metadata_json"] or "{}"))
                if reading is not None:
                    articles_tried += 1
                    if reading.get("status") == "read":
                        articles_read += 1
                    sig = build_signal(item, is_crime, province=infra_province, reading=reading,
                                       window_start=window.start)
                    if _art.before_window(json.loads(sig["metadata_json"] or "{}"), window):
                        before_start += 1
                        continue
                if sig["external_id"] in seen_ids:
                    continue  # the same story from two queries
                seen_ids.add(sig["external_id"])
                all_signals.append(sig)
            except Exception as e:
                print(f"[gnews]   Signal build error: {e}")

        # Courteous delay between fetches
        if i < len(queries) - 1:
            time.sleep(REQUEST_DELAY)

    print(f"[gnews] Total articles found: {total_articles}")
    print(f"[gnews] Signals built: {len(all_signals)}")
    if infra_province:
        print(f"[gnews] Dropped {off_province} stories that name no place in {infra_province}")
    if foreign_dropped:
        print(f"[gnews] Dropped {foreign_dropped} stories from foreign local outlets")
    if off_town:
        print(f"[gnews] Dropped {off_town} town-search stories that name neither the town nor a place near it")
    if _art.reader_enabled():
        print(f"[gnews] Article reader: tried {articles_tried}, read {articles_read}, "
              f"dropped {before_start} whose incident date is before the run start")

    # Stream distribution
    stream_counts: dict[str, int] = {}
    for s in all_signals:
        stream_counts[s["stream"]] = stream_counts.get(s["stream"], 0) + 1
    for stream, count in sorted(stream_counts.items()):
        print(f"[gnews]   {stream}: {count}")

    # Persist
    inserted = persist_signals(all_signals, dry_run=dry_run)
    duration = round(time.time() - start_time, 2)

    if not dry_run:
        print(f"[gnews] Inserted {inserted} new signals ({len(all_signals) - inserted} duplicates)")
    print(f"[gnews] Done in {duration}s")

    log_run(DB_PATH, SOURCE_ID, "success", total_articles, inserted, duration)

    return {
        "status": "done",
        "queries": len(queries),
        "fetched": total_articles,
        "built": len(all_signals),
        "inserted": inserted,
        "duration_s": duration,
        "stream_counts": stream_counts,
        "off_province": off_province,
        "articles_tried": articles_tried,
        "articles_read": articles_read,
    }


# ── Mega-runner adapter ──────────────────────────────────────────────────────

async def async_main():
    """Entry point for mega_ingest.py async collector dispatch."""
    run_collector()


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="FORGE Generalized News Monitor (Google News RSS)"
    )
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS,
                        help=f"Fetch articles from the last N days (default: {DEFAULT_DAYS})")
    parser.add_argument("--max-queries", type=int, default=DEFAULT_MAX_QUERIES,
                        help=f"Maximum number of actor queries to search (default: {DEFAULT_MAX_QUERIES})")
    parser.add_argument("--keywords", type=str, default="",
                        help="Comma-separated keywords to search (overrides actor DB query)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and parse without writing to database")
    parser.add_argument("--infra-province", type=str, default=None,
                        help="Infrastructure preset: town x keyword queries for this province "
                             "(e.g. Limpopo); drops stories that name no place in it")

    parser.add_argument("--pi", action="store_true",
                        help="Priority Intelligence preset: national organised, political and "
                             "state-level crime searches (raise --max-queries to run them all)")
    parser.add_argument("--pi-province", type=str, default=None,
                        help="Priority Intelligence preset plus province-named searches")

    parser.add_argument("--from", dest="window_start", default=None,
                        help="Fixed window start, SAST (YYYY-MM-DD or '1 October'); "
                             "replaces --days when given")
    parser.add_argument("--read-articles", action="store_true",
                        help="Batch 6: read the article of each shortlisted signal "
                             "(off by default; outlet permissions apply)")

    args = parser.parse_args()
    if args.read_articles:
        _art.READ_ARTICLES = True

    kw_list = None
    if args.keywords:
        kw_list = [k.strip() for k in args.keywords.split(",") if k.strip()]

    run_collector(
        days=args.days,
        max_queries=args.max_queries,
        keywords=kw_list,
        dry_run=args.dry_run,
        infra_province=args.infra_province,
        pi=args.pi,
        pi_province=args.pi_province,
        start_date=args.window_start,
    )
