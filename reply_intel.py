#!/usr/bin/env python3
"""
Reply Intelligence — Classifies inbound email replies, generates draft responses,
and supports conversational editing before approval.

Used by server.py API endpoints. Not run standalone.
"""

import asyncio
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pipeline_config import REPLY_QUEUE_DIR

# ─── Reply Categories ────────────────────────────────────────────────────────

CATEGORIES = {
    "interested": {"urgency": "high", "stage": "qualified", "action": "Send pricing + next steps"},
    "price_inquiry": {"urgency": "high", "stage": "qualified", "action": "Share pricing, highlight value"},
    "wants_call": {"urgency": "high", "stage": "qualified", "action": "Propose call time"},
    "wants_edits": {"urgency": "medium", "stage": "engaged", "action": "Confirm edits, show flexibility"},
    "skeptical": {"urgency": "medium", "stage": "nurture", "action": "Build trust, share proof"},
    "objection": {"urgency": "medium", "stage": "nurture", "action": "Address objection directly"},
    "not_now": {"urgency": "low", "stage": "nurture", "action": "Acknowledge, offer future follow-up"},
    "already_has_someone": {"urgency": "low", "stage": "nurture", "action": "Respect, plant seed for future"},
    "not_interested": {"urgency": "low", "stage": "closed_lost", "action": "Thank them, move on"},
    "unclear": {"urgency": "medium", "stage": "manual_review", "action": "Read carefully, classify manually"},
}

# ─── Classification Prompt ───────────────────────────────────────────────────

CLASSIFY_PROMPT = """You are classifying an inbound email reply from a local business owner.

CONTEXT:
We sent them a cold email with a rebuilt version of their website + before/after screenshots + a revenue loss estimate. They replied.

THEIR REPLY:
\"\"\"
{reply_text}
\"\"\"

ORIGINAL EMAIL WE SENT:
Subject: {original_subject}
Variant: {variant}
Business: {business_name}
Industry: {industry}

CLASSIFY into exactly one category:
- interested (wants the site, positive response)
- price_inquiry (asking how much, what's included)
- wants_call (wants to talk on phone)
- wants_edits (likes it but wants changes)
- skeptical (thinks it might be a scam or too good to be true)
- objection (has a specific reason not to buy)
- not_now (busy, maybe later)
- already_has_someone (has a web person/agency)
- not_interested (clear no)
- unclear (can't determine intent)

RESPOND WITH STRICT JSON ONLY:
{{
  "category": "",
  "confidence": "high|medium|low",
  "urgency": "high|medium|low",
  "reasoning": "(1 sentence explaining why this classification)",
  "key_signals": ["signal1", "signal2"],
  "deal_stage": "qualified|engaged|nurture|closed_lost|manual_review",
  "recommended_action": "(1 sentence - what to do next)"
}}
"""

# ─── Draft Reply Prompt ──────────────────────────────────────────────────────

DRAFT_PROMPT = """You are drafting a reply to a local business owner who responded to our cold email.

THEIR MESSAGE:
\"\"\"
{reply_text}
\"\"\"

CLASSIFICATION: {category}
BUSINESS: {business_name}
INDUSTRY: {industry}
THEIR PREVIEW SITE: {preview_url}
PRICE: {price}

RECOMMENDED ACTION: {recommended_action}

RULES:
- Keep it under 80 words
- Casual, human, confident tone
- No hype, no corporate language
- Match their energy (if they're short, be short)
- If they asked about price: give it naturally, don't dance around it
- If they're skeptical: be direct and honest
- If they want edits: confirm flexibility
- If they want a call: propose a specific time
- Always reinforce: the site is already built, ready to go

RESPOND WITH STRICT JSON:
{{
  "subject": "(reply subject line)",
  "draft": "(the email reply)",
  "tone": "(1 word: warm|direct|casual|professional)",
  "next_step": "(what happens after this reply)"
}}
"""

# ─── Edit Draft Prompt ───────────────────────────────────────────────────────

EDIT_PROMPT = """You are editing a draft email reply based on the operator's instruction.

CURRENT DRAFT:
\"\"\"
{current_draft}
\"\"\"

CONTEXT:
- Replying to: {business_name} ({industry})
- Their message: {reply_text}
- Classification: {category}

OPERATOR INSTRUCTION:
\"{instruction}\"

RULES:
- Apply the instruction exactly
- Keep the same general structure unless told otherwise
- Stay under 80 words unless told to expand
- Keep it human and natural
- If instruction is "I'll handle this one" → return the draft unchanged with a note

RESPOND WITH STRICT JSON:
{{
  "draft": "(the updated email)",
  "changes_made": "(1 sentence describing what changed)"
}}
"""

# ─── Core Functions ──────────────────────────────────────────────────────────

