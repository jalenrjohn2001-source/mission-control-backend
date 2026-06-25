#!/usr/bin/env python3
"""
Website Review Control — QA checklist, confidence scoring, auto-approve logic.
Runs before outbound emails are sent. Every generated site enters a review queue.

Used by server.py API endpoints. Not run standalone.
"""

import asyncio
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pipeline_config import PROSPECTS_DIR, REVIEW_QUEUE_DIR

# ─── QA Checklist Items ──────────────────────────────────────────────────────

QA_CHECKS = [
    {"id": "has_logo", "label": "Logo present", "weight": 10, "critical": False},
    {"id": "has_hero", "label": "Hero section with CTA", "weight": 15, "critical": True},
    {"id": "has_contact", "label": "Contact info visible", "weight": 15, "critical": True},
    {"id": "has_services", "label": "Services/menu page", "weight": 10, "critical": False},
    {"id": "has_reviews", "label": "Reviews/testimonials shown", "weight": 10, "critical": False},
    {"id": "no_placeholder", "label": "No placeholder images", "weight": 15, "critical": True},
    {"id": "no_generic_copy", "label": "No generic/lorem copy", "weight": 15, "critical": True},
    {"id": "mobile_ready", "label": "Mobile responsive", "weight": 5, "critical": False},
    {"id": "has_about", "label": "About section exists", "weight": 5, "critical": False},
]

# ─── QA Prompt ───────────────────────────────────────────────────────────────

QA_PROMPT = """You are reviewing a generated website for quality before it gets sent to a prospect.

BUSINESS: {business_name}
INDUSTRY: {industry}
PREVIEW URL: {preview_url}
DESIGN TIER: {tier}
SCORE: {score}/100

SITE PAGES: {pages}

PROFILE DATA:
{profile_data}

Run this QA checklist and mark each item as pass or fail:

1. has_logo — Is there a real logo (not a placeholder)?
2. has_hero — Is there a hero section with a clear CTA button?
3. has_contact — Is contact info (phone, email, or address) visible?
4. has_services — Is there a services or menu page with real content?
5. has_reviews — Are reviews or testimonials displayed?
6. no_placeholder — Are all images real (not stock placeholders like unsplash generic)?
7. no_generic_copy — Is all text specific to this business (not lorem ipsum or generic filler)?
8. mobile_ready — Does the layout suggest mobile responsiveness?
9. has_about — Is there an about section with business-specific info?

ALSO ASSESS:
- Overall confidence that this site is safe to send to the prospect (0-100)
- Risk level of sending this site (low/medium/high)
- Top 3 things that are strong about this site
- Top 3 things that need fixing (if any)

RESPOND WITH STRICT JSON:
{{
  "checks": {{
    "has_logo": true|false,
    "has_hero": true|false,
    "has_contact": true|false,
    "has_services": true|false,
    "has_reviews": true|false,
    "no_placeholder": true|false,
    "no_generic_copy": true|false,
    "mobile_ready": true|false,
    "has_about": true|false
  }},
  "confidence_score": 0-100,
  "risk_level": "low|medium|high",
  "strengths": ["...", "...", "..."],
  "issues": ["...", "...", "..."],
  "safe_to_send": true|false,
  "summary": "(1-2 sentence overall assessment)"
}}
"""

# ─── Core Functions ──────────────────────────────────────────────────────────

async def review_site(lead: dict, manifest: dict) -> dict:
    """Run QA review on a generated prospect site."""
    slug = lead.get("slug", "")
    profile_path = PROSPECTS_DIR / slug / "profile.json"

    profile_data = "{}"
    tier = "Unknown"
    score = 0
    pages = []

    if profile_path.exists():
        with open(profile_path) as f:
            profile = json.load(f)
        tier = profile.get("designTier", "Unknown")
        score_data = profile.get("score", {})
        score = score_data.get("total", 0)
        pages = profile.get("generatedSite", {}).get("pages", [])
        profile_data = json.dumps(profile, indent=2, default=str)[:2000]

    prompt = QA_PROMPT.format(
        business_name=lead.get("business_name", ""),
        industry=manifest.get("industry", "general"),
        preview_url=lead.get("preview_url", lead.get("generated_url", "")),
        tier=tier,
        score=score,
        pages=", ".join(pages) if pages else "unknown",
        profile_data=profile_data,
    )

    result = await _call_claude(prompt)

    if not result:
        return {
            "checks": {c["id"]: None for c in QA_CHECKS},
            "confidence_score": 0,
            "risk_level": "high",
            "strengths": [],
            "issues": ["QA review failed — manual review required"],
            "safe_to_send": False,
            "summary": "Automated review failed. Manual review needed.",
        }

    return result


