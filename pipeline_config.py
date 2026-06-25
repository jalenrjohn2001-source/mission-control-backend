"""
Pipeline Configuration — Jchrono Inc.
Single source of truth for all paths and settings.
Reads from environment variables with local defaults.

Jeremiah 29:11
"""

import os
from pathlib import Path

# Base directory — defaults to home, overridable for cloud deployment
BASE_DIR = Path(os.environ.get("PIPELINE_BASE_DIR", str(Path.home())))

# Data directories
BATCHES_DIR = Path(os.environ.get("BATCHES_DIR", str(BASE_DIR / "batches")))
PROSPECTS_DIR = Path(os.environ.get("PROSPECTS_DIR", str(BASE_DIR / "prospects")))
LEADS_DIR = Path(os.environ.get("LEADS_DIR", str(BASE_DIR / "leads")))
TEMPLATES_DIR = Path(os.environ.get("TEMPLATES_DIR", str(BASE_DIR / "email-templates")))
REPLY_QUEUE_DIR = Path(os.environ.get("REPLY_QUEUE_DIR", str(BASE_DIR / "replies")))
REVIEW_QUEUE_DIR = Path(os.environ.get("REVIEW_QUEUE_DIR", str(BASE_DIR / "reviews")))

# Config files
SEND_CONFIG_PATH = Path(os.environ.get("SEND_CONFIG_PATH", str(BASE_DIR / "send_config.json")))
BRANDING_PATH = Path(os.environ.get("BRANDING_PATH", str(BASE_DIR / "branding.json")))

# Gmail
GMAIL_TOKEN_PATH = Path(os.environ.get("GMAIL_TOKEN_PATH", str(BASE_DIR / ".gmail_token.pickle")))
GMAIL_CLIENT_SECRET = os.environ.get("GMAIL_CLIENT_SECRET_PATH", "")

# API Keys
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# Claude mode: "cli" for local (uses claude binary), "api" for hosted (uses Anthropic SDK)
CLAUDE_MODE = os.environ.get("CLAUDE_MODE", "cli")

# Preview domains
PREVIEW_DOMAINS = os.environ.get("PREVIEW_DOMAINS", "jchronostudio.com,jchronobuild.site,jchronostudio.space").split(",")

# Vercel
VERCEL_TOKEN = os.environ.get("VERCEL_TOKEN", "")
VERCEL_SCOPE = os.environ.get("VERCEL_SCOPE", "jalenrjohn2001-sources-projects")

# Server
PORT = int(os.environ.get("PORT", "8080"))
HOST = os.environ.get("HOST", "0.0.0.0")


def ensure_dirs():
    """Create all data directories if they don't exist."""
    for d in [BATCHES_DIR, PROSPECTS_DIR, LEADS_DIR, TEMPLATES_DIR, REPLY_QUEUE_DIR, REVIEW_QUEUE_DIR]:
        d.mkdir(parents=True, exist_ok=True)
