#!/usr/bin/env python3
"""Independent image-only reference inventory; never rewrites book content.

marker_review.py BOOK CHAPTER --pages 149 --provider xai
marker_review.py BOOK CHAPTER --inspect-only
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from marker_evidence import (atomic_json, digest, file_hash, review_chapter,
                             validate_observation, read_json)
from worker_call import (call_api, extract_json, extract_spec, get_provider_config,
                         image_path, parse_pages, write_audit)


def latest_body_model(book_dir, page):
    path = Path(book_dir) / "ai_convert/worker_audit.jsonl"
    result = None
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if page in e.get("pages", []) and e.get("task") in {"body", "spotcheck", "vision_retry", "bounded_region_repair"}:
            result = e.get("model") or result
    return result


def observe(book_dir, chapter_id, page, provider="xai", model=None):
    chapters = read_json(Path(book_dir) / "ai_convert/chapters.json", [])
    chapter = next((c for c in chapters if str(c.get("id")) == str(chapter_id)), None)
    if chapter is None or not chapter["start_page"] <= page <= chapter["end_page"]:
        raise ValueError("observation page is outside the requested chapter")
    cfg = get_provider_config(provider, model)
    if cfg["model"] == latest_body_model(book_dir, page):
        raise ValueError("independent observation requires a different model from the latest body writer")
    img = image_path(book_dir, page)
    image_sha = file_hash(img)
    if not image_sha:
        raise ValueError(f"page image missing: {page}")
    # No OCR, body text, candidate digits, or previous observations in this prompt.
    spec = extract_spec("WORKER_SPEC_MARKER_REVIEW")
    prompt = spec + f"\n本次图像为 PDF 第 {page} 页。\n"
    observation = validate_observation(extract_json(call_api(cfg, prompt, [str(img)])))
    if file_hash(img) != image_sha:
        raise ValueError("page image changed during observation")
    record = {"schema_version": 1, "page": page, "chapter": chapter_id,
              "timestamp": datetime.now(timezone.utc).isoformat(),
              "provider": provider, "model": cfg["model"],
              "image_sha256": image_sha, "prompt_sha256": digest(prompt),
              "observation": observation}
    directory = Path(book_dir) / "ai_convert/marker_review/observations"
    name = f"page_{page:03d}-{digest(record)}.json"
    path = directory / name
    atomic_json(path, record)
    record_hash = file_hash(path)
    write_audit(book_dir, {"timestamp": record["timestamp"], "task": "marker_observation",
                          "chapter": chapter_id, "pages": [page], "provider": provider,
                          "model": cfg["model"], "image_sha256": image_sha,
                          "observation_file": str(path), "observation_sha256": record_hash,
                          "status": "ok"})
    atomic_json(directory / f"page_{page:03d}.json", {"record": name, "sha256": record_hash})
    return record


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("book_dir")
    ap.add_argument("chapter_id")
    ap.add_argument("--pages")
    ap.add_argument("--sample", type=int, help="Observe chapter boundaries plus a deterministic page sample")
    ap.add_argument("--provider", choices=["xai", "kimi", "gemini", "openai"], default="xai")
    ap.add_argument("--model")
    ap.add_argument("--inspect-only", action="store_true")
    args = ap.parse_args()
    if args.sample is not None:
        if args.sample < 2:
            ap.error("--sample must be at least 2 to include chapter boundaries")
        base = Path(args.book_dir) / "ai_convert"
        chapters = read_json(base / "chapters.json", [])
        chapter = next(c for c in chapters if str(c.get("id")) == args.chapter_id)
        available = [p for p in range(chapter["start_page"], chapter["end_page"] + 1)
                     if (base / f"edits/body/page_{p:03d}.json").is_file()]
        if not available:
            ap.error("no body pages available")
        middle = sorted(available[1:-1], key=lambda p: digest([args.chapter_id, p]))
        selected = sorted(set([available[0], available[-1]] + middle[:max(0, args.sample - 2)]))
        args.pages = ",".join(str(p) for p in selected)
    if not args.inspect_only and not args.pages:
        ap.error("provide --pages, --sample or --inspect-only")
    try:
        if not args.inspect_only:
            for page in parse_pages(args.pages):
                result = observe(args.book_dir, args.chapter_id, page, args.provider, args.model)
                obs = result["observation"]
                print(f"page {page}: {len(obs['references'])} references; complete={obs['complete']}", flush=True)
        report = review_chapter(args.book_dir, args.chapter_id)
        print(json.dumps({"status": report["status"],
                          "confirmed_pages": report["visually_confirmed_pages"],
                          "conflict_count": len(report["conflicts"]),
                          "conflicts": [{"page": c["page"], "kind": c["kind"]} for c in report["conflicts"]]},
                         ensure_ascii=False, indent=2))
    except Exception as e:
        # Provider errors can contain request bodies; don't persist credentials
        # or raw request/response headers in review error logs.
        print(f"marker observation failed ({type(e).__name__}); no content adopted", file=sys.stderr)
        return 2
    return 1 if report["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
