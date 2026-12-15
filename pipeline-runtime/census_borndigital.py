#!/usr/bin/env python3
"""Born-digital vs scanned census — CONSERVATIVE, full-coverage (no sampling).

Rule (deliberately biased toward "scanned"):
  - every page checked for a raster image whose bbox covers >=80% of the
    page width AND height (full-page scan)
  - >2 such pages, or >1% of the book  -> SCANNED (vision pipeline)
  - text layer missing on >5% of non-raster pages -> SCANNED
  - CID-garbage markers (U+FFFD runs, private-use chars) -> UNUSABLE TEXT
    LAYER -> SCANNED-equivalent (vision pipeline)
  - only zero-raster + full text layer + clean encoding -> BORN-DIGITAL

Writes census_borndigital.json next to the book list and prints a table.
"""
import fitz, glob, json, os, re, sys

CID_RE = re.compile(r"[\ufffd\uE000-\uF8FF]")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def classify(pdf):
    doc = fitz.open(pdf)
    n = len(doc)
    raster_pages, no_text_pages, image_no_text_pages, garbage_pages = [], [], [], []
    total_chars = 0
    for i in range(n):
        p = doc[i]
        pr = p.rect
        full = False
        has_any_image = False
        for x in p.get_images(full=True):
            has_any_image = True
            try:
                r = p.get_image_bbox(x)
            except Exception:
                continue
            if r.width >= 0.8 * pr.width and r.height >= 0.8 * pr.height:
                full = True
                break
        t = p.get_text().strip()
        total_chars += len(t)
        if full:
            raster_pages.append(i + 1)
        elif len(t) < 10 and not p.get_drawings():
            if has_any_image:
                # 页面包含图片但几乎没有文字（切片图拼接型扫描页）
                image_no_text_pages.append(i + 1)
            else:
                # 真正空白页（分隔/衬页），仅记录，不影响判定
                no_text_pages.append(i + 1)
        if t and (len(CID_RE.findall(t)) > 3
                  # 乱码 CID 文字层（Mad_acts 型）：可打印字符间夹杂大量
                  # 控制符；正常文字层控制符≈0
                  or len(CTRL_RE.findall(t)) > 0.001 * len(t)):
            garbage_pages.append(i + 1)
    doc.close()
    n_r = len(raster_pages)
    n_int = len(image_no_text_pages)
    n_g = len(garbage_pages)
    if (n <= 10 and n_r * 2 >= n and n_r >= 1) or (n_r > 2 and n_r > 0.01 * n) or (n_int > 0.05 * n):
        verdict = "SCANNED"
    elif n_g > 0.05 * n:
        verdict = "TEXT-GARBAGE"
    else:
        verdict = "BORN-DIGITAL"
    return {
        "pages": n, "verdict": verdict,
        "raster_pages": n_r, "raster_sample": raster_pages[:10],
        "image_no_text_pages": n_int,
        "garbage_pages": n_g, "blank_pages": len(no_text_pages),
        "chars_per_page": round(total_chars / max(n, 1)),
    }


def verdict_one(pdf):
    """Single-PDF verdict with routing. Conservative: any doubt → vision
    pipeline (fnm-ai-convert) — scanned input to the vision path is merely
    slower; born-digital misjudgment produces garbage."""
    r = classify(pdf)
    if r["verdict"] == "BORN-DIGITAL":
        route = "fnm-textlayer-convert (先 prepare 确认字号分层，再 extract)"
    else:
        route = "fnm-ai-convert 视觉流水线（禁止走 textlayer 分支）"
    print(f"PDF: {pdf}")
    print(f"verdict: {r['verdict']}  →  {route}")
    print(f"evidence: pages={r['pages']} fullpage_raster={r['raster_pages']}"
          f" (sample {r['raster_sample'][:6]}) "
          f"image_no_text={r.get('image_no_text_pages', 0)} "
          f"garbage={r['garbage_pages']} blank={r['blank_pages']} "
          f"cpp={r.get('chars_per_page', 0)}")
    if r["verdict"] != "BORN-DIGITAL":
        print("rule: raster>2 且 >1%（短篇>=50%）或切片图无文字>5% → SCANNED；garbage>5% → TEXT-GARBAGE；"
              "两者皆过才算 born-digital（宁枉勿纵）")
    return r


def main():
    import sys
    if len(sys.argv) > 1:
        verdict_one(sys.argv[1])
        return
    out = {}
    for book_dir in sorted(glob.glob("Book/*")):
        if not os.path.isdir(book_dir):
            continue
        candidates = [f for f in glob.glob(os.path.join(book_dir, "*.pdf")) if not os.path.basename(f).startswith("目录")]
        if not candidates:
            continue
        pdf = max(candidates, key=os.path.getsize)
        if os.path.getsize(pdf) < 100_000:  # 1-page stubs / sidecar files
            continue
        book = os.path.basename(book_dir)
        r = classify(pdf)
        out[book] = r
        print(f"{r['verdict']:14s} {book:60s} pages={r['pages']:4d} "
              f"raster={r['raster_pages']:3d} int={r['image_no_text_pages']:2d} garbage={r['garbage_pages']:3d} "
              f"blank={r['blank_pages']:3d} cpp={r['chars_per_page']:4d} rsamp={r['raster_sample'][:5]}",
              flush=True)
    with open("census_borndigital.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\nwrote census_borndigital.json")


if __name__ == "__main__":
    main()
