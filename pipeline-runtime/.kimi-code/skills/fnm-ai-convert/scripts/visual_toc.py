#!/usr/bin/env python3
"""Scan for table-of-contents candidate pages and render them for AI vision.

This script is a CANDIDATE FINDER ONLY. It does NOT call any vision model.
All TOC extraction (deciding which pages are real TOC pages, reading entries,
assigning role_hint / printed_page / depth, resolving page offsets) is done
by the orchestrating multimodal model, which Reads the rendered PNGs.

Handles TOC pages at front OR back of book (French books often have TOC at end).

Usage:
    python visual_toc.py <pdf_path> <raw_pages.json> --out <toc_draft.json> \
        [--img-dir <page_images_dir>] [--toc-pages '5-8' or '590-595'] [--config config.json]

Output (toc_draft.json):
    {
      "candidate_pages": [1-based page numbers that may be TOC pages],
      "per_page_ocr": { "<page>": "<first ~400 chars of OCR markdown>" },
      "image_dir": "<dir where page_NNN.png were written>"
    }

The AI then Reads page_images/page_NNN.png for each candidate, judges which are
real TOC pages, extracts entries, and writes the final toc.json.
"""

import argparse, json, os, re, subprocess, sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "..", "config.json")


def load_config(config_path):
    if os.path.exists(config_path):
        with open(config_path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def pdf_page_count(pdf_path):
    try:
        out = subprocess.check_output(["pdfinfo", pdf_path], stderr=subprocess.DEVNULL)
        for line in out.decode().split("\n"):
            if line.startswith("Pages:"):
                return int(line.split(":")[1].strip())
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(pdf_path)
        return len(pdf)
    except Exception:
        pass
    return 0


def render_pages_to_png(pdf_path, page_indices, out_dir, dpi=300):
    """Render specific 0-based PDF pages to page_NNN.png (1-indexed filename)."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        sys.exit("pypdfium2 not installed. Run: pip install pypdfium2")
    os.makedirs(out_dir, exist_ok=True)
    pdf = pdfium.PdfDocument(pdf_path)
    written = []
    for idx in page_indices:
        if idx < 0 or idx >= len(pdf):
            continue
        page = pdf[idx]
        bitmap = page.render(scale=dpi / 72.0)
        img = bitmap.to_pil()
        out_path = os.path.join(out_dir, f"page_{idx + 1:03d}.png")
        img.save(out_path, format="PNG")
        written.append(idx + 1)
    return written


def _is_toc_heading(md):
    """Check if a TOC keyword appears in a heading position (not mid-sentence)."""
    heading_kws = [
        r"table\s+des\s+mati[eè]res",
        r"sommaire",
        r"contents",
        r"inhaltsverzeichnis",
        r"目\s*录",
    ]
    for kw in heading_kws:
        pattern = re.compile(
            r"(?:^|\n)\s*(?:#{1,4}\s+)?" + kw + r"\s*$",
            re.IGNORECASE | re.MULTILINE,
        )
        if pattern.search(md):
            return True
    return False


def _count_toc_entry_lines(md):
    """Count lines that look like TOC entries (title + page number pattern)."""
    dotted = re.compile(r".{10,}\s*\.{3,}\s*\d{1,4}")
    spaced_page = re.compile(
        r"^(?!\d{1,3}\.\s)"
        r".{8,}"
        r"\s{2,}"
        r"\d{1,4}\s*$",
        re.MULTILINE,
    )
    dot_count = len(dotted.findall(md))
    spaced_count = len(spaced_page.findall(md))
    return dot_count + spaced_count


def find_toc_candidates(raw_pages, total_pages, toc_cfg):
    """Scan pages for TOC-like content. Returns list of 0-based page indices."""
    front_pages = toc_cfg.get("scan_pages", {}).get("front", list(range(1, 11)))
    back_ratio = toc_cfg.get("scan_pages", {}).get("back_ratio", 0.05)

    front_indices = [p - 1 for p in front_pages if 1 <= p <= total_pages]

    back_count = max(10, int(total_pages * back_ratio))
    back_start = total_pages - back_count
    back_indices = list(range(max(0, back_start), total_pages))

    toc_front = []
    toc_back = []

    for pg in raw_pages:
        bp = pg.get("bookPage", 0)
        idx = bp - 1
        md = pg.get("markdown", "")

        score = 0
        if _is_toc_heading(md):
            score += 10
        entry_count = _count_toc_entry_lines(md)
        if entry_count >= 5:
            score += 5
        elif entry_count >= 3:
            score += 2

        if score >= 2:
            if idx in front_indices or idx < 20:
                toc_front.append((idx, score))
            elif idx in back_indices or idx > total_pages - 30:
                toc_back.append((idx, score))

    if not toc_front and not toc_back:
        print("  No TOC detected in OCR text. Using scan ranges for AI vision.")
        return front_indices[:6] + back_indices[-6:]

    front_score = sum(s for _, s in toc_front)
    back_score = sum(s for _, s in toc_back)

    if toc_front and toc_back:
        if front_score >= back_score * 2:
            chosen = [idx for idx, _ in toc_front]
            print(f"  TOC at front (score {front_score} vs back {back_score})")
        elif back_score >= front_score * 2:
            chosen = [idx for idx, _ in toc_back]
            print(f"  TOC at back (score {back_score} vs front {front_score})")
        else:
            chosen = [idx for idx, _ in toc_front] + [idx for idx, _ in toc_back]
            print(f"  TOC at both front ({front_score}) and back ({back_score})")
    elif toc_front:
        chosen = [idx for idx, _ in toc_front]
        print(f"  TOC at front (score {front_score})")
    else:
        chosen = [idx for idx, _ in toc_back]
        print(f"  TOC at back (score {back_score})")

    # Expand to catch multi-page TOCs
    result = set()
    for idx in chosen:
        for offset in range(-6, 5):
            candidate = idx + offset
            if 0 <= candidate < total_pages:
                result.add(candidate)
    return sorted(result)


def main():
    ap = argparse.ArgumentParser(description="Visual TOC candidate scanner (no vision API)")
    ap.add_argument("pdf", help="Path to PDF file")
    ap.add_argument("raw_pages", help="Path to raw_pages.json")
    ap.add_argument("--out", required=True, help="Output toc_draft.json path")
    ap.add_argument("--img-dir", default=None,
                    help="Directory to render candidate PNGs (default: alongside --out, in page_images/)")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="Config file path")
    ap.add_argument("--toc-pages", help="Explicit TOC page range, e.g. '5-8' or '590-595' (skip scanning)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    toc_cfg = cfg.get("toc", {})

    total_pages = pdf_page_count(args.pdf)
    print(f"PDF: {args.pdf} ({total_pages} pages)")

    with open(args.raw_pages, encoding="utf-8") as f:
        raw_data = json.load(f)
    raw_pages = raw_data.get("pages", raw_data if isinstance(raw_data, list) else [])

    # Determine candidate pages (0-based)
    if args.toc_pages:
        parts = args.toc_pages.split("-")
        start = int(parts[0])
        end = int(parts[1]) if len(parts) > 1 else start
        candidates = list(range(start - 1, end))
        print(f"Using specified TOC pages: {start}-{end}")
    else:
        print("Scanning for TOC candidate pages...")
        candidates = find_toc_candidates(raw_pages, total_pages, toc_cfg)
        if not candidates:
            sys.exit("No TOC candidate pages found")
        print(f"  Found {len(candidates)} candidate pages: "
              f"{[c + 1 for c in candidates[:8]]}{'...' if len(candidates) > 8 else ''}")

    # Render candidate PNGs for the AI to Read
    out_dir = os.path.dirname(os.path.abspath(args.out))
    img_dir = args.img_dir or os.path.join(out_dir, "page_images")
    print(f"Rendering {len(candidates)} candidate PNGs → {img_dir}/ ...")
    written = render_pages_to_png(args.pdf, candidates, img_dir, dpi=300)

    # Per-page OCR summary (first ~400 chars) so the AI has text context too
    page_map = {p.get("bookPage", i + 1): p for i, p in enumerate(raw_pages)}
    per_page_ocr = {}
    for p in written:
        md = page_map.get(p, {}).get("markdown", "")
        per_page_ocr[str(p)] = md[:400]

    draft = {
        "candidate_pages": written,
        "per_page_ocr": per_page_ocr,
        "image_dir": img_dir,
        "note": ("Candidate TOC pages rendered. AI must Read each page_NNN.png, "
                 "judge which are real TOC pages, extract entries "
                 "(title/depth/printed_page/role_hint/parent_title), resolve the "
                 "printed→PDF page offset by visual + OCR title search, and write toc.json."),
    }

    os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(draft, f, ensure_ascii=False, indent=2)

    print(f"\nOutput: {args.out}")
    print(f"  {len(written)} candidate pages rendered to {img_dir}/")
    print("  → AI Reads the PNGs and writes the final toc.json.")


if __name__ == "__main__":
    main()
