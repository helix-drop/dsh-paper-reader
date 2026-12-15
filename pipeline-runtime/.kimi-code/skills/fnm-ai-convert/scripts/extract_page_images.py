#!/usr/bin/env python3
"""Extract PDF pages as high-resolution PNG images for vision-mode processing.

Usage:
    python extract_page_images.py <pdf> --out <dir> [--pages 1-50] [--dpi 300]

Outputs page_001.png, page_002.png, ... (1-indexed, matching bookPage in raw_pages.json).
PNG at 300 DPI preserves superscript detail needed for marker detection.
"""

import argparse, os, sys


def parse_page_range(spec, total):
    """Parse '1-50,100-120' into a sorted list of 1-based page numbers."""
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


def extract(pdf_path, out_dir, pages_spec, dpi):
    try:
        import pypdfium2 as pdfium
    except ImportError:
        sys.exit("pypdfium2 not installed. Run: pip install pypdfium2")

    os.makedirs(out_dir, exist_ok=True)
    pdf = pdfium.PdfDocument(pdf_path)
    total = len(pdf)
    pages = parse_page_range(pages_spec, total)

    print(f"PDF: {total} pages, extracting {len(pages)} pages at {dpi} DPI")
    for p in pages:
        page = pdf[p - 1]
        bitmap = page.render(scale=dpi / 72.0)
        img = bitmap.to_pil()
        out_path = os.path.join(out_dir, f"page_{p:03d}.png")
        img.save(out_path, format="PNG")
    print(f"Done → {out_dir}/ ({len(pages)} images, {dpi} DPI PNG)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Extract PDF pages as PNG images")
    ap.add_argument("pdf", help="Path to PDF file")
    ap.add_argument("--out", required=True, help="Output directory")
    ap.add_argument("--pages", default=None, help="Page range, e.g. 1-50,100-120 (default: all)")
    ap.add_argument("--dpi", type=int, default=300, help="Resolution (default: 300)")
    args = ap.parse_args()
    extract(args.pdf, args.out, args.pages, args.dpi)
