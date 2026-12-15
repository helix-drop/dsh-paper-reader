#!/usr/bin/env python3
"""Extract specific pages from raw_pages.json for AI processing.

Usage:
    python read_chapter_pages.py <raw_pages.json> --pages 25-48 [--format full|text|blocks]
    python read_chapter_pages.py <raw_pages.json> --pages 25-48 --compare <raw_pages_paddle.json>

Formats:
    full   — complete page objects (markdown + fnBlocks + prunedResult)
    text   — markdown text only (compact, for text-mode AI)
    blocks — structured blocks with labels from prunedResult

With --compare, appends the second OCR source's markdown for each page
under a "_compare_markdown" key (full/blocks) or "--- compare ---" section (text).
"""

import argparse, json, sys


def parse_page_range(spec, total):
    if not spec:
        return list(range(1, total + 1))
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            pages.update(range(int(a), int(b) + 1))
        else:
            pages.add(int(part))
    return sorted(p for p in pages if 1 <= p <= total)


def extract_full(page):
    return {
        "bookPage": page.get("bookPage"),
        "pdfPage": page.get("pdfPage"),
        "markdown": page.get("markdown", ""),
        "footnotes": page.get("footnotes", ""),
        "fnBlocks": page.get("fnBlocks", []),
        "prunedResult": page.get("prunedResult"),
    }


def extract_text(page):
    parts = [f"=== Page {page.get('bookPage', '?')} ==="]
    md = page.get("markdown", "")
    if md:
        parts.append(md)
    fn = page.get("footnotes", "")
    if fn:
        parts.append(f"--- footnotes ---\n{fn}")
    return "\n".join(parts)


def extract_blocks(page):
    pr = page.get("prunedResult") or {}
    blocks = pr.get("parsing_res_list", [])
    return {
        "bookPage": page.get("bookPage"),
        "blocks": [
            {
                "label": b.get("block_label", ""),
                "content": b.get("block_content", ""),
                "bbox": b.get("block_bbox"),
            }
            for b in blocks
        ],
        "fnBlocks": page.get("fnBlocks", []),
    }


def main():
    ap = argparse.ArgumentParser(description="Extract pages from raw_pages.json")
    ap.add_argument("raw_pages", help="Path to raw_pages.json")
    ap.add_argument("--pages", required=True, help="Page range, e.g. 25-48,60-62")
    ap.add_argument(
        "--format",
        choices=["full", "text", "blocks"],
        default="full",
        help="Output format (default: full)",
    )
    ap.add_argument(
        "--compare",
        help="Path to second raw_pages JSON for dual-OCR comparison (e.g. raw_pages_paddle.json)",
    )
    args = ap.parse_args()

    with open(args.raw_pages, encoding="utf-8") as f:
        data = json.load(f)

    all_pages = data.get("pages", [])
    page_map = {p.get("bookPage", i + 1): p for i, p in enumerate(all_pages)}
    total = max(page_map.keys()) if page_map else 0
    wanted = parse_page_range(args.pages, total)
    missing = [p for p in wanted if p not in page_map]
    if missing:
        print(f"Warning: pages not found: {missing}", file=sys.stderr)

    compare_map = {}
    if args.compare:
        with open(args.compare, encoding="utf-8") as f:
            cdata = json.load(f)
        cpages = cdata.get("pages", [])
        compare_map = {p.get("bookPage", i + 1): p for i, p in enumerate(cpages)}

    if args.format == "text":
        for p in wanted:
            if p in page_map:
                print(extract_text(page_map[p]))
                if p in compare_map:
                    print(f"--- compare (page {p}) ---")
                    print(compare_map[p].get("markdown", ""))
                print()
    elif args.format == "blocks":
        result = [extract_blocks(page_map[p]) for p in wanted if p in page_map]
        for item in result:
            bp = item["bookPage"]
            if bp in compare_map:
                item["_compare_markdown"] = compare_map[bp].get("markdown", "")
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    else:
        result = [extract_full(page_map[p]) for p in wanted if p in page_map]
        for item in result:
            bp = item["bookPage"]
            if bp in compare_map:
                item["_compare_markdown"] = compare_map[bp].get("markdown", "")
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
