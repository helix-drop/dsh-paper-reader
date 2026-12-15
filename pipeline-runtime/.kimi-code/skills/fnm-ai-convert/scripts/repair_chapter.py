#!/usr/bin/env python3
"""Auto-repair a chapter after verify_page_json reports blocking issues.

Strategy per flagged page:
  1. Single-page Worker body task (with Doubao as first retry if available).
  2. If vision still fails / truncates, OCR rebuild the page.
  3. Spot-check the OCR reconstruction against the original image.
  4. Re-verify. Repeat up to 2 cycles.

Usage:
    python3 repair_chapter.py <book_dir> <chapter_id> [--max-cycles 2]
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from verify_page_json import verify_chapter


def run_cmd(cmd, timeout=600):
    """Run a shell command and return (ok, stdout)."""
    print(f"  $ {' '.join(cmd)}")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        if result.returncode != 0 and result.stderr:
            print(result.stderr, file=sys.stderr)
        return result.returncode == 0, result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        return False, "TIMEOUT"


def parse_flagged_pages(errors):
    """Extract page numbers needing repair from verify errors.

    Covers BLOCKED/SUSPICIOUS messages emitted by verify_page_json.py and
    the strengthened checks in worker_call.py's post-transcription auditor.
    """
    pages = set()
    for e in errors:
        # Only act on real problems, not plain warnings
        if "BLOCKED" not in e and "SUSPICIOUS" not in e:
            continue

        # Missing body page file
        m = re.search(r"body page (\d+) missing", e)
        if m:
            pages.add(int(m.group(1)))
            continue

        # Severe under-segmentation / truncation / low coverage / similarity
        for pat in [
            r"page (\d+):?\s+BLOCKED: page \1 has only 1 body paragraph",
            r"page (\d+).*?truncated_last_paragraph",
            r"page (\d+).*?low_coverage",
            r"page (\d+).*?similarity to OCR is",
            r"page (\d+).*?missing expected marker",
            r"page (\d+).*?likely transition page",
            r"page (\d+).*?continues_to_next=true",
        ]:
            m = re.search(pat, e)
            if m:
                pages.add(int(m.group(1)))
                break
        else:
            # Cross-page gap / continuity mismatch mentions two pages
            m = re.search(r"between page (\d+) and (\d+)", e)
            if m:
                pages.add(int(m.group(1)))
                pages.add(int(m.group(2)))

    return sorted(pages)


def find_pages_for_missing_marker(book_dir, chapter_id, anchor_num):
    """Use prescan hints to locate which page should contain a missing marker."""
    prescan_path = Path(book_dir) / "ai_convert" / "edits" / "prescan" / f"chapter_{chapter_id}.json"
    if not prescan_path.exists():
        return []
    with open(prescan_path, encoding="utf-8") as f:
        data = json.load(f)
    hints = data.get("hints", {})
    target = f"[^{anchor_num}]"
    pages = []
    for page_str, hh in hints.items():
        for h in hh:
            if h.get("anchor") == target:
                pages.append(int(page_str))
                break
    return pages


def expand_marker_issues(errors, book_dir, chapter_id):
    """Turn 'anchor [^N] defined but never referenced' into concrete page numbers."""
    pages = set()
    for e in errors:
        m = re.search(r"anchor \[\^(\d+)\] defined in notes but never referenced", e)
        if m:
            num = m.group(1)
            for p in find_pages_for_missing_marker(book_dir, chapter_id, num):
                pages.add(p)
    return sorted(pages)


def repair_page(book_dir, chapter_id, page_num, provider=None):
    from worker_call import DEFAULT_PROVIDER
    provider = provider or DEFAULT_PROVIDER
    """Try vision single-page, then OCR rebuild + spotcheck."""
    print(f"\n--- repairing page {page_num} ---")

    # 1. Single-page vision retry
    ok, out = run_cmd([
        sys.executable, str(SCRIPT_DIR / "worker_call.py"),
        "body", book_dir, chapter_id,
        "--pages", str(page_num),
        "--provider", provider,
    ])
    if ok:
        print(f"  vision retry succeeded for page {page_num}")
        return True
    print(f"  vision retry failed: {out[:200]}")

    # worker_call owns the guarded retry/rebuild protocol. A failed command
    # is not evidence of two failed visual transcriptions and never authorizes
    # a second, unguarded OCR reconstruction here.
    return False


def main():
    ap = argparse.ArgumentParser(description="Auto-repair a chapter after verify failures")
    ap.add_argument("book_dir", help="Book directory")
    ap.add_argument("chapter_id", help="Chapter ID")
    ap.add_argument("--max-cycles", type=int, default=2, help="Max repair cycles")
    args = ap.parse_args()

    for cycle in range(1, args.max_cycles + 1):
        print(f"\n=== repair cycle {cycle} ===")
        errors, failed = verify_chapter(args.book_dir, args.chapter_id)
        blocking = [e for e in errors if "WARNING" not in e[:40]]
        if not blocking:
            print("✓ no blocking issues remaining")
            sys.exit(0)

        if any("marker_review" in e for e in blocking):
            print("Marker conflicts require marker_review.py image adjudication before content repair.")
            sys.exit(1)
        pages = parse_flagged_pages(blocking)
        pages += expand_marker_issues(blocking, args.book_dir, args.chapter_id)
        pages = sorted(set(pages))
        if not pages:
            print("  could not map blocking issues to pages; manual fix required")
            for e in blocking:
                print(f"    - {e}")
            sys.exit(1)

        print(f"  flagged pages: {pages}")
        for page_num in pages:
            # Legacy repair entry: use the current transcription default first.
            from worker_call import DEFAULT_PROVIDER
            provider = DEFAULT_PROVIDER if cycle == 1 else "kimi"
            repair_page(args.book_dir, args.chapter_id, page_num, provider=provider)

    # Final verify
    errors, failed = verify_chapter(args.book_dir, args.chapter_id)
    blocking = [e for e in errors if "WARNING" not in e[:40]]
    if blocking:
        print("\n✗ still blocking after repair cycles:", file=sys.stderr)
        for e in blocking:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)
    print("✓ chapter repaired")


if __name__ == "__main__":
    main()
