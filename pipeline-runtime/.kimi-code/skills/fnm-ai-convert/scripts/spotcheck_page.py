#!/usr/bin/env python3
"""Worker spot-check of a body page against the original image.

Usage:
    python3 spotcheck_page.py <book_dir> <chapter_id> <page_num> [--provider kimi]

Reads the current edits/body/page_NNN.json (typically an OCR fallback), shows the
original page image to a vision Worker, and asks it to verify/correct the text.
The corrected JSON overwrites the input file.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Reuse API plumbing from worker_call.py
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from worker_call import (
    get_provider_config,
    call_api,
    extract_json,
    image_path,
    write_audit,
)


SPOTCHECK_PROMPT = """你是视觉复核 Worker。你面前是原书一页的图片，以及一个候选转写文本（可能来自 OCR fallback）。

任务：
1. 逐句对照图片，修正候选文本中的 OCR 错误、漏段、段落边界错误、遗漏的脚注 marker。
2. 不要添加图片中没有的内容，不要润色或改写。
3. 按 v2 body JSON schema 输出整页结果。
4. 如果候选文本基本正确，可原样输出；如有错误，仅修正错误部分。
5. 必须包含页眉（记入 metadata.header_removed）、正文段落、页底注释定义（如有）。
6. 段落切分以图片中段首缩进/空行为准。
7. 图版 caption 用 `kind="figure_caption"`，不参与跨页正文连续。

输出要求：仅输出一个 JSON 对象，不要解释。
{
  "body_pages": [
    {
      "schema_version": 2,
      "book_page": {page_num},
      "chapter_id": "{chapter_id}",
      "mode": "vision",
      "reason_fallback": "post-ocr spotcheck",
      "regions": ["header", "body", ...],
      "paragraphs": [
        {
          "pid": "p{page_num_str}_1",
          "kind": "body",
          "text": "...",
          "markers": [],
          "continues_from_prev": false,
          "continues_to_next": false
        }
      ],
      "metadata": {"header_removed": "...", "issues": []}
    }
  ],
  "notes_definitions": []
}

候选转写（仅供参考，以图片为准）：
{candidate_text}
"""


def load_body_json(book_dir, page_num):
    p = Path(book_dir) / "ai_convert" / "edits" / "body" / f"page_{page_num:03d}.json"
    if not p.exists():
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def append_notes(book_dir, chapter_id, definitions):
    if not definitions:
        return 0
    notes_path = Path(book_dir) / "ai_convert" / "edits" / "notes" / f"chapter_{chapter_id}.json"
    if notes_path.exists():
        with open(notes_path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"schema_version": 2, "chapter_id": chapter_id, "definitions": []}
    existing = {d.get("anchor") for d in data["definitions"]}
    added = 0
    for d in definitions:
        # Skip malformed entries — a Worker returning a non-dict or anchor-less
        # definition must not crash the run (the body file has already been
        # overwritten at this point, so a crash here also loses the audit record).
        if not isinstance(d, dict):
            continue
        anchor = d.get("anchor")
        if not anchor or anchor in existing:
            continue
        data["definitions"].append(d)
        existing.add(anchor)
        added += 1
    with open(notes_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return added


def main():
    ap = argparse.ArgumentParser(description="Spot-check a body page against the original image")
    ap.add_argument("book_dir", help="Book directory")
    ap.add_argument("chapter_id", help="Chapter ID")
    ap.add_argument("page_num", type=int, help="PDF page number")
    ap.add_argument("--provider", default="kimi",
                    choices=["kimi", "xai"], help="API provider")
    ap.add_argument("--model", default=None, help="Override model name")
    args = ap.parse_args()
    if not (Path(args.book_dir) / ".candidate.json").exists():
        import subprocess
        from candidate_workflow import create, adopt
        stage = create(args.book_dir, args.chapter_id, [args.page_num])
        forwarded = sys.argv[1:]
        forwarded[0] = str(stage)
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), *forwarded])
        if result.returncode == 0:
            accepted, manifest = adopt(stage)
            print(f"candidate {manifest['status']}: {stage}")
            sys.exit(0 if accepted else 1)
        sys.exit(result.returncode)

    candidate = load_body_json(args.book_dir, args.page_num)
    candidate_text = ""
    if candidate:
        candidate_text = "\n\n".join(
            p.get("text", "") for p in candidate.get("paragraphs", [])
        )

    provider_cfg = get_provider_config(args.provider, args.model)
    img_path = str(image_path(args.book_dir, args.page_num))
    if not os.path.exists(img_path):
        print(f"ERROR: image not found: {img_path}", file=sys.stderr)
        sys.exit(1)

    # NOTE: the template contains literal JSON braces, so str.format() would
    # KeyError — substitute placeholders with .replace() ({page_num_str} first:
    # {page_num} is its prefix).
    prompt = (SPOTCHECK_PROMPT
              .replace("{page_num_str}", f"{args.page_num:03d}")
              .replace("{page_num}", str(args.page_num))
              .replace("{chapter_id}", args.chapter_id)
              .replace("{candidate_text}",
                       candidate_text or "（无候选文本，请完全基于图片转写）"))

    print(f"  spotchecking page {args.page_num} with {provider_cfg['model']}...")
    raw = call_api(provider_cfg, prompt, [img_path])
    data = extract_json(raw)
    body_pages = data.get("body_pages", [])
    if not body_pages:
        print("ERROR: Worker returned no body_pages", file=sys.stderr)
        sys.exit(1)

    page_data = body_pages[0]
    page_data["book_page"] = args.page_num
    page_data["chapter_id"] = args.chapter_id

    # Schema 归一化闸门（pid 前缀、markers 字符串→对象、regions 非法枚举、
    # paragraph_summary 派生——重建/抽验链降级产物的机械修复）
    from page_json_schema import normalize_body_page
    for fix in normalize_body_page(page_data):
        print(f"  [normalize] p{args.page_num}: {fix}", flush=True)

    # Validate structure BEFORE overwriting the on-disk body file: a malformed
    # Worker payload must never clobber the existing page (real incident: a
    # post-write crash left a page polluted with no audit birth record).
    paras = page_data.get("paragraphs")
    if (not isinstance(paras, list) or not paras
            or any(not isinstance(p, dict) or not isinstance(p.get("text"), str)
                   for p in paras)):
        print("ERROR: Worker returned malformed paragraphs; body file left untouched",
              file=sys.stderr)
        sys.exit(1)

    body_dir = Path(args.book_dir) / "ai_convert" / "edits" / "body"
    body_dir.mkdir(parents=True, exist_ok=True)
    body_path = body_dir / f"page_{args.page_num:03d}.json"
    with open(body_path, "w", encoding="utf-8") as f:
        json.dump(page_data, f, ensure_ascii=False, indent=2)

    added = append_notes(args.book_dir, args.chapter_id, data.get("notes_definitions", []))

    write_audit(args.book_dir, {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "spotcheck",
        "chapter": args.chapter_id,
        "pages": [args.page_num],
        "provider": args.provider,
        "model": provider_cfg["model"],
        "body_files": [str(body_path)],
        "notes_added": added,
        "status": "ok",
    })

    print(f"✓ spotcheck done: {body_path} ({len(page_data.get('paragraphs', []))} paragraphs, {added} notes added)")


if __name__ == "__main__":
    main()
