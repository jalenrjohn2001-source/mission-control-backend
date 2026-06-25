#!/usr/bin/env python3
"""
Batch Site Builder — Reads a lead CSV, spawns Claude Code agents in parallel
to build and deploy prospect websites via the /prospect-site skill.

Usage:
    python3 batch_sites.py leads.csv [options]
    python3 batch_sites.py --resume ~/batches/batch_xxx/manifest.json
"""

import asyncio
import argparse
import csv
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlencode, parse_qs, urlunparse

# ─── Constants ───────────────────────────────────────────────────────────────

from pipeline_config import BATCHES_DIR, PROSPECTS_DIR, PREVIEW_DOMAINS as PREVIEW_DOMAINS_CFG

COLUMN_ALIASES = {
    "business_name": ["business_name", "name", "company", "business", "company_name"],
    "website": ["website", "url", "site", "web", "homepage", "website_url"],
    "email": ["email", "email_address", "mail", "contact_email"],
    "phone": ["phone", "phone_number", "tel", "telephone"],
    "address": ["address", "location", "street_address", "full_address"],
    "rating": ["rating", "stars", "avg_rating", "average_rating"],
    "reviews": ["reviews", "review_count", "num_reviews", "total_reviews"],
    "status": ["status"],
    "score": ["score"],
}

INDUSTRY_KEYWORDS = {
    "plumbing": ["plumber", "plumbing", "drain", "rooter", "pipe"],
    "salon": ["salon", "barber", "hair", "beauty", "spa", "nails"],
    "restaurant": ["restaurant", "cafe", "food", "dining", "bistro", "grill", "pizza", "sushi", "bakery"],
    "auto-shop": ["auto", "mechanic", "car", "repair", "tire", "brake"],
    "hvac": ["hvac", "heating", "cooling", "air conditioning", "ac", "furnace"],
    "dentist": ["dentist", "dental", "orthodont"],
    "landscaper": ["landscaper", "landscaping", "lawn", "garden", "tree"],
}

PREVIEW_DOMAINS = ["jchronostudio.com", "jchronobuild.site", "jchronostudio.space"]

COUNTRY_LANGUAGE = {
    "japan": ("Japanese", "JPY", "\u00a5"),
    "france": ("French", "EUR", "\u20ac"),
    "brazil": ("Portuguese", "BRL", "R$"),
    "germany": ("German", "EUR", "\u20ac"),
    "spain": ("Spanish", "EUR", "\u20ac"),
    "mexico": ("Spanish", "MXN", "$"),
    "italy": ("Italian", "EUR", "\u20ac"),
    "south korea": ("Korean", "KRW", "\u20a9"),
    "korea": ("Korean", "KRW", "\u20a9"),
    "china": ("Mandarin", "CNY", "\u00a5"),
    "portugal": ("Portuguese", "EUR", "\u20ac"),
    "netherlands": ("Dutch", "EUR", "\u20ac"),
    "argentina": ("Spanish", "ARS", "$"),
    "colombia": ("Spanish", "COP", "$"),
    "chile": ("Spanish", "CLP", "$"),
    "india": ("English", "INR", "\u20b9"),
    "australia": ("English", "AUD", "$"),
    "canada": ("English", "CAD", "$"),
    "uk": ("English", "GBP", "\u00a3"),
    "united kingdom": ("English", "GBP", "\u00a3"),
    "england": ("English", "GBP", "\u00a3"),
}

BLOCKED_DOMAINS = [
    "google.com", "facebook.com", "yelp.com", "yellowpages.com",
    "bbb.org", "angieslist.com", "homeadvisor.com", "nextdoor.com",
    "instagram.com", "twitter.com", "linkedin.com", "tiktok.com",
]

# ─── CSV Parsing ─────────────────────────────────────────────────────────────