def compute_review_score(qa_result: dict) -> int:
    """Compute weighted confidence score from QA checks."""
    checks = qa_result.get("checks", {})
    total_weight = sum(c["weight"] for c in QA_CHECKS)
    earned = 0
    for check in QA_CHECKS:
        if checks.get(check["id"]) is True:
            earned += check["weight"]
    return round(earned / total_weight * 100) if total_weight > 0 else 0


def should_auto_approve(qa_result: dict) -> bool:
    """Determine if a site can be auto-approved for QA.

    NOTE: Auto-approve only skips QA review. Emails still require
    human approval before sending. No email is ever auto-sent.
    """
    confidence = qa_result.get("confidence_score", 0)
    risk = qa_result.get("risk_level", "high")
    checks = qa_result.get("checks", {})

    # Must pass ALL critical checks
    for check in QA_CHECKS:
        if check["critical"] and not checks.get(check["id"]):
            return False

    # Confidence must be >= 90 and risk must be low
    if confidence >= 90 and risk == "low":
        return True

    return False


# ─── Review Record Management ───────────────────────────────────────────────

def create_review_record(lead: dict, manifest: dict, qa_result: dict) -> dict:
    """Create a review record and save to disk."""
    REVIEW_QUEUE_DIR.mkdir(exist_ok=True)

    computed_score = compute_review_score(qa_result)
    auto = should_auto_approve(qa_result)

    record = {
        "id": f"review_{uuid.uuid4().hex[:8]}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_name": lead.get("business_name", ""),
        "slug": lead.get("slug", ""),
        "industry": manifest.get("industry", "general"),
        "batch_id": manifest.get("batch_id", ""),
        "lead_index": lead.get("index", 0),
        # Site info
        "preview_url": lead.get("preview_url", lead.get("generated_url", "")),
        "preview_domain": lead.get("preview_domain", ""),
        "current_website": lead.get("website", ""),
        "tier": lead.get("tier"),
        "score": lead.get("score"),
        # QA
        "qa_checks": qa_result.get("checks", {}),
        "confidence_score": qa_result.get("confidence_score", computed_score),
        "computed_score": computed_score,
        "risk_level": qa_result.get("risk_level", "high"),
        "strengths": qa_result.get("strengths", []),
        "issues": qa_result.get("issues", []),
        "safe_to_send": qa_result.get("safe_to_send", False),
        "summary": qa_result.get("summary", ""),
        # Status
        "review_status": "approved" if auto else "pending_review",
        "auto_approved": auto,
        "reviewer_notes": None,
        "reviewed_at": datetime.now(timezone.utc).isoformat() if auto else None,
    }

    path = REVIEW_QUEUE_DIR / f"{record['id']}.json"
    with open(path, "w") as f:
        json.dump(record, f, indent=2)

    return record


def get_review_queue() -> list[dict]:
    """Get all review records. Pending first, then by confidence (lowest first)."""
    REVIEW_QUEUE_DIR.mkdir(exist_ok=True)
    records = []
    for f in REVIEW_QUEUE_DIR.glob("review_*.json"):
        with open(f) as fh:
            records.append(json.load(fh))

    records.sort(key=lambda r: (
        0 if r["review_status"] == "pending_review" else 1,
        r.get("confidence_score", 100),  # lowest confidence first
    ))
    return records


def get_review_record(review_id: str) -> dict | None:
    """Get a single review record."""
    path = REVIEW_QUEUE_DIR / f"{review_id}.json"
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return None


def update_review_record(review_id: str, updates: dict):
    """Update a review record."""
    path = REVIEW_QUEUE_DIR / f"{review_id}.json"
    if not path.exists():
        return None
    with open(path) as f:
        record = json.load(f)
    record.update(updates)
    with open(path, "w") as f:
        json.dump(record, f, indent=2)
    return record


# ─── Batch Review ────────────────────────────────────────────────────────────

async def review_batch(manifest: dict, manifest_path: Path):
    """Run QA review on all succeeded sites in a batch."""
    reviewed = 0
    auto_approved = 0
    needs_review = 0

    for lead in manifest["leads"]:
        if lead["status"] != "succeeded":
            continue

        qa_result = await review_site(lead, manifest)
        record = create_review_record(lead, manifest, qa_result)

        # Update lead in manifest
        lead["review_id"] = record["id"]
        lead["review_status"] = record["review_status"]
        lead["confidence_score"] = record["confidence_score"]

        reviewed += 1
        if record["auto_approved"]:
            auto_approved += 1
        else:
            needs_review += 1

    # Save manifest
    from batch_sites import save_manifest
    save_manifest(manifest, manifest_path)

    return {"reviewed": reviewed, "auto_approved": auto_approved, "needs_review": needs_review}


# ─── Claude Helper ───────────────────────────────────────────────────────────

async def _call_claude(prompt: str) -> dict | None:
    """Call Claude CLI via shared utility with timeout."""
    from claude_utils import call_claude
    return await call_claude(prompt, max_turns=2, timeout=120)
