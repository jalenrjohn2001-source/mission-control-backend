#!/usr/bin/env python3
"""
Batch Outreach — Reads a batch manifest, writes personalized cold emails
via Claude, and sends them through the Gmail API.

Usage:
    python3 batch_outreach.py ~/batches/batch_xxx/manifest.json [options]
"""

import argparse
import asyncio
import base64
import json
import os
import pickle
import random
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from email.mime.text import MIMEText
from pathlib import Path

from pipeline_config import TEMPLATES_DIR, SEND_CONFIG_PATH, PROSPECTS_DIR, GMAIL_TOKEN_PATH, GMAIL_CLIENT_SECRET

HOME = Path.home()  # Kept for Gmail client secret auto-detection fallback
TOKEN_PATH = GMAIL_TOKEN_PATH

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]

AVG_JOB_VALUES = {
    "plumbing": {"USD": [200, 600], "JPY": [30000, 90000], "EUR": [180, 550], "BRL": [400, 1200]},
    "salon": {"USD": [40, 120], "JPY": [5000, 15000], "EUR": [35, 110], "BRL": [80, 250]},
    "restaurant": {"USD": [25, 75], "JPY": [3000, 10000], "EUR": [20, 65], "BRL": [50, 150]},
    "auto-shop": {"USD": [150, 500], "JPY": [20000, 70000], "EUR": [130, 450], "BRL": [300, 1000]},
    "hvac": {"USD": [300, 2000], "JPY": [40000, 250000], "EUR": [270, 1800], "BRL": [600, 4000]},
    "dentist": {"USD": [150, 500], "JPY": [15000, 60000], "EUR": [100, 400], "BRL": [250, 800]},
    "landscaper": {"USD": [200, 800], "JPY": [25000, 100000], "EUR": [180, 720], "BRL": [400, 1600]},
    "general": {"USD": [100, 400], "JPY": [15000, 60000], "EUR": [90, 360], "BRL": [200, 800]},
}

# ─── Send Config ─────────────────────────────────────────────────────────────

def load_send_config() -> dict:
    """Load send_config.json or create default."""
    if SEND_CONFIG_PATH.exists():
        with open(SEND_CONFIG_PATH) as f:
            return json.load(f)
    return {"domains": {}, "warm_up_schedule": {"1": 10, "2": 20, "3": 40, "4": 75},
            "send_windows": {"primary": {"start": "07:30", "end": "09:30", "label": "morning"},
                             "secondary": {"start": "12:00", "end": "13:30", "label": "lunch"},
                             "tertiary": {"start": "18:30", "end": "20:30", "label": "evening"}},
            "operator": {"max_reply_queue": 15, "pause_builds_at_reply_count": 10}}


def save_send_config(config: dict):
    """Atomic save of send config."""
    tmp = SEND_CONFIG_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(config, f, indent=2)
    os.replace(tmp, SEND_CONFIG_PATH)


# ─── Send Timing ─────────────────────────────────────────────────────────────