def parse_filename(csv_path: str) -> dict:
    """Extract industry, location, language, currency from the CSV filename."""
    stem = Path(csv_path).stem  # e.g. "Plumber-leads-Houston-Texas"
    parts = re.split(r"[-_\s]+", stem.lower())

    # Remove filler words
    filler = {"leads", "lead", "data", "list", "scrape", "scraped"}
    meaningful = [p for p in parts if p not in filler]

    # Detect industry
    industry = "general"
    for ind, keywords in INDUSTRY_KEYWORDS.items():
        for kw in keywords:
            if any(kw in p for p in meaningful):
                industry = ind
                break
        if industry != "general":
            break

    # Remove industry keyword from parts to isolate location
    location_parts = []
    industry_found = False
    for p in meaningful:
        is_industry_word = False
        for keywords in INDUSTRY_KEYWORDS.values():
            if any(kw in p for kw in keywords):
                is_industry_word = True
                break
        if not is_industry_word:
            location_parts.append(p)

    location = " ".join(location_parts).title().strip()

    # Detect country/language from location
    language, currency, currency_symbol = "English", "USD", "$"
    location_lower = location.lower()
    for country, (lang, cur, sym) in COUNTRY_LANGUAGE.items():
        if country in location_lower:
            language, currency, currency_symbol = lang, cur, sym
            break

    return {
        "industry": industry,
        "location": location or "Unknown",
        "language": language,
        "currency": currency,
        "currency_symbol": currency_symbol,
    }


def normalize_csv(csv_path: str) -> list[dict]:
    """Read CSV and normalize column names to canonical fields."""
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        raw_headers = reader.fieldnames or []

        # Build column mapping
        col_map = {}
        for canonical, aliases in COLUMN_ALIASES.items():
            for header in raw_headers:
                if header.strip().lower().replace(" ", "_") in aliases:
                    col_map[header] = canonical
                    break

        # Check required fields
        mapped_fields = set(col_map.values())
        if "business_name" not in mapped_fields:
            print(f"ERROR: Could not find a 'business_name' column. Headers: {raw_headers}")
            sys.exit(1)
        if "website" not in mapped_fields:
            print(f"ERROR: Could not find a 'website' column. Headers: {raw_headers}")
            sys.exit(1)

        leads = []
        for row in reader:
            normalized = {}
            for raw_col, canonical in col_map.items():
                normalized[canonical] = row.get(raw_col, "").strip()
            # Parse numeric fields
            for field in ("rating", "reviews"):
                val = normalized.get(field, "")
                try:
                    normalized[field] = float(val) if val else None
                except ValueError:
                    normalized[field] = None
            leads.append(normalized)

    return leads


def clean_url(url: str) -> str | None:
    """Validate and clean a business website URL. Returns None if invalid."""
    if not url:
        return None

    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)
    domain = parsed.netloc.lower().replace("www.", "")

    # Block aggregator domains
    for blocked in BLOCKED_DOMAINS:
        if blocked in domain:
            return None

    # Block search/maps paths
    if any(p in parsed.path.lower() for p in ["/search", "/maps", "/listing"]):
        return None

    # Strip UTM parameters
    if parsed.query:
        params = parse_qs(parsed.query)
        clean_params = {k: v for k, v in params.items() if not k.startswith("utm_")}
        if clean_params:
            query = urlencode(clean_params, doseq=True)
        else:
            query = ""
        url = urlunparse(parsed._replace(query=query))

    return url


def filter_leads(leads: list[dict], min_rating: float | None, min_reviews: int | None) -> list[dict]:
    """Filter leads by URL validity and optional thresholds."""
    filtered = []
    skipped = 0
    for lead in leads:
        cleaned = clean_url(lead.get("website", ""))
        if not cleaned:
            lead["_status"] = "filtered_out"
            lead["_filter_reason"] = "invalid or blocked URL"
            skipped += 1
            filtered.append(lead)
            continue

        lead["website"] = cleaned

        if min_rating and lead.get("rating") is not None:
            if lead["rating"] < min_rating:
                lead["_status"] = "filtered_out"
                lead["_filter_reason"] = f"rating {lead['rating']} < {min_rating}"
                skipped += 1
                filtered.append(lead)
                continue

        if min_reviews and lead.get("reviews") is not None:
            if lead["reviews"] < min_reviews:
                lead["_status"] = "filtered_out"
                lead["_filter_reason"] = f"reviews {int(lead['reviews'])} < {min_reviews}"
                skipped += 1
                filtered.append(lead)
                continue

        lead["_status"] = "pending"
        filtered.append(lead)

    valid = sum(1 for l in filtered if l["_status"] == "pending")
    print(f"  Leads: {len(leads)} total, {valid} valid, {skipped} filtered out")
    return filtered


def slugify(name: str) -> str:
    """Convert business name to URL-safe slug."""
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"[\s]+", "-", slug)
    slug = re.sub(r"-+", "-", slug)
    slug = slug.strip("-")
    return slug[:50]


