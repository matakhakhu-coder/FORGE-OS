"""Location and date scoped research queue for new public map pins.

This is the request/review layer around FORGE's existing town-mode collectors.
Collection writes raw signals as usual; candidates stay in this private queue
until a person reviews them. This module deliberately does not publish raw
collector output as a checked map pin.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from flask import Blueprint, jsonify, render_template, request

from core.web.helpers import ADMIN_PASSWORD, BASE_DIR, DB_PATH

orchestrator_bp = Blueprint("orchestrator", __name__)
_RUN_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS pin_research_requests (
  request_id TEXT PRIMARY KEY, town TEXT NOT NULL, start_date TEXT NOT NULL,
  end_date TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, result_count INTEGER NOT NULL DEFAULT 0,
  error TEXT, summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS pin_research_candidates (
  request_id TEXT NOT NULL, signal_id TEXT NOT NULL, review_status TEXT NOT NULL DEFAULT 'pending',
  candidate_json TEXT NOT NULL, decided_at TEXT, decision_note TEXT, published_event_id INTEGER,
  PRIMARY KEY (request_id, signal_id),
  FOREIGN KEY(request_id) REFERENCES pin_research_requests(request_id)
);
CREATE INDEX IF NOT EXISTS idx_pin_research_status ON pin_research_requests(status, created_at);
"""


def _conn():
    if DB_PATH is None:
        raise RuntimeError("Research queue needs a configured FORGE database")
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pin_research_candidates)")}
    if "published_event_id" not in columns:
        conn.execute("ALTER TABLE pin_research_candidates ADD COLUMN published_event_id INTEGER")
    return conn


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _valid_request(body):
    town = str(body.get("town", "")).strip()
    start_raw, end_raw = str(body.get("start_date", "")), str(body.get("end_date", ""))
    if not town or len(town) > 100 or not re.fullmatch(r"[\w .,'’()/-]+", town, re.UNICODE):
        raise ValueError("Enter a town or area name (up to 100 characters).")
    try:
        start, end = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
    except ValueError:
        raise ValueError("Choose valid start and end dates.") from None
    today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=2))).date()
    if start > end:
        raise ValueError("Start date must be on or before end date.")
    if end > today:
        raise ValueError("End date cannot be in the future.")
    if (end - start).days > 60:
        raise ValueError("A search window can be at most 60 days.")
    return town, start.isoformat(), end.isoformat(), (end - start).days + 1


