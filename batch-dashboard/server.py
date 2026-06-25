#!/usr/bin/env python3
"""
Batch Dashboard — Flask API backend.
Serves the dashboard UI and provides endpoints to trigger scraping,
site building, and email outreach.

Usage:
    python3 ~/batch-dashboard/server.py
    Open http://localhost:8080
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path.home()))  # Local mode: import pipeline modules from home
sys.path.insert(0, os.environ.get("PIPELINE_BASE_DIR", str(Path.home())))  # Cloud mode

try:
    from flask import Flask, jsonify, request, render_template, send_from_directory
except ImportError:
    print("Flask not installed. Run: pip install flask")
    sys.exit(1)

try:
    from pipeline_config import BATCHES_DIR, LEADS_DIR, SEND_CONFIG_PATH as _SCP, PORT, HOST, ensure_dirs
    HOME = Path(os.environ.get("PIPELINE_BASE_DIR", str(Path.home())))
except ImportError:
    HOME = Path.home()
    BATCHES_DIR = HOME / "batches"
    LEADS_DIR = HOME / "leads"
    PORT = 8080
    HOST = "0.0.0.0"
    def ensure_dirs():
        BATCHES_DIR.mkdir(exist_ok=True)
        LEADS_DIR.mkdir(exist_ok=True)

app = Flask(__name__,
            template_folder=str(Path(__file__).parent / "templates"),
            static_folder=str(Path(__file__).parent / "static"))


def validate_path(user_path: str, allowed_root: Path) -> bool:
    """Validate that a path is within the allowed directory. Prevents path traversal."""
    try:
        resolved = Path(user_path).resolve()
        return str(resolved).startswith(str(allowed_root.resolve()))
    except Exception:
        return False

# Track running processes
active_processes = {}

# ─── Helpers ─────────────────────────────────────────────────────────────────

def run_script_background(cmd: list, batch_id: str, stage: str):
    """Run a Python script in background and track it."""
    def runner():
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            active_processes[batch_id] = {"process": proc, "stage": stage, "started": datetime.now(timezone.utc).isoformat()}
            proc.wait()
        finally:
            if batch_id in active_processes:
                del active_processes[batch_id]

    t = threading.Thread(target=runner, daemon=True)
    t.start()


def get_all_batches() -> list[dict]:
    """List all batch manifests."""
    batches = []
    if not BATCHES_DIR.exists():
        return batches
    for batch_dir in sorted(BATCHES_DIR.iterdir(), reverse=True):
        manifest_path = batch_dir / "manifest.json"
        if manifest_path.exists():
            with open(manifest_path) as f:
                manifest = json.load(f)
            batches.append({
                "batch_id": manifest.get("batch_id", batch_dir.name),
                "industry": manifest.get("industry", "unknown"),
                "location": manifest.get("location", "unknown"),
                "language": manifest.get("language", "English"),
                "created_at": manifest.get("created_at", ""),
                "stats": manifest.get("stats", {}),
                "path": str(manifest_path),
            })
    return batches

# ─── Pages ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/mission")
def mission():
    return render_template("execution.html")

# ─── API: Batches ────────────────────────────────────────────────────────────

@app.route("/api/batches")
def api_batches():
    return jsonify(get_all_batches())


@app.route("/api/batch/<batch_id>")
def api_batch(batch_id):
    manifest_path = BATCHES_DIR / batch_id / "manifest.json"
    if not manifest_path.exists():
        return jsonify({"error": "Batch not found"}), 404
    with open(manifest_path) as f:
        return jsonify(json.load(f))


@app.route("/api/batch/<batch_id>/logs/<slug>")
def api_batch_log(batch_id, slug):
    log_path = BATCHES_DIR / batch_id / "logs" / f"{slug}.log"
    if not log_path.exists():
        return jsonify({"error": "Log not found"}), 404
    return log_path.read_text(), 200, {"Content-Type": "text/plain"}

# ─── API: Scrape ─────────────────────────────────────────────────────────────

@app.route("/api/scrape", methods=["POST"])
def api_scrape():
    data = request.json or {}
    industry = data.get("industry", "general")
    location = data.get("location", "Unknown")
    count = data.get("count", 100)

    cmd = [
        sys.executable, str(HOME / "scrape_leads.py"),
        "--industry", industry,
        "--location", location,
        "--count", str(count),
    ]

    batch_id = f"scrape_{industry}_{datetime.now().strftime('%H%M%S')}"
    run_script_background(cmd, batch_id, "scraping")

    return jsonify({"status": "started", "batch_id": batch_id, "stage": "scraping"})

# ─── API: Build Sites ───────────────────────────────────────────────────────

@app.route("/api/build", methods=["POST"])
def api_build():
    data = request.json or {}
    csv_path = data.get("csv_path", "")
    concurrency = data.get("concurrency", 3)
    min_rating = data.get("min_rating")
    min_reviews = data.get("min_reviews")

    if not csv_path or not Path(csv_path).exists():
        return jsonify({"error": f"CSV not found: {csv_path}"}), 400

    cmd = [
        sys.executable, str(HOME / "batch_sites.py"),
        csv_path,
        "--concurrency", str(concurrency),
    ]
    if min_rating:
        cmd += ["--min-rating", str(min_rating)]
    if min_reviews:
        cmd += ["--min-reviews", str(min_reviews)]

    batch_id = f"build_{datetime.now().strftime('%H%M%S')}"
    run_script_background(cmd, batch_id, "building")

    return jsonify({"status": "started", "batch_id": batch_id, "stage": "building"})

# ─── API: Outreach ───────────────────────────────────────────────────────────

@app.route("/api/outreach", methods=["POST"])
def api_outreach():
    data = request.json or {}
    manifest_path = data.get("manifest_path", "")
    sender_name = data.get("sender_name", "")
    sender_phone = data.get("sender_phone", "")
    delay = data.get("delay", 30)
    dry_run = data.get("dry_run", False)
    test_email = data.get("test_email", "")

    if not manifest_path or not Path(manifest_path).exists() or not validate_path(manifest_path, BATCHES_DIR):
        return jsonify({"error": "Invalid manifest path"}), 400

    cmd = [
        sys.executable, str(HOME / "batch_outreach.py"),
        manifest_path,
        "--delay", str(delay),
        "--sender-name", sender_name,
        "--sender-phone", sender_phone,
    ]
    if dry_run:
        cmd.append("--dry-run")
    if test_email:
        cmd += ["--test-email", test_email]

    batch_id = f"outreach_{datetime.now().strftime('%H%M%S')}"
    run_script_background(cmd, batch_id, "emailing")

    return jsonify({"status": "started", "batch_id": batch_id, "stage": "emailing"})

# ─── API: Full Pipeline ─────────────────────────────────────────────────────

@app.route("/api/pipeline", methods=["POST"])
def api_pipeline():
    """Full pipeline: scrape -> build -> outreach."""
    data = request.json or {}
    industry = data.get("industry", "general")
    location = data.get("location", "Unknown")
    count = data.get("count", 100)
    concurrency = data.get("concurrency", 3)
    sender_name = data.get("sender_name", "")
    sender_phone = data.get("sender_phone", "")
    delay = data.get("delay", 30)

    def pipeline_runner():
        try:
            # Step 1: Scrape
            scrape_cmd = [
                sys.executable, str(HOME / "scrape_leads.py"),
                "--industry", industry,
                "--location", location,
                "--count", str(count),
            ]
            proc = subprocess.run(scrape_cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                print(f"Pipeline: Scrape failed: {proc.stderr}")
                return

            # Find the CSV that was just created
            loc_clean = location.replace(",", "").replace(" ", "-").title()
            ind_slug = industry.capitalize()
            csv_pattern = f"{ind_slug}-leads-"
            csv_file = None
            if LEADS_DIR.exists():
                csvs = sorted(LEADS_DIR.glob(f"{csv_pattern}*.csv"), key=os.path.getmtime, reverse=True)
                if csvs:
                    csv_file = str(csvs[0])

            if not csv_file:
                print("Pipeline: Could not find scraped CSV")
                return

            # Step 2: Build sites
            build_cmd = [
                sys.executable, str(HOME / "batch_sites.py"),
                csv_file,
                "--concurrency", str(concurrency),
            ]
            proc = subprocess.run(build_cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                print(f"Pipeline: Build failed: {proc.stderr}")
                return

            # Find the manifest
            manifest_file = None
            if BATCHES_DIR.exists():
                manifests = sorted(BATCHES_DIR.glob("*/manifest.json"), key=os.path.getmtime, reverse=True)
                if manifests:
                    manifest_file = str(manifests[0])

            if not manifest_file:
                print("Pipeline: Could not find manifest")
                return

            # Step 3: Outreach
            if sender_name:
                outreach_cmd = [
                    sys.executable, str(HOME / "batch_outreach.py"),
                    manifest_file,
                    "--delay", str(delay),
                    "--sender-name", sender_name,
                    "--sender-phone", sender_phone,
                ]
                subprocess.run(outreach_cmd, capture_output=True, text=True)

        finally:
            if "pipeline" in active_processes:
                del active_processes["pipeline"]

    active_processes["pipeline"] = {"stage": "scraping", "started": datetime.now(timezone.utc).isoformat()}
    t = threading.Thread(target=pipeline_runner, daemon=True)
    t.start()

    return jsonify({"status": "started", "stage": "pipeline"})

# ─── API: Status ─────────────────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    """Get status of running processes."""
    return jsonify({
        "active": {k: {"stage": v["stage"], "started": v.get("started")} for k, v in active_processes.items()},
        "batches_count": len(get_all_batches()),
    })

# ─── API: Leads ──────────────────────────────────────────────────────────────

@app.route("/api/leads")
def api_leads():
    """List available CSV files in ~/leads/."""
    csvs = []
    if LEADS_DIR.exists():
        for f in sorted(LEADS_DIR.glob("*.csv"), key=os.path.getmtime, reverse=True):
            csvs.append({"name": f.name, "path": str(f), "size": f.stat().st_size})
    return jsonify(csvs)

# ─── API: Resume ─────────────────────────────────────────────────────────────

@app.route("/api/resume", methods=["POST"])
def api_resume():
    data = request.json or {}
    manifest_path = data.get("manifest_path", "")
    concurrency = data.get("concurrency", 3)

    if not manifest_path or not Path(manifest_path).exists() or not validate_path(manifest_path, BATCHES_DIR):
        return jsonify({"error": "Invalid manifest path"}), 400

    cmd = [
        sys.executable, str(HOME / "batch_sites.py"),
        "--resume", manifest_path,
        "--concurrency", str(concurrency),
    ]

    batch_id = f"resume_{datetime.now().strftime('%H%M%S')}"
    run_script_background(cmd, batch_id, "building")

    return jsonify({"status": "started", "batch_id": batch_id})

# ─── API: Delete ─────────────────────────────────────────────────────────────

@app.route("/api/batch/<batch_id>", methods=["DELETE"])
def api_delete_batch(batch_id):
    import shutil
    batch_dir = BATCHES_DIR / batch_id
    if batch_dir.exists():
        shutil.rmtree(batch_dir)
        return jsonify({"status": "deleted"})
    return jsonify({"error": "Not found"}), 404

# ─── API: Domains & Send Config ──────────────────────────────────────────────

SEND_CONFIG_PATH = HOME / "send_config.json"


def load_send_config() -> dict:
    if SEND_CONFIG_PATH.exists():
        with open(SEND_CONFIG_PATH) as f:
            return json.load(f)
    return {}


@app.route("/api/domains")
def api_domains():
    """Get domain health and warm-up status."""
    config = load_send_config()
    domains = config.get("domains", {})
    total_limit = sum(d.get("daily_limit", 0) for d in domains.values())
    total_sent = sum(d.get("sent_today", 0) for d in domains.values())
    return jsonify({
        "domains": domains,
        "total_capacity": total_limit,
        "total_sent": total_sent,
        "remaining": total_limit - total_sent,
    })


@app.route("/api/send-queue")
def api_send_queue():
    """Get send window status and queue info."""
    config = load_send_config()
    now = datetime.now()
    current_time = now.strftime("%H:%M")

    # Check current window
    windows = config.get("send_windows", {})
    in_window = False
    current_label = "closed"
    for key in ["primary", "secondary", "tertiary"]:
        w = windows.get(key, {})
        if w.get("start", "") <= current_time <= w.get("end", ""):
            in_window = True
            current_label = w.get("label", key)
            break

    # Next window
    next_window = None
    if not in_window:
        for key in ["primary", "secondary", "tertiary"]:
            w = windows.get(key, {})
            if current_time < w.get("start", ""):
                next_window = f"{w['label']} ({w['start']}–{w['end']})"
                break
        if not next_window:
            primary = windows.get("primary", {})
            next_window = f"tomorrow morning ({primary.get('start', '07:30')})"

    # Count queued emails across batches
    queued = 0
    for batch_dir in BATCHES_DIR.iterdir():
        mp = batch_dir / "manifest.json"
        if mp.exists():
            with open(mp) as f:
                m = json.load(f)
            for lead in m.get("leads", []):
                if lead.get("status") == "succeeded" and lead.get("email") and not lead.get("email_status"):
                    queued += 1

    is_weekend = now.weekday() >= 5
    return jsonify({
        "in_window": in_window,
        "current_window": current_label,
        "next_window": next_window,
        "is_weekend": is_weekend,
        "queued_emails": queued,
        "current_time": current_time,
    })


# ─── API: Capacity ───────────────────────────────────────────────────────────

@app.route("/api/capacity")
def api_capacity():
    """Get real-time operational capacity."""
    config = load_send_config()
    domains = config.get("domains", {})

    # Send capacity
    send_limit = sum(d.get("daily_limit", 0) for d in domains.values())
    send_sent = sum(d.get("sent_today", 0) for d in domains.values())

    # Count pipeline state across all batches
    total_built = 0
    total_emails_sent = 0
    total_replies = 0
    total_closes = 0
    active_conversations = 0

    for batch_dir in BATCHES_DIR.iterdir():
        mp = batch_dir / "manifest.json"
        if not mp.exists():
            continue
        with open(mp) as f:
            m = json.load(f)
        for lead in m.get("leads", []):
            if lead.get("status") == "succeeded":
                total_built += 1
            if lead.get("email_status") == "sent":
                total_emails_sent += 1
            if lead.get("email_status") in ("replied", "in_conversation"):
                total_replies += 1
                active_conversations += 1
            if lead.get("migration_status") in ("awaiting_payment", "migration_live"):
                total_closes += 1

    operator = config.get("operator", {})
    max_replies = operator.get("max_reply_queue", 15)
    max_closes = operator.get("max_closes_per_day", 4)

    # Velocity
    reply_rate = 0.09
    close_from_reply = 0.40
    emails_per_reply = round(1 / reply_rate, 1) if reply_rate > 0 else 0
    replies_per_close = round(1 / close_from_reply, 1) if close_from_reply > 0 else 0

    # Bottleneck detection
    bottleneck = None
    if send_limit - send_sent <= 0:
        bottleneck = "send"
    elif active_conversations >= max_replies:
        bottleneck = "reply"
    elif total_closes >= max_closes:
        bottleneck = "close"

    # Pace
    pace = "on_pace"
    if bottleneck:
        pace = "overloaded"
    elif send_sent < send_limit * 0.3 and total_built > send_limit * 2:
        pace = "behind"

    return jsonify({
        "build": {"max_per_day": 100, "built_today": total_built, "remaining": max(0, 100 - total_built)},
        "send": {"max_per_day": send_limit, "sent_today": send_sent, "remaining": max(0, send_limit - send_sent)},
        "reply": {"active": active_conversations, "max": max_replies, "overloaded": active_conversations >= max_replies},
        "close": {"in_progress": total_closes, "max_per_day": max_closes, "available": max(0, max_closes - total_closes)},
        "velocity": {"emails_per_reply": emails_per_reply, "replies_per_close": replies_per_close, "pace": pace},
        "bottleneck": bottleneck,
    })


# ─── API: Priorities ─────────────────────────────────────────────────────────

@app.route("/api/priorities")
def api_priorities():
    """Get operator priority queue based on current state."""
    config = load_send_config()
    domains = config.get("domains", {})
    operator = config.get("operator", {})

    # Gather state
    replies_pending = 0
    deals_in_progress = 0
    queued_emails = 0
    sites_to_build = 0
    sites_to_review = 0

    for batch_dir in BATCHES_DIR.iterdir():
        mp = batch_dir / "manifest.json"
        if not mp.exists():
            continue
        with open(mp) as f:
            m = json.load(f)
        for lead in m.get("leads", []):
            if lead.get("email_status") in ("replied", "in_conversation"):
                replies_pending += 1
            if lead.get("migration_status") == "awaiting_payment":
                deals_in_progress += 1
            if lead.get("status") == "succeeded" and lead.get("email") and not lead.get("email_status"):
                queued_emails += 1
            if lead.get("status") == "pending":
                sites_to_build += 1
            if lead.get("status") == "succeeded" and lead.get("deployment_status") == "needs_fix":
                sites_to_review += 1

    # Check send window
    now = datetime.now()
    current_time = now.strftime("%H:%M")
    windows = config.get("send_windows", {})
    in_window = False
    window_label = ""
    window_closes = ""
    for key in ["primary", "secondary", "tertiary"]:
        w = windows.get(key, {})
        if w.get("start", "") <= current_time <= w.get("end", ""):
            in_window = True
            window_label = w.get("label", key)
            window_closes = w.get("end", "")
            break

    # Domain risk
    any_high_risk = any(d.get("risk_level") == "high" for d in domains.values())
    any_medium_risk = any(d.get("risk_level") == "medium" for d in domains.values())

    # Build priority list
    priorities = []
    auto_actions = []

    # Priority 1: Replies (always first)
    if replies_pending > 0:
        priorities.append({
            "task": f"Reply to {replies_pending} lead{'s' if replies_pending != 1 else ''}",
            "reason": "Warm leads cool fast — respond within 1 hour",
            "urgency": "high"
        })

    # Priority 2: Close deals
    if deals_in_progress > 0:
        priorities.append({
            "task": f"Close {deals_in_progress} deal{'s' if deals_in_progress != 1 else ''} in progress",
            "reason": "Revenue > volume",
            "urgency": "high"
        })

    # Priority 3: Send emails (if window open)
    if in_window and queued_emails > 0:
        send_remaining = sum(d.get("daily_limit", 0) - d.get("sent_today", 0) for d in domains.values())
        can_send = min(queued_emails, send_remaining)
        if can_send > 0:
            priorities.append({
                "task": f"Send {can_send} queued emails ({window_label} window)",
                "reason": f"Window closes at {window_closes}",
                "urgency": "medium"
            })

    # Priority 4: Review sites
    if sites_to_review > 0:
        priorities.append({
            "task": f"Review {sites_to_review} sites needing fixes",
            "reason": "Blocking email sends",
            "urgency": "medium"
        })

    # Priority 5: Build sites
    if sites_to_build > 0 and replies_pending < operator.get("pause_builds_at_reply_count", 10):
        priorities.append({
            "task": f"Build {min(sites_to_build, 20)} new sites",
            "reason": "Pipeline needs feeding",
            "urgency": "low"
        })

    # Auto-actions
    if replies_pending >= operator.get("pause_builds_at_reply_count", 10):
        auto_actions.append(f"Builds paused — reply queue at {replies_pending}")
    if any_high_risk:
        auto_actions.append("Send volume reduced — domain risk HIGH")
    if any_medium_risk and not any_high_risk:
        auto_actions.append("Monitor domain health — risk level MEDIUM")
    if not in_window and queued_emails > 0:
        auto_actions.append(f"{queued_emails} emails queued — waiting for next send window")

    return jsonify({
        "priorities": priorities[:5],
        "auto_actions": auto_actions,
        "state": {
            "replies_pending": replies_pending,
            "deals_in_progress": deals_in_progress,
            "queued_emails": queued_emails,
            "in_send_window": in_window,
            "domain_risk_high": any_high_risk,
        }
    })


# ─── API: Reply Intelligence ─────────────────────────────────────────────────

@app.route("/api/replies")
def api_replies():
    """Get reply queue."""
    from reply_intel import get_reply_queue
    return jsonify(get_reply_queue())


@app.route("/api/reply/<reply_id>")
def api_reply(reply_id):
    """Get single reply record."""
    from reply_intel import get_reply_record
    record = get_reply_record(reply_id)
    if not record:
        return jsonify({"error": "Not found"}), 404
    return jsonify(record)


@app.route("/api/reply/classify", methods=["POST"])
def api_classify_reply():
    """Classify an inbound reply and generate draft."""
    from reply_intel import classify_reply, generate_draft, create_reply_record
    data = request.json or {}
    reply_text = data.get("reply_text", "")
    batch_id = data.get("batch_id", "")
    lead_index = data.get("lead_index", 0)

    if not reply_text:
        return jsonify({"error": "reply_text required"}), 400

    # Load manifest + lead
    manifest_path = BATCHES_DIR / batch_id / "manifest.json"
    if not manifest_path.exists():
        return jsonify({"error": f"Batch {batch_id} not found"}), 404

    with open(manifest_path) as f:
        manifest = json.load(f)

    lead = None
    for l in manifest["leads"]:
        if l["index"] == lead_index:
            lead = l
            break
    if not lead:
        return jsonify({"error": f"Lead {lead_index} not found"}), 404

    # Run classification + draft generation
    loop = asyncio.new_event_loop()
    classification = loop.run_until_complete(classify_reply(reply_text, lead, manifest))
    draft = loop.run_until_complete(generate_draft(reply_text, classification, lead, manifest))
    loop.close()

    record = create_reply_record(reply_text, lead, classification, draft, manifest)
    return jsonify(record)


@app.route("/api/reply/<reply_id>/edit", methods=["POST"])
def api_edit_draft(reply_id):
    """Edit a draft reply with natural language instruction."""
    from reply_intel import get_reply_record, update_reply_record, edit_draft
    data = request.json or {}
    instruction = data.get("instruction", "")

    if not instruction:
        return jsonify({"error": "instruction required"}), 400

    record = get_reply_record(reply_id)
    if not record:
        return jsonify({"error": "Not found"}), 404

    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(edit_draft(
        instruction=instruction,
        current_draft=record["current_draft"],
        reply_text=record["inbound_text"],
        classification=record["classification"],
        lead={"business_name": record["business_name"], "industry": record["industry"]},
    ))
    loop.close()

    # Update record
    new_draft = result.get("draft", record["current_draft"])
    history = record.get("draft_history", [])
    history.append({"version": len(history) + 1, "draft": new_draft, "source": f"edit: {instruction}"})

    update_reply_record(reply_id, {
        "current_draft": new_draft,
        "draft_history": history,
    })

    return jsonify({"draft": new_draft, "changes_made": result.get("changes_made", ""), "version": len(history)})


@app.route("/api/reply/<reply_id>/approve", methods=["POST"])
def api_approve_reply(reply_id):
    """Approve a reply for sending."""
    from reply_intel import get_reply_record, update_reply_record
    record = get_reply_record(reply_id)
    if not record:
        return jsonify({"error": "Not found"}), 404

    update_reply_record(reply_id, {
        "status": "approved",
        "sent_draft": record["current_draft"],
    })
    return jsonify({"status": "approved", "reply_id": reply_id})


@app.route("/api/reply/<reply_id>/manual", methods=["POST"])
def api_manual_reply(reply_id):
    """Mark a reply for manual handling."""
    from reply_intel import update_reply_record
    data = request.json or {}
    update_reply_record(reply_id, {
        "status": "manual",
        "operator_notes": data.get("notes", "Handling manually"),
    })
    return jsonify({"status": "manual", "reply_id": reply_id})


# ─── API: Website Review ────────────────────────────────────────────────────

@app.route("/api/reviews")
def api_reviews():
    """Get review queue."""
    from site_review import get_review_queue
    return jsonify(get_review_queue())


@app.route("/api/review/<review_id>")
def api_review(review_id):
    """Get single review record."""
    from site_review import get_review_record
    record = get_review_record(review_id)
    if not record:
        return jsonify({"error": "Not found"}), 404
    return jsonify(record)


@app.route("/api/review/<review_id>/approve", methods=["POST"])
def api_approve_review(review_id):
    """Approve a site for outreach."""
    from site_review import update_review_record
    update_review_record(review_id, {
        "review_status": "approved",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
    })
    return jsonify({"status": "approved"})


@app.route("/api/review/<review_id>/reject", methods=["POST"])
def api_reject_review(review_id):
    """Reject a site — needs fix."""
    from site_review import update_review_record
    data = request.json or {}
    update_review_record(review_id, {
        "review_status": data.get("status", "needs_fix"),
        "reviewer_notes": data.get("notes", ""),
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
    })
    return jsonify({"status": "rejected"})


@app.route("/api/review/batch", methods=["POST"])
def api_review_batch():
    """Run QA review on all sites in a batch."""
    from site_review import review_batch
    data = request.json or {}
    batch_id = data.get("batch_id", "")

    manifest_path = BATCHES_DIR / batch_id / "manifest.json"
    if not manifest_path.exists():
        return jsonify({"error": "Batch not found"}), 404

    with open(manifest_path) as f:
        manifest = json.load(f)

    def run_review():
        loop = asyncio.new_event_loop()
        result = loop.run_until_complete(review_batch(manifest, manifest_path))
        loop.close()
        print(f"Review complete: {result}")

    t = threading.Thread(target=run_review, daemon=True)
    t.start()

    return jsonify({"status": "started", "batch_id": batch_id})


# ─── Run ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    ensure_dirs()
    print("\n=== Mission Control — Jchrono Inc. ===")
    print(f"  Open http://localhost:{PORT}\n")
    app.run(host=HOST, port=PORT, debug=False)