def assign_preview_domain(slug: str, index: int) -> tuple[str, str]:
    """Assign a preview domain via round-robin. Returns (preview_url, parent_domain)."""
    domain = PREVIEW_DOMAINS[index % len(PREVIEW_DOMAINS)]
    preview_url = f"https://{slug}.{domain}"
    return preview_url, domain

# ─── Manifest ────────────────────────────────────────────────────────────────

def create_manifest(csv_path: str, leads: list[dict], config: dict, file_meta: dict) -> dict:
    """Build initial batch manifest."""
    batch_id = f"batch_{datetime.now().strftime('%Y-%m-%d')}_{Path(csv_path).stem.lower()}"
    batch_id = re.sub(r"[^a-z0-9_-]", "-", batch_id)

    manifest_leads = []
    seen_slugs = set()
    for i, lead in enumerate(leads):
        slug = slugify(lead.get("business_name", f"lead-{i}"))
        # Handle duplicate slugs
        if slug in seen_slugs:
            slug = f"{slug}-{uuid.uuid4().hex[:4]}"
        seen_slugs.add(slug)

        # Assign preview domain
        preview_url, preview_domain = assign_preview_domain(slug, i)

        manifest_leads.append({
            "index": i,
            "business_name": lead.get("business_name", ""),
            "website": lead.get("website", ""),
            "email": lead.get("email", ""),
            "phone": lead.get("phone", ""),
            "address": lead.get("address", ""),
            "rating": lead.get("rating"),
            "reviews": lead.get("reviews"),
            "slug": slug,
            "status": lead.get("_status", "pending"),
            "filter_reason": lead.get("_filter_reason"),
            "generated_url": None,
            "tier": None,
            "score": None,
            "attempts": 0,
            "started_at": None,
            "completed_at": None,
            "error": None,
            # Preview domain routing
            "preview_url": preview_url,
            "preview_domain": preview_domain,
            "deployment_status": None,
            "migration_status": None,
            # Outreach fields (populated by batch_outreach.py)
            "email_status": None,
            "email_variant": None,
            "email_subject": None,
            "email_sent_at": None,
            "email_message_id": None,
            "email_tracking": None,
            "revenue_estimate": None,
        })

    total = len(manifest_leads)
    pending = sum(1 for l in manifest_leads if l["status"] == "pending")
    filtered = sum(1 for l in manifest_leads if l["status"] == "filtered_out")

    return {
        "batch_id": batch_id,
        "csv_source": str(Path(csv_path).resolve()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "industry": file_meta["industry"],
        "location": file_meta["location"],
        "language": file_meta["language"],
        "currency": file_meta["currency"],
        "currency_symbol": file_meta["currency_symbol"],
        "config": config,
        "stats": {
            "total": total,
            "filtered_out": filtered,
            "pending": pending,
            "in_progress": 0,
            "succeeded": 0,
            "failed": 0,
        },
        "leads": manifest_leads,
    }


def save_manifest(manifest: dict, path: Path):
    """Atomic write of manifest JSON."""
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    # Recompute stats
    stats = {"total": 0, "filtered_out": 0, "pending": 0, "in_progress": 0, "succeeded": 0, "failed": 0}
    for lead in manifest["leads"]:
        stats["total"] += 1
        status = lead.get("status", "pending")
        if status in stats:
            stats[status] += 1
    manifest["stats"] = stats

    tmp_path = path.with_suffix(".tmp")
    with open(tmp_path, "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    os.replace(tmp_path, path)


def load_manifest(path: str) -> dict:
    """Load existing manifest for resume."""
    with open(path, "r") as f:
        return json.load(f)

# ─── Site Generation ─────────────────────────────────────────────────────────

manifest_lock = asyncio.Lock()


async def generate_site(lead: dict, manifest: dict, manifest_path: Path, log_dir: Path):
    """Generate a single prospect site via Claude Code CLI."""
    slug = lead["slug"]
    name = lead["business_name"]
    url = lead["website"]

    # Update status
    async with manifest_lock:
        lead["status"] = "in_progress"
        lead["started_at"] = datetime.now(timezone.utc).isoformat()
        lead["attempts"] += 1
        save_manifest(manifest, manifest_path)

    log_file = log_dir / f"{slug}.log"

    # Build the Claude CLI command
    lang_instruction = ""
    if manifest.get("language", "English") != "English":
        lang_instruction = f" Write all website content in {manifest['language']}."

    prompt = (
        f'/prospect-site "{name}" {url} --auto'
        f'{lang_instruction}'
    )

    cmd = [
        "claude",
        "-p", prompt,
        "--output-format", "json",
        "--permission-mode", "acceptEdits",
        "--max-turns", "50",
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()

        # Save logs
        with open(log_file, "w") as f:
            f.write(f"=== STDOUT ===\n{stdout.decode(errors='replace')}\n")
            f.write(f"=== STDERR ===\n{stderr.decode(errors='replace')}\n")

        # Try to parse BATCH_RESULT from output
        output_text = stdout.decode(errors="replace")
        generated_url = None
        tier = None
        score = None

        # Look for BATCH_RESULT JSON
        batch_match = re.search(r"BATCH_RESULT:\s*(\{.*?\})", output_text)
        if batch_match:
            try:
                result = json.loads(batch_match.group(1))
                generated_url = result.get("generated_url")
                tier = result.get("tier")
                score = result.get("score")
            except json.JSONDecodeError:
                pass

        # Fallback: check profile.json
        if not generated_url:
            profile_path = PROSPECTS_DIR / slug / "profile.json"
            if profile_path.exists():
                with open(profile_path) as f:
                    profile = json.load(f)
                generated_url = profile.get("generatedSite", {}).get("url")
                tier = profile.get("designTier")
                score = profile.get("score", {}).get("total")

        if generated_url:
            async with manifest_lock:
                lead["status"] = "succeeded"
                lead["generated_url"] = generated_url
                lead["tier"] = tier
                lead["score"] = score
                lead["completed_at"] = datetime.now(timezone.utc).isoformat()
                save_manifest(manifest, manifest_path)
            return True
        else:
            async with manifest_lock:
                lead["status"] = "failed"
                lead["error"] = "No generated URL found in output or profile.json"
                lead["completed_at"] = datetime.now(timezone.utc).isoformat()
                save_manifest(manifest, manifest_path)
            return False

    except Exception as e:
        async with manifest_lock:
            lead["status"] = "failed"
            lead["error"] = str(e)
            lead["completed_at"] = datetime.now(timezone.utc).isoformat()
            save_manifest(manifest, manifest_path)
        return False


async def run_batch(manifest: dict, manifest_path: Path, concurrency: int, max_retries: int):
    """Run the batch site generation with concurrency control."""
    sem = asyncio.Semaphore(concurrency)
    log_dir = manifest_path.parent / "logs"
    log_dir.mkdir(exist_ok=True)

    # Collect eligible leads
    eligible = []
    for lead in manifest["leads"]:
        if lead["status"] == "pending":
            eligible.append(lead)
        elif lead["status"] == "failed" and lead["attempts"] < max_retries:
            lead["status"] = "pending"
            eligible.append(lead)

    if not eligible:
        print("  No eligible leads to process.")
        return

    total = len(eligible)
    completed = [0]
    succeeded = [0]
    failed = [0]

    async def worker(lead):
        async with sem:
            idx = lead["index"]
            name = lead["business_name"]
            active = sum(1 for l in manifest["leads"] if l["status"] == "in_progress")
            print(f"  [{completed[0]+1}/{total}] Building: {name} ({active+1} active, {succeeded[0]} ok, {failed[0]} fail)")

            result = await generate_site(lead, manifest, manifest_path, log_dir)
            completed[0] += 1
            if result:
                succeeded[0] += 1
            else:
                failed[0] += 1

    tasks = [asyncio.create_task(worker(lead)) for lead in eligible]
    await asyncio.gather(*tasks)

    print(f"\n  Batch complete: {succeeded[0]} succeeded, {failed[0]} failed out of {total}")

# ─── Results Export ──────────────────────────────────────────────────────────

def export_results_csv(manifest: dict, output_path: Path):
    """Export batch results to CSV."""
    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "business_name", "original_url", "generated_url", "status",
            "tier", "score", "rating", "reviews", "email", "phone", "error"
        ])
        for lead in manifest["leads"]:
            if lead["status"] == "filtered_out":
                continue
            writer.writerow([
                lead["business_name"],
                lead["website"],
                lead.get("generated_url", ""),
                lead["status"],
                lead.get("tier", ""),
                lead.get("score", ""),
                lead.get("rating", ""),
                lead.get("reviews", ""),
                lead.get("email", ""),
                lead.get("phone", ""),
                lead.get("error", ""),
            ])
    print(f"  Results saved to: {output_path}")

# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Batch Site Builder")
    parser.add_argument("csv_file", nargs="?", help="Path to lead CSV file")
    parser.add_argument("--concurrency", type=int, default=3, help="Max parallel Claude agents (default: 3)")
    parser.add_argument("--min-rating", type=float, help="Filter by minimum rating")
    parser.add_argument("--min-reviews", type=int, help="Filter by minimum review count")
    parser.add_argument("--resume", type=str, help="Resume from existing manifest JSON")
    parser.add_argument("--dry-run", action="store_true", help="Preview filtered leads only")
    parser.add_argument("--max-retries", type=int, default=2, help="Max retries per failed lead (default: 2)")
    parser.add_argument("--output", type=str, help="Path for results CSV")
    args = parser.parse_args()

    print("\n=== Batch Site Builder ===\n")

    if args.resume:
        # Resume mode
        print(f"  Resuming from: {args.resume}")
        manifest = load_manifest(args.resume)
        manifest_path = Path(args.resume)

        # Reset any in_progress back to pending (they were interrupted)
        for lead in manifest["leads"]:
            if lead["status"] == "in_progress":
                lead["status"] = "pending"
        save_manifest(manifest, manifest_path)

        stats = manifest["stats"]
        print(f"  Batch: {manifest['batch_id']}")
        print(f"  Industry: {manifest.get('industry', 'unknown')} | Location: {manifest.get('location', 'unknown')}")
        print(f"  Total: {stats['total']} | Succeeded: {stats['succeeded']} | Failed: {stats['failed']} | Pending: {stats['pending']}")
    else:
        if not args.csv_file:
            parser.error("csv_file is required (or use --resume)")

        csv_path = args.csv_file
        if not os.path.exists(csv_path):
            print(f"  ERROR: File not found: {csv_path}")
            sys.exit(1)

        # Parse filename for industry/location/language
        file_meta = parse_filename(csv_path)
        print(f"  CSV: {csv_path}")
        print(f"  Industry: {file_meta['industry']} | Location: {file_meta['location']}")
        print(f"  Language: {file_meta['language']} | Currency: {file_meta['currency']}")

        # Read and normalize CSV
        print("\n  Reading CSV...")
        leads = normalize_csv(csv_path)
        print(f"  Found {len(leads)} rows")

        # Filter
        print("\n  Filtering leads...")
        leads = filter_leads(leads, args.min_rating, args.min_reviews)

        # Create manifest
        config = {
            "concurrency": args.concurrency,
            "min_rating": args.min_rating,
            "min_reviews": args.min_reviews,
            "max_retries": args.max_retries,
        }
        manifest = create_manifest(csv_path, leads, config, file_meta)

        # Save manifest
        batch_dir = BATCHES_DIR / manifest["batch_id"]
        batch_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = batch_dir / "manifest.json"
        save_manifest(manifest, manifest_path)
        print(f"\n  Manifest saved: {manifest_path}")

    # Dry run — just show the leads
    if args.dry_run:
        print("\n  --- DRY RUN (no sites will be built) ---\n")
        for lead in manifest["leads"]:
            status_icon = {
                "pending": "  ",
                "filtered_out": "SKIP",
                "succeeded": " OK ",
                "failed": "FAIL",
            }.get(lead["status"], "  ?")
            name = lead["business_name"][:40].ljust(40)
            url = (lead.get("website") or "—")[:50]
            reason = lead.get("filter_reason", "")
            line = f"  [{status_icon}] {name} {url}"
            if reason:
                line += f"  ({reason})"
            print(line)

        pending = sum(1 for l in manifest["leads"] if l["status"] == "pending")
        print(f"\n  {pending} leads ready to build. Remove --dry-run to start.\n")
        return

    # Run the batch
    print(f"\n  Starting batch build (concurrency: {args.concurrency})...\n")
    asyncio.run(run_batch(manifest, manifest_path, args.concurrency, args.max_retries))

    # Export results
    output_path = args.output or str(manifest_path.parent / "batch_results.csv")
    export_results_csv(manifest, Path(output_path))

    print(f"\n  Manifest: {manifest_path}")
    print(f"  Results:  {output_path}")
    print(f"\n=== Done ===\n")


if __name__ == "__main__":
    main()
