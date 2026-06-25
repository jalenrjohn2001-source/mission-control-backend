#!/usr/bin/env python3
"""
Lead Scraper — Wraps the Apify Google Maps Scraper API to pull business leads.
Outputs a clearly-named CSV ready for batch_sites.py.

Usage:
    python3 scrape_leads.py --industry plumber --location "Houston, Texas" --count 500

Requires: APIFY_TOKEN environment variable or ~/.env file with APIFY_TOKEN=xxx
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

HOME = Path.home()
LEADS_DIR = HOME / "leads"

APIFY_ACTOR = "apify/google-maps-scraper"
APIFY_BASE = "https://api.apify.com/v2"


def get_apify_token() -> str:
    """Load Apify token from env or ~/.env file."""
    token = os.environ.get("APIFY_TOKEN")
    if token:
        return token

    env_file = HOME / ".env"
    if env_file.exists():
        with open(env_file) as f:
            for line in f:
                line = line.strip()
                if line.startswith("APIFY_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")

    print("ERROR: APIFY_TOKEN not found.")
    print("Set it via: export APIFY_TOKEN=your_token_here")
    print("Or add to ~/.env: APIFY_TOKEN=your_token_here")
    sys.exit(1)


def api_request(url: str, token: str, method: str = "GET", data: dict | None = None) -> dict:
    """Make an API request to Apify."""
    headers = {"Content-Type": "application/json"}
    url_with_token = f"{url}?token={token}"

    body = json.dumps(data).encode() if data else None
    req = Request(url_with_token, data=body, headers=headers, method=method)

    try:
        with urlopen(req) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as e:
        error_body = e.read().decode() if e.fp else ""
        print(f"  API Error {e.code}: {error_body[:500]}")
        sys.exit(1)


def scrape_google_maps(industry: str, location: str, count: int, token: str) -> list[dict]:
    """Run the Apify Google Maps scraper and return results."""
    search_query = f"{industry} in {location}"
    print(f"  Search: \"{search_query}\"")
    print(f"  Target: {count} leads")

    # Start the actor run
    input_data = {
        "searchStringsArray": [search_query],
        "maxCrawledPlacesPerSearch": count,
        "language": "en",
        "includeWebResults": False,
    }

    print("  Starting Apify scraper...")
    run_url = f"{APIFY_BASE}/acts/{APIFY_ACTOR}/runs"
    result = api_request(run_url, token, method="POST", data=input_data)
    run_id = result["data"]["id"]
    print(f"  Run ID: {run_id}")

    # Poll for completion
    status_url = f"{APIFY_BASE}/actor-runs/{run_id}"
    while True:
        status = api_request(status_url, token)
        run_status = status["data"]["status"]
        print(f"  Status: {run_status}", end="\r")

        if run_status in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            print(f"  Status: {run_status}        ")
            break
        time.sleep(5)

    if run_status != "SUCCEEDED":
        print(f"  ERROR: Scraper {run_status}")
        sys.exit(1)

    # Fetch results
    dataset_id = status["data"]["defaultDatasetId"]
    items_url = f"{APIFY_BASE}/datasets/{dataset_id}/items"
    items = api_request(items_url, token)

    # Normalize Apify output to our CSV format
    leads = []
    for item in items if isinstance(items, list) else items.get("items", items):
        if isinstance(item, dict):
            leads.append({
                "business_name": item.get("title", ""),
                "email": item.get("email", "") or "",
                "phone": item.get("phone", "") or "",
                "website": item.get("website", "") or item.get("url", "") or "",
                "address": item.get("address", "") or "",
                "rating": item.get("totalScore", "") or item.get("rating", "") or "",
                "reviews": item.get("reviewsCount", "") or item.get("reviews", "") or "",
            })

    print(f"  Retrieved {len(leads)} leads")
    return leads


def save_csv(leads: list[dict], industry: str, location: str) -> Path:
    """Save leads to a clearly-named CSV file."""
    LEADS_DIR.mkdir(exist_ok=True)

    # Build filename: Plumber-leads-Houston-Texas.csv
    loc_clean = re.sub(r"[^a-zA-Z0-9\s]", "", location)
    loc_parts = loc_clean.strip().split()
    loc_slug = "-".join(p.capitalize() for p in loc_parts)
    ind_slug = industry.capitalize()

    filename = f"{ind_slug}-leads-{loc_slug}.csv"
    filepath = LEADS_DIR / filename

    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "business_name", "email", "phone", "website", "address", "rating", "reviews"
        ])
        writer.writeheader()
        writer.writerows(leads)

    print(f"  Saved to: {filepath}")
    return filepath


def main():
    parser = argparse.ArgumentParser(description="Lead Scraper (Apify Google Maps)")
    parser.add_argument("--industry", required=True, help="Business type (plumber, salon, restaurant, etc.)")
    parser.add_argument("--location", required=True, help="City and state/country (e.g., 'Houston, Texas')")
    parser.add_argument("--count", type=int, default=100, help="Number of leads to scrape (default: 100)")
    args = parser.parse_args()

    print("\n=== Lead Scraper ===\n")

    token = get_apify_token()
    leads = scrape_google_maps(args.industry, args.location, args.count, token)

    if not leads:
        print("  No leads found. Try a different search.")
        sys.exit(1)

    filepath = save_csv(leads, args.industry, args.location)

    print(f"\n  Ready for batch building:")
    print(f"  python3 batch_sites.py {filepath} --concurrency 5")
    print(f"\n=== Done ===\n")


if __name__ == "__main__":
    main()