def is_in_send_window(config: dict) -> tuple[bool, str, str | None]:
    """Check if current time is in a send window.
    Returns (in_window, current_window_label|'closed', next_window_opens_in)."""
    now = datetime.now()
    current_time = now.strftime("%H:%M")

    windows = config.get("send_windows", {})
    for key in ["primary", "secondary", "tertiary"]:
        w = windows.get(key, {})
        if w.get("start", "") <= current_time <= w.get("end", ""):
            return True, w.get("label", key), None

    # Not in any window — find next one
    blocked = config.get("blocked_periods", {})
    for bp in blocked.values():
        if bp.get("start", "") <= current_time <= bp.get("end", ""):
            pass  # In blocked period

    # Weekend check (0=Monday, 6=Sunday)
    if now.weekday() >= 5:
        monday = now + timedelta(days=(7 - now.weekday()))
        next_open = monday.replace(hour=7, minute=30, second=0)
        delta = next_open - now
        hours = int(delta.total_seconds() // 3600)
        return False, "weekend", f"{hours}h until Monday morning"

    # Find next window today or tomorrow
    for key in ["primary", "secondary", "tertiary"]:
        w = windows.get(key, {})
        if current_time < w.get("start", ""):
            start = datetime.strptime(w["start"], "%H:%M").replace(
                year=now.year, month=now.month, day=now.day)
            delta = start - now
            mins = int(delta.total_seconds() // 60)
            return False, "closed", f"{mins}m until {w.get('label', key)} window"

    # All windows passed today — next is tomorrow morning
    tomorrow = now + timedelta(days=1)
    primary = windows.get("primary", {})
    start = datetime.strptime(primary.get("start", "07:30"), "%H:%M").replace(
        year=tomorrow.year, month=tomorrow.month, day=tomorrow.day)
    delta = start - now
    hours = int(delta.total_seconds() // 3600)
    return False, "closed", f"{hours}h until tomorrow morning"


async def wait_for_send_window(config: dict):
    """Sleep until next send window opens. Returns window label."""
    in_window, label, wait_msg = is_in_send_window(config)
    if in_window:
        return label

    print(f"  Window closed ({label}). {wait_msg}")
    # Poll every 60 seconds until a window opens
    while True:
        await asyncio.sleep(60)
        in_window, label, _ = is_in_send_window(config)
        if in_window:
            print(f"  Send window open: {label}")
            return label


def stagger_delay(index: int) -> float:
    """Add natural randomness to send timing. Returns seconds to wait."""
    base = 15 + random.randint(0, 30)  # 15-45 seconds
    return float(base)


# ─── Domain Rotation & Warm-up ──────────────────────────────────────────────

def advance_warm_up(config: dict):
    """Advance warm-up schedule. Called once per day."""
    today = datetime.now().strftime("%Y-%m-%d")
    schedule = config.get("warm_up_schedule", {})

    for domain, state in config.get("domains", {}).items():
        # Reset daily counter if new day
        if state.get("last_sent_date") != today:
            state["sent_today"] = 0
            state["last_sent_date"] = today

        # Calculate current week
        start = state.get("warm_up_start")
        if start:
            start_date = datetime.strptime(start, "%Y-%m-%d")
            days_elapsed = (datetime.now() - start_date).days
            week = min(4, max(1, (days_elapsed // 7) + 1))
            state["week"] = week
            state["daily_limit"] = schedule.get(str(week), 10)

            # Update status
            if week >= 4:
                state["status"] = "warmed"
            else:
                state["status"] = "warming"

    save_send_config(config)


def select_send_domain(config: dict) -> tuple[str, str] | None:
    """Pick best domain to send from. Returns (domain, sender_email) or None if all maxed."""
    domains = config.get("domains", {})

    # Priority order: primary → overflow → testing
    role_order = ["primary", "overflow", "testing"]
    for role in role_order:
        for domain, state in domains.items():
            if state.get("role") == role and state["sent_today"] < state["daily_limit"]:
                return domain, f"jalen@{domain}"

    return None  # All domains maxed


def record_send(config: dict, domain: str):
    """Record a send against a domain."""
    state = config["domains"].get(domain, {})
    state["sent_today"] = state.get("sent_today", 0) + 1
    state["sent_total"] = state.get("sent_total", 0) + 1
    state["last_sent_date"] = datetime.now().strftime("%Y-%m-%d")
    save_send_config(config)


def check_domain_safety(config: dict):
    """Update risk levels for all domains."""
    for domain, state in config.get("domains", {}).items():
        limit = state.get("daily_limit", 10)
        sent = state.get("sent_today", 0)
        if limit == 0:
            state["risk_level"] = "high"
        elif sent / limit > 0.9:
            state["risk_level"] = "high"
        elif sent / limit > 0.7:
            state["risk_level"] = "medium"
        else:
            state["risk_level"] = "low"
    save_send_config(config)


def get_total_send_capacity(config: dict) -> dict:
    """Get combined send capacity across all domains."""
    total_limit = 0
    total_sent = 0
    for state in config.get("domains", {}).values():
        total_limit += state.get("daily_limit", 0)
        total_sent += state.get("sent_today", 0)
    return {"limit": total_limit, "sent": total_sent, "remaining": total_limit - total_sent}


# ─── Gmail Auth ──────────────────────────────────────────────────────────────

def find_client_secret() -> str:
    """Find the Google OAuth client secret file."""
    # Check common locations
    for pattern_dir in [HOME / "Downloads", HOME, HOME / "Documents"]:
        if pattern_dir.exists():
            for f in pattern_dir.iterdir():
                if f.name.startswith("client_secret") and f.suffix == ".json":
                    return str(f)
    print("ERROR: No client_secret*.json file found.")
    print("Download it from console.cloud.google.com -> Credentials -> OAuth 2.0 Client IDs")
    sys.exit(1)


def get_gmail_service():
    """Authenticate and return Gmail API service."""
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from google.auth.transport.requests import Request as GRequest
    except ImportError:
        print("ERROR: Missing Google API packages. Run:")
        print("  pip install google-auth-oauthlib google-api-python-client")
        sys.exit(1)

    creds = None
    if TOKEN_PATH.exists():
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(GRequest())
        else:
            client_secret = find_client_secret()
            flow = InstalledAppFlow.from_client_secrets_file(client_secret, GMAIL_SCOPES)
            creds = flow.run_local_server(port=8095, open_browser=True)
        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    return build("gmail", "v1", credentials=creds)

# ─── Template Loading ────────────────────────────────────────────────────────

def load_master_prompt() -> str:
    """Load the master email prompt."""
    path = TEMPLATES_DIR / "master-prompt.md"
    if not path.exists():
        print(f"ERROR: Master prompt not found at {path}")
        sys.exit(1)
    with open(path) as f:
        content = f.read()
    # Strip frontmatter
    if content.startswith("---"):
        _, _, content = content.split("---", 2)
    return content.strip()


def load_industry_flavor(industry: str) -> str:
    """Load industry-specific hooks."""
    path = TEMPLATES_DIR / f"{industry}.md"
    if not path.exists():
        path = TEMPLATES_DIR / "general.md"
    with open(path) as f:
        content = f.read()
    if content.startswith("---"):
        _, _, content = content.split("---", 2)
    return content.strip()

# ─── Email Personalization ───────────────────────────────────────────────────

def build_email_prompt(lead: dict, manifest: dict, variant: str, master: str, flavor: str) -> str:
    """Build the full prompt for Claude to write one email."""
    industry = manifest.get("industry", "general")
    location = manifest.get("location", "Unknown")
    language = manifest.get("language", "English")
    currency = manifest.get("currency", "USD")
    currency_sym = manifest.get("currency_symbol", "$")

    # Get job value range
    job_values = AVG_JOB_VALUES.get(industry, AVG_JOB_VALUES["general"])
    job_range = job_values.get(currency, job_values.get("USD", [100, 400]))

    # Screenshot URLs
    slug = lead.get("slug", "")
    generated_url = lead.get("generated_url", "")
    current_screenshot = f"{generated_url}/screenshots/current.png" if generated_url else ""
    new_screenshot = f"{generated_url}/screenshots/generated.png" if generated_url else ""

    # Profile data for personalization
    profile_path = HOME / "prospects" / slug / "profile.json"
    profile_context = ""
    if profile_path.exists():
        with open(profile_path) as f:
            profile = json.load(f)
        score = profile.get("score", {})
        profile_context = f"""
Website Quality Signals (from design engine scoring):
- Design Tier: {profile.get('designTier', 'Unknown')}
- Copy Language Score: {score.get('copyLanguage', 'N/A')}/20
- Visual Quality Score: {score.get('visualQuality', 'N/A')}/20
- Business Maturity Score: {score.get('businessMaturity', 'N/A')}/20
- Site Sophistication Score: {score.get('siteSophistication', 'N/A')}/20
- Brand Intentionality Score: {score.get('brandIntentionality', 'N/A')}/20
- Total Score: {score.get('total', 'N/A')}/100
"""

    lang_note = ""
    if language != "English":
        lang_note = f"\nIMPORTANT: Write the entire email in {language}. Use {currency_sym} ({currency}) for any monetary references.\n"

    prompt = f"""{master}

{lang_note}

--- INDUSTRY CONTEXT ---
{flavor}

--- THIS LEAD ---
Business Name: {lead.get('business_name', '')}
Industry: {industry}
Location: {location}
Current Website URL: {lead.get('website', '')}
New Website URL: {generated_url}
Current Screenshot: {current_screenshot}
New Screenshot: {new_screenshot}
Rating: {lead.get('rating', 'N/A')}
Reviews: {lead.get('reviews', 'N/A')}
Email: {lead.get('email', '')}
Phone: {lead.get('phone', '')}
Address: {lead.get('address', '')}
Variant: {variant}
Average Job Value Range: {currency_sym}{job_range[0]}-{currency_sym}{job_range[1]}

{profile_context}

Now write the email and return ONLY valid JSON."""

    return prompt


async def personalize_email(lead: dict, manifest: dict, variant: str, master: str, flavor: str) -> dict | None:
    """Use Claude to write a personalized email. Returns parsed JSON or None."""
    from claude_utils import call_claude
    prompt = build_email_prompt(lead, manifest, variant, master, flavor)
    try:
        return await call_claude(prompt, max_turns=3, timeout=180)
    except Exception as e:
        print(f"  ERROR personalizing for {lead['business_name']}: {e}")
        return None

# ─── Gmail Sending ───────────────────────────────────────────────────────────

def send_email(service, to_email: str, subject: str, body: str) -> str | None:
    """Send an email via Gmail API. Returns message ID or None."""
    message = MIMEText(body)
    message["to"] = to_email
    message["subject"] = subject

    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()

    try:
        sent = service.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
        return sent.get("id")
    except Exception as e:
        print(f"  SEND ERROR to {to_email}: {e}")
        return None

# ─── Manifest I/O ────────────────────────────────────────────────────────────

def save_manifest(manifest: dict, path: Path):
    """Atomic save of manifest."""
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    stats = {"total": 0, "filtered_out": 0, "pending": 0, "in_progress": 0, "succeeded": 0, "failed": 0}
    for lead in manifest["leads"]:
        stats["total"] += 1
        s = lead.get("status", "pending")
        if s in stats:
            stats[s] += 1
    manifest["stats"] = stats

    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    os.replace(tmp, path)

# ─── Main Outreach Loop ─────────────────────────────────────────────────────

async def run_outreach(manifest: dict, manifest_path: Path, config: dict, gmail_service):
    """Run email outreach with send timing, domain rotation, and warm-up enforcement."""
    master = load_master_prompt()
    industry = manifest.get("industry", "general")
    flavor = load_industry_flavor(industry)

    dry_run = config.get("dry_run", False)
    test_email = config.get("test_email")
    sender_name = config.get("sender_name", "")
    sender_phone = config.get("sender_phone", "")

    # Load send config (domain state, timing, warm-up)
    send_cfg = load_send_config()
    advance_warm_up(send_cfg)
    capacity = get_total_send_capacity(send_cfg)

    print(f"  Domain capacity: {capacity['remaining']}/{capacity['limit']} sends remaining today")
    for domain, state in send_cfg.get("domains", {}).items():
        print(f"    {domain} [{state['role']}]: {state['sent_today']}/{state['daily_limit']} (week {state['week']}, {state['risk_level']})")

    # Collect eligible leads
    eligible = []
    for lead in manifest["leads"]:
        if lead["status"] != "succeeded":
            continue
        if not lead.get("email"):
            if lead.get("email_status") != "no_email":
                lead["email_status"] = "no_email"
            continue
        if lead.get("email_status") == "sent":
            continue
        eligible.append(lead)

    no_email = sum(1 for l in manifest["leads"] if l.get("email_status") == "no_email")
    already_sent = sum(1 for l in manifest["leads"] if l.get("email_status") == "sent")

    print(f"  Eligible: {len(eligible)} leads with email + built site")
    print(f"  No email: {no_email} | Already sent: {already_sent}")

    if not eligible:
        print("  No leads to email.")
        return

    drafts_dir = manifest_path.parent / "drafts"
    if dry_run:
        drafts_dir.mkdir(exist_ok=True)

    sends_this_session = 0

    for i, lead in enumerate(eligible):
        name = lead["business_name"]

        # ── Send window check ──
        if not dry_run:
            window_label = await wait_for_send_window(send_cfg)
            lead["email_window"] = window_label

        # ── Domain capacity check ──
        if not dry_run:
            send_cfg = load_send_config()  # Reload in case another process updated
            domain_info = select_send_domain(send_cfg)
            if not domain_info:
                print(f"  All domains maxed for today. Stopping outreach.")
                print(f"  Sent {sends_this_session} emails this session.")
                break
            send_domain, sender_email = domain_info
            lead["send_domain"] = send_domain
        else:
            send_domain = "dry-run"
            sender_email = "dry-run@example.com"

        # A/B variant: odd=stealth, even=direct
        variant = "stealth" if lead["index"] % 2 == 1 else "direct"

        print(f"  [{i+1}/{len(eligible)}] Writing email for: {name} ({variant}) via {send_domain}")

        # Personalize with Claude
        email_data = await personalize_email(lead, manifest, variant, master, flavor)

        if not email_data:
            lead["email_status"] = "failed"
            lead["email_error"] = "Claude failed to generate email"
            save_manifest(manifest, manifest_path)
            continue

        subject = email_data.get("subject", f"quick question about {name}")
        body = email_data.get("email_body", "")
        tracking = email_data.get("tracking", {})
        revenue = email_data.get("revenue_estimate", {})

        # Add sender info
        if sender_name or sender_phone:
            sig_parts = []
            if sender_name:
                sig_parts.append(sender_name)
            if sender_phone:
                sig_parts.append(sender_phone)
            body += "\n\n" + "\n".join(sig_parts)

        if dry_run:
            draft = {
                "to": test_email or lead["email"],
                "subject": subject,
                "body": body,
                "variant": variant,
                "send_domain": send_domain,
                "tracking": tracking,
                "revenue_estimate": revenue,
            }
            draft_path = drafts_dir / f"{lead['slug']}.json"
            with open(draft_path, "w") as f:
                json.dump(draft, f, indent=2)
            print(f"    Draft saved: {draft_path}")
            lead["email_status"] = "drafted"
            lead["email_queued_at"] = datetime.now(timezone.utc).isoformat()
        else:
            to_addr = test_email or lead["email"]
            msg_id = send_email(gmail_service, to_addr, subject, body)

            if msg_id:
                lead["email_status"] = "sent"
                lead["email_message_id"] = msg_id
                lead["email_sent_at"] = datetime.now(timezone.utc).isoformat()
                sends_this_session += 1

                # Record against domain
                record_send(send_cfg, send_domain)

                # Check domain safety every 10 sends
                if sends_this_session % 10 == 0:
                    check_domain_safety(send_cfg)
                    for d, s in send_cfg.get("domains", {}).items():
                        if s["risk_level"] == "high":
                            print(f"    WARNING: {d} risk level HIGH ({s['sent_today']}/{s['daily_limit']})")

                print(f"    Sent to: {to_addr} via {send_domain}")
            else:
                lead["email_status"] = "failed"
                lead["email_error"] = "Gmail send failed"

        lead["email_variant"] = variant
        lead["email_subject"] = subject
        lead["email_tracking"] = tracking
        lead["revenue_estimate"] = revenue
        save_manifest(manifest, manifest_path)

        # Staggered delay between sends
        if not dry_run and i < len(eligible) - 1:
            wait = stagger_delay(i)
            await asyncio.sleep(wait)

    # Final domain safety check
    check_domain_safety(send_cfg)

    sent = sum(1 for l in manifest["leads"] if l.get("email_status") == "sent")
    drafted = sum(1 for l in manifest["leads"] if l.get("email_status") == "drafted")
    failed = sum(1 for l in manifest["leads"] if l.get("email_status") == "failed")
    capacity = get_total_send_capacity(send_cfg)

    print(f"\n  Session: {sends_this_session} sent")
    print(f"  Totals: {sent} sent, {drafted} drafted, {failed} failed")
    print(f"  Domain capacity remaining: {capacity['remaining']}/{capacity['limit']}")

# ─── Results Export ──────────────────────────────────────────────────────────

def export_outreach_report(manifest: dict, output_path: Path):
    """Export outreach results to CSV."""
    import csv
    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "business_name", "email", "subject", "variant",
            "email_status", "sent_at", "predicted_open", "predicted_reply",
            "est_missed_revenue", "confidence"
        ])
        for lead in manifest["leads"]:
            if lead.get("email_status") in (None, "no_email"):
                continue
            tracking = lead.get("email_tracking", {}) or {}
            revenue = lead.get("revenue_estimate", {}) or {}
            writer.writerow([
                lead["business_name"],
                lead.get("email", ""),
                lead.get("email_subject", ""),
                lead.get("email_variant", ""),
                lead.get("email_status", ""),
                lead.get("email_sent_at", ""),
                tracking.get("predicted_open_rate", ""),
                tracking.get("predicted_reply_rate", ""),
                revenue.get("estimated_missed_revenue_per_month", ""),
                tracking.get("confidence", ""),
            ])
    print(f"  Outreach report: {output_path}")

# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Batch Email Outreach — Jchrono Inc.")
    parser.add_argument("manifest", help="Path to batch manifest JSON")
    parser.add_argument("--dry-run", action="store_true", help="Generate emails but don't send")
    parser.add_argument("--sender-name", type=str, default="", help="Your name for signature")
    parser.add_argument("--sender-phone", type=str, default="", help="Your phone for signature")
    parser.add_argument("--test-email", type=str, help="Send all emails to this address instead")
    # Send timing and rate limiting are controlled by send_config.json
    # Domain rotation and warm-up are automatic
    args = parser.parse_args()

    print("\n=== Batch Email Outreach ===\n")

    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        print(f"  ERROR: Manifest not found: {manifest_path}")
        sys.exit(1)

    with open(manifest_path) as f:
        manifest = json.load(f)

    print(f"  Batch: {manifest['batch_id']}")
    print(f"  Industry: {manifest.get('industry', 'unknown')} | Location: {manifest.get('location', 'unknown')}")
    print(f"  Language: {manifest.get('language', 'English')}")

    # Send window check
    send_cfg = load_send_config()
    in_window, window_label, wait_msg = is_in_send_window(send_cfg)
    print(f"\n  Send window: {'OPEN (' + window_label + ')' if in_window else 'CLOSED — ' + (wait_msg or '')}")

    # Domain status
    advance_warm_up(send_cfg)
    capacity = get_total_send_capacity(send_cfg)
    print(f"  Domain capacity: {capacity['remaining']} sends remaining today")

    # Gmail auth (skip for dry-run)
    gmail_service = None
    if not args.dry_run:
        print("\n  Authenticating with Gmail...")
        gmail_service = get_gmail_service()
        print("  Gmail authenticated.")

    config = {
        "dry_run": args.dry_run,
        "test_email": args.test_email,
        "sender_name": args.sender_name,
        "sender_phone": args.sender_phone,
    }

    if args.dry_run:
        print("  MODE: DRY RUN (emails will be saved as drafts, not sent)")
    if args.test_email:
        print(f"  TEST MODE: All emails go to {args.test_email}")
    print()

    asyncio.run(run_outreach(manifest, manifest_path, config, gmail_service))

    # Export report
    report_path = manifest_path.parent / "outreach_report.csv"
    export_outreach_report(manifest, report_path)

    print(f"\n  Manifest: {manifest_path}")
    print(f"\n=== Done ===\n")


if __name__ == "__main__":
    main()