async def classify_reply(reply_text: str, lead: dict, manifest: dict) -> dict:
    """Classify an inbound reply using Claude."""
    prompt = CLASSIFY_PROMPT.format(
        reply_text=reply_text,
        original_subject=lead.get("email_subject", ""),
        variant=lead.get("email_variant", ""),
        business_name=lead.get("business_name", ""),
        industry=manifest.get("industry", "general"),
    )

    result = await _call_claude(prompt)
    if result:
        cat = result.get("category", "unclear")
        defaults = CATEGORIES.get(cat, CATEGORIES["unclear"])
        result["urgency"] = result.get("urgency", defaults["urgency"])
        result["deal_stage"] = result.get("deal_stage", defaults["stage"])
        result["recommended_action"] = result.get("recommended_action", defaults["action"])
    return result or {"category": "unclear", "confidence": "low", "urgency": "medium",
                      "reasoning": "Classification failed", "deal_stage": "manual_review",
                      "recommended_action": "Review manually"}


async def generate_draft(reply_text: str, classification: dict, lead: dict, manifest: dict) -> dict:
    """Generate a draft reply using Claude."""
    industry = manifest.get("industry", "general")
    price = "$750" if industry in ("hvac", "plumbing") else "$500"

    prompt = DRAFT_PROMPT.format(
        reply_text=reply_text,
        category=classification.get("category", "unclear"),
        business_name=lead.get("business_name", ""),
        industry=industry,
        preview_url=lead.get("preview_url", lead.get("generated_url", "")),
        price=price,
        recommended_action=classification.get("recommended_action", ""),
    )

    return await _call_claude(prompt) or {
        "subject": f"Re: {lead.get('email_subject', '')}",
        "draft": "Draft generation failed — write manually.",
        "tone": "direct",
        "next_step": "Manual reply needed"
    }


async def edit_draft(instruction: str, current_draft: str, reply_text: str,
                     classification: dict, lead: dict) -> dict:
    """Edit a draft based on operator's natural language instruction."""
    prompt = EDIT_PROMPT.format(
        current_draft=current_draft,
        business_name=lead.get("business_name", ""),
        industry=lead.get("industry", "general"),
        reply_text=reply_text,
        category=classification.get("category", "unclear"),
        instruction=instruction,
    )

    return await _call_claude(prompt) or {
        "draft": current_draft,
        "changes_made": "Edit failed — draft unchanged"
    }


# ─── Reply Record Management ────────────────────────────────────────────────

def create_reply_record(reply_text: str, lead: dict, classification: dict,
                        draft: dict, manifest: dict) -> dict:
    """Create a reply record and save to disk."""
    REPLY_QUEUE_DIR.mkdir(exist_ok=True)

    record = {
        "id": f"reply_{uuid.uuid4().hex[:8]}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_name": lead.get("business_name", ""),
        "slug": lead.get("slug", ""),
        "industry": manifest.get("industry", "general"),
        "lead_email": lead.get("email", ""),
        "lead_index": lead.get("index", 0),
        "batch_id": manifest.get("batch_id", ""),
        # Inbound
        "inbound_text": reply_text,
        "inbound_received_at": datetime.now(timezone.utc).isoformat(),
        # Classification
        "classification": classification,
        # Draft
        "current_draft": draft.get("draft", ""),
        "draft_subject": draft.get("subject", ""),
        "draft_tone": draft.get("tone", ""),
        "draft_next_step": draft.get("next_step", ""),
        "draft_history": [{"version": 1, "draft": draft.get("draft", ""), "source": "auto"}],
        # Status
        "status": "pending_review",  # pending_review | approved | sent | manual
        "operator_notes": None,
        "sent_at": None,
        "sent_draft": None,
    }

    path = REPLY_QUEUE_DIR / f"{record['id']}.json"
    with open(path, "w") as f:
        json.dump(record, f, indent=2)

    return record


def get_reply_queue() -> list[dict]:
    """Get all reply records sorted by urgency."""
    REPLY_QUEUE_DIR.mkdir(exist_ok=True)
    records = []
    for f in REPLY_QUEUE_DIR.glob("reply_*.json"):
        with open(f) as fh:
            records.append(json.load(fh))

    # Sort: pending first, then by urgency
    urgency_order = {"high": 0, "medium": 1, "low": 2}
    records.sort(key=lambda r: (
        0 if r["status"] == "pending_review" else 1,
        urgency_order.get(r.get("classification", {}).get("urgency", "low"), 2),
        r.get("created_at", ""),
    ))
    return records


def get_reply_record(reply_id: str) -> dict | None:
    """Get a single reply record."""
    path = REPLY_QUEUE_DIR / f"{reply_id}.json"
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return None


def update_reply_record(reply_id: str, updates: dict):
    """Update a reply record."""
    path = REPLY_QUEUE_DIR / f"{reply_id}.json"
    if not path.exists():
        return None
    with open(path) as f:
        record = json.load(f)
    record.update(updates)
    with open(path, "w") as f:
        json.dump(record, f, indent=2)
    return record


# ─── Claude Helper ───────────────────────────────────────────────────────────

async def _call_claude(prompt: str) -> dict | None:
    """Call Claude CLI via shared utility with timeout."""
    from claude_utils import call_claude
    return await call_claude(prompt, max_turns=2, timeout=120)