def _run_request(request_id, town, start_date, end_date, days):
    conn = None
    try:
        conn = _conn()
        conn.execute("UPDATE pin_research_requests SET status='running',updated_at=? WHERE request_id=?",
                     (_now(), request_id))
        conn.commit()
        # Reuse the tested town sweep in an isolated process so enabling its
        # article reader cannot change another in-process collector run.
        report_dir = BASE_DIR / "data" / "cache" / "orchestrator" / request_id
        report_dir.mkdir(parents=True, exist_ok=True)
        # Invoke it as a package module so `forage.*` imports resolve when the
        # worker is launched from the repository root on Windows and Linux.
        cmd = [sys.executable, "-m", "forage.collectors.town_mode", "--town", town,
               "--db", str(DB_PATH), "--from", start_date, "--days", str(days),
               "--no-score", "--read-articles", "--report-dir", str(report_dir)]
        proc = subprocess.run(cmd, cwd=str(BASE_DIR), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=1800,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if proc.returncode:
            diagnostic = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip())
            raise RuntimeError(diagnostic[-1800:] or f"Town-mode exited {proc.returncode}")
        report_files = list(report_dir.glob("*.json"))
        if not report_files:
            raise RuntimeError("Town-mode finished without its candidate report.")
        out = json.loads(report_files[0].read_text(encoding="utf-8"))
        rows = out.get("rows", [])
        end = date.fromisoformat(end_date)
        from forage.collectors.article_reader import ArticleCache
        article_cache = ArticleCache()
        for row in rows:
            sid = row.get("signal_id")
            if not sid:
                continue
            raw = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
            if raw is None:
                continue
            item = dict(raw)
            try:
                published_at = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
                if published_at.tzinfo is None:
                    published_at = published_at.replace(tzinfo=timezone.utc)
                published_day = published_at.astimezone(timezone(timedelta(hours=2))).date()
            except (TypeError, ValueError):
                continue
            if published_day < date.fromisoformat(start_date) or published_day > end:
                continue
            try:
                metadata = json.loads(item.get("metadata_json") or "{}")
            except (TypeError, ValueError):
                metadata = {}
            article_url = metadata.get("article_url")
            if article_url and urlparse(str(article_url)).scheme.lower() not in {"http", "https"}:
                article_url = ""
            cached_reading = article_cache.get(article_url) if article_url else None
            body_text = (cached_reading or {}).get("body_text", "")
            read_status = metadata.get("article_status") or ("lead_only" if metadata.get("lead_only") else "not_read")
            body_extraction = (cached_reading or {}).get("body_extraction") or {
                "status": ("extracted" if body_text.strip() else "empty") if read_status == "read" else read_status,
                "characters": len(body_text),
                "completeness": "unverified" if body_text.strip() else "not_available",
            }
            article = {
                "status": read_status,
                "url": article_url or "", "published": metadata.get("article_published"),
                "incident_date": metadata.get("incident_date"),
                "incident_basis": metadata.get("incident_basis"),
                "reason": metadata.get("article_reason"),
                "body_text": body_text,
                "body_extraction": body_extraction,
            }
            url = metadata.get("link") or metadata.get("url") or row.get("link") or ""
            if url and urlparse(str(url)).scheme.lower() not in {"http", "https"}:
                url = ""
            location_candidate = metadata.get("location_candidate") or {}
            candidate = {
                "signal_id": sid, "title": item.get("title") or row.get("title") or "",
                "content": item.get("content") or "", "source": item.get("source") or row.get("source") or "",
                "url": url, "published_at": item.get("timestamp") or "", "stream": item.get("stream") or "",
                "lat": item.get("lat"), "lng": item.get("lng"), "status": item.get("status"),
                "collector": row.get("collector"),
                "place_hint": row.get("place") or location_candidate.get("place") or metadata.get("lead_area"),
                "place_precision": location_candidate.get("precision"),
                "location_note": location_candidate.get("note"),
                "location_candidate": location_candidate,
                "date_hint": row.get("date"), "search_area": town,
                "article": article, "metadata": metadata,
            }
            conn.execute("""INSERT OR IGNORE INTO pin_research_candidates
                (request_id,signal_id,review_status,candidate_json) VALUES (?,?, 'pending', ?)""",
                         (request_id, sid, json.dumps(candidate, ensure_ascii=False)))
        count = conn.execute("SELECT COUNT(*) FROM pin_research_candidates WHERE request_id=?",
                             (request_id,)).fetchone()[0]
        summary = {"window": out.get("window"), "collectors": {
            "google_news": out.get("google_news", {}).get("inserted", 0),
            "civic_intelligence": out.get("civic", {}).get("total_new", 0)},
            "raw_candidates": len(rows),
            "plan": {k: out.get("plan", {}).get(k) for k in
                     ("town", "province", "searches", "places_searched", "local_papers", "local_papers_not_read")},
            "article_pages_read": sum(1 for c in conn.execute(
                "SELECT candidate_json FROM pin_research_candidates WHERE request_id=?", (request_id,))
                if json.loads(c[0]).get("article", {}).get("status") == "read"),
            "article_bodies_extracted": sum(1 for c in conn.execute(
                "SELECT candidate_json FROM pin_research_candidates WHERE request_id=?", (request_id,))
                if json.loads(c[0]).get("article", {}).get("body_extraction", {}).get("status") == "extracted")}
        conn.execute("""UPDATE pin_research_requests SET status='review',updated_at=?,result_count=?,
            summary_json=? WHERE request_id=?""", (_now(), count, json.dumps(summary), request_id))
        conn.commit()
    except Exception as exc:
        if conn is not None:
            conn.execute("UPDATE pin_research_requests SET status='failed',updated_at=?,error=? WHERE request_id=?",
                         (_now(), str(exc)[:1000], request_id))
            conn.commit()
    finally:
        if conn is not None:
            conn.close()
        _RUN_LOCK.release()


@orchestrator_bp.get("/orchestrator")
def orchestrator_page():
    return render_template("orchestrator.html")


@orchestrator_bp.get("/api/orchestrator/requests")
def list_requests():
    conn = _conn()
    try:
        requests = [dict(r) for r in conn.execute(
            "SELECT * FROM pin_research_requests ORDER BY created_at DESC LIMIT 30").fetchall()]
        for r in requests:
            r["summary"] = json.loads(r.pop("summary_json") or "{}")
        return jsonify({"requests": requests})
    finally:
        conn.close()


@orchestrator_bp.get("/api/orchestrator/requests/<request_id>")
def get_request(request_id):
    conn = _conn()
    try:
        req = conn.execute("SELECT * FROM pin_research_requests WHERE request_id=?", (request_id,)).fetchone()
        if req is None:
            return jsonify({"error": "Search request not found."}), 404
        candidates = []
        for r in conn.execute("SELECT * FROM pin_research_candidates WHERE request_id=? ORDER BY signal_id",
                              (request_id,)):
            item = json.loads(r["candidate_json"])
            item.update(review_status=r["review_status"], decision_note=r["decision_note"],
                        published_event_id=r["published_event_id"])
            candidates.append(item)
        request_data = dict(req)
        request_data["summary"] = json.loads(request_data.pop("summary_json") or "{}")
        return jsonify({"request": request_data, "candidates": candidates})
    finally:
        conn.close()


@orchestrator_bp.post("/api/orchestrator/requests")
def start_request():
    try:
        town, start_date, end_date, days = _valid_request(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not _RUN_LOCK.acquire(blocking=False):
        return jsonify({"error": "A targeted search is already running. Wait for it to finish before starting another."}), 409
    request_id, now = str(uuid.uuid4()), _now()
    try:
        conn = _conn()
    except Exception as exc:
        _RUN_LOCK.release()
        return jsonify({"error": f"Could not open FORGE's research queue: {exc}"}), 503
    try:
        conn.execute("""INSERT INTO pin_research_requests
            (request_id,town,start_date,end_date,status,created_at,updated_at)
            VALUES (?,?,?,?,'queued',?,?)""", (request_id, town, start_date, end_date, now, now))
        conn.commit()
    except Exception as exc:
        _RUN_LOCK.release()
        return jsonify({"error": f"Could not save the research request: {exc}"}), 503
    finally:
        conn.close()
    try:
        worker = threading.Thread(target=_run_request,
            args=(request_id, town, start_date, end_date, days), daemon=True)
        worker.start()
    except Exception as exc:
        conn = _conn()
        try:
            conn.execute("UPDATE pin_research_requests SET status='failed',updated_at=?,error=? WHERE request_id=?",
                         (_now(), str(exc)[:1000], request_id))
            conn.commit()
        finally:
            conn.close()
            _RUN_LOCK.release()
        return jsonify({"error": f"Could not start the collector run: {exc}"}), 500
    return jsonify({"request_id": request_id, "status": "queued"}), 202


@orchestrator_bp.post("/api/orchestrator/requests/<request_id>/candidates/<signal_id>/decision")
def decide_candidate(request_id, signal_id):
    body = request.get_json(silent=True) or {}
    decision = body.get("decision")
    note = str(body.get("note") or "").strip()[:500]
    if decision not in {"approve_for_pin_review", "hold", "reject"}:
        return jsonify({"error": "Decision must be approve_for_pin_review, hold, or reject."}), 400
    conn = _conn()
    try:
        candidate = conn.execute("SELECT published_event_id FROM pin_research_candidates WHERE request_id=? AND signal_id=?",
                                 (request_id, signal_id)).fetchone()
        if candidate is None:
            return jsonify({"error": "Candidate not found in this search."}), 404
        if candidate["published_event_id"]:
            return jsonify({"error": "This candidate is already published and can no longer be reclassified."}), 409
        cur = conn.execute("""UPDATE pin_research_candidates SET review_status=?,decision_note=?,decided_at=?
            WHERE request_id=? AND signal_id=?""", (decision, note, _now(), request_id, signal_id))
        conn.commit()
        if not cur.rowcount:
            return jsonify({"error": "Candidate not found in this search."}), 404
        return jsonify({"status": decision, "signal_id": signal_id})
    finally:
        conn.close()


@orchestrator_bp.post("/api/orchestrator/requests/<request_id>/candidates/<signal_id>/publish")
def publish_candidate(request_id, signal_id):
    """Publish an approved research candidate as a live map event with linked source records."""
    body = request.get_json(silent=True) or {}
    if str(body.get("password") or "") != ADMIN_PASSWORD:
        return jsonify({"error": "Enter the correct admin password to publish this event."}), 403

    title = str(body.get("title") or "").strip()[:200]
    summary = str(body.get("summary") or "").strip()[:10000]
    event_date = str(body.get("date") or "").strip()
    location = str(body.get("location") or "").strip()[:300]
    category = str(body.get("category") or "Other").strip()
    evidence_text = str(body.get("evidence_urls") or "")
    source_text = str(body.get("source_text") or "").strip()[:20000]
    allowed_categories = {"Election", "Security", "Civil Unrest", "Legislative", "Economic",
                          "Diplomatic", "Military", "Social", "Other"}
    if not title:
        return jsonify({"error": "Event title is required."}), 400
    if not summary:
        return jsonify({"error": "Add an event summary before publishing."}), 400
    if not event_date:
        return jsonify({"error": "Add the incident date before publishing."}), 400
    if not location:
        return jsonify({"error": "Add the event location before publishing."}), 400
    if not source_text:
        return jsonify({"error": "Attach source text or a report excerpt before publishing."}), 400
    if category not in allowed_categories:
        return jsonify({"error": "Choose a valid event category."}), 400
    if event_date:
        try:
            date.fromisoformat(event_date)
        except ValueError:
            return jsonify({"error": "Enter a valid event date."}), 400

    try:
        raw_lat, raw_lng = str(body.get("latitude") or "").strip(), str(body.get("longitude") or "").strip()
        lat = float(raw_lat) if raw_lat else None
        lng = float(raw_lng) if raw_lng else None
        if lat is None or lng is None:
            return jsonify({"error": "Add both coordinates to publish this as a map pin."}), 400
        if (lat is None) != (lng is None):
            raise ValueError
        if lat is not None and not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "Enter both valid coordinates, or leave both blank."}), 400

    evidence_urls = []
    for raw_url in evidence_text.splitlines():
        url = raw_url.strip()
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return jsonify({"error": f"Evidence link must be a full http or https URL: {url[:120]}"}), 400
        if url not in evidence_urls:
            evidence_urls.append(url)
    if not evidence_urls:
        return jsonify({"error": "Add at least one source URL before publishing."}), 400
    if len(evidence_urls) > 10:
        return jsonify({"error": "Attach up to 10 source URLs per event."}), 400

    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        candidate = conn.execute("""SELECT c.review_status,c.published_event_id,c.candidate_json
            FROM pin_research_candidates c WHERE c.request_id=? AND c.signal_id=?""",
            (request_id, signal_id)).fetchone()
        if candidate is None:
            return jsonify({"error": "Candidate not found in this search."}), 404
        if candidate["published_event_id"]:
            event_id = candidate["published_event_id"]
            return jsonify({"status": "published", "event_id": event_id,
                            "event_url": f"/event/{event_id}", "already_published": True})
        if candidate["review_status"] != "approve_for_pin_review":
            return jsonify({"error": "Approve this candidate for pin review before publishing."}), 409
        item = json.loads(candidate["candidate_json"] or "{}")
        event_cur = conn.execute("""INSERT INTO events
            (title,summary,date,location,latitude,longitude,category,source_type)
            VALUES (?,?,?,?,?,?,?,'live')""",
            (title, summary or None, event_date or None, location or None, lat, lng, category))
        event_id = event_cur.lastrowid
        source_excerpt = source_text or str(item.get("content") or "")[:20000]
        for index, url in enumerate(evidence_urls):
            host = (urlparse(url).netloc or "source").removeprefix("www.")[:100]
            conn.execute("""INSERT INTO artifacts
                (title,description,type,date,location,latitude,longitude,tags,source,event_id,
                 raw_text_cache,processing_status)
                VALUES (?,?, 'news', ?,?,?,?,?, 'media', ?,?,?)""",
                (f"{title} — {host}"[:200], f"Source URL: {url} · Article extraction may be incomplete.", event_date or None,
                 location or None, lat, lng, "orchestrator,source", event_id,
                 source_excerpt if index == 0 and source_excerpt else None,
                 "done" if index == 0 and source_excerpt else "skipped"))
        conn.execute("UPDATE signals SET status='promoted' WHERE signal_id=?", (signal_id,))
        conn.execute("""UPDATE pin_research_candidates SET review_status='published',
            published_event_id=?,decided_at=?,decision_note=? WHERE request_id=? AND signal_id=?""",
            (event_id, _now(), f"Published as event {event_id}", request_id, signal_id))
        conn.commit()
        return jsonify({"status": "published", "event_id": event_id, "event_url": f"/event/{event_id}"})
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": f"Could not publish event: {exc}"}), 500
    finally:
        conn.close()
