#!/usr/bin/env python3
"""OCR-first delivery: at most two processing rounds for each source page.

Round 1 persists OCR Markdown before any model/configuration/network access.
Round 2 optionally calls one model once. Rejection, timeout and malformed output
consume that round too. Diagnostics never start a third round or block delivery.
The strict golden workflow remains separate; this does not assert verification.
"""
import argparse
import fcntl
import json
import os
import re
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from marker_evidence import atomic_json, digest, file_hash, read_json

SOURCES = ("raw_pages_paddle.json", "raw_pages_mineru.json", "raw_pages.json")


def atomic_text(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_sources(book):
    sources, issues = {}, []
    for name in SOURCES:
        path = Path(book) / name
        if not path.exists():
            continue
        try:
            data = read_json(path)
            pages = data.get("pages", []) if isinstance(data, dict) else data
            if not isinstance(pages, list):
                raise ValueError("pages must be a list")
            sources[name] = {int(p["bookPage"]): p for p in pages
                             if isinstance(p, dict) and p.get("bookPage") is not None}
        except (ValueError, TypeError, KeyError, OSError):
            issues.append(f"unreadable_source:{name}")
    return sources, issues


def ocr_text(page):
    # Preserve OCR content. Do not infer paragraph breaks or footnote numbering.
    parts = []
    for field in ("markdown", "footnotes", "fnBlocks"):
        value = page.get(field)
        if not value:
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if text.strip() and text.strip() not in parts:
            parts.append(text.strip())
    return "\n\n".join(parts)


def normalize(text):
    return re.sub(r"\s+", "", text)


def baseline(page, sources, preferred=None):
    candidates = {name: ocr_text(pages[page]) for name, pages in sources.items() if page in pages}
    available = [name for name in SOURCES if candidates.get(name)]
    if preferred in available:
        available.remove(preferred)
        available.insert(0, preferred)
    selected = available[0] if available else None
    text = candidates.get(selected, "")
    problems = []
    if not text:
        problems.append("no_ocr_text")
    if "\ufffd" in text:
        problems.append("ocr_replacement_characters")
    if len(available) < 2:
        problems.append("no_independent_ocr_comparison")
    if len(available) >= 2:
        a = normalize(text)
        if any(SequenceMatcher(None, a, normalize(candidates[n]), autojunk=False).ratio() < .985
               for n in available[1:]):
            problems.append("ocr_disagreement")
    return selected, text, candidates, problems


def request_model(book, page, text, candidates, issues, provider, model, timeout):
    from worker_call import get_provider_config, call_api, extract_json, extract_spec
    config = dict(get_provider_config(provider, model))
    config.update(bounded_attempt=True, request_timeout=timeout, request_deadline=timeout)
    prompt = (extract_spec("WORKER_SPEC_BOUNDED_DELIVERY") + "\n待处理材料：\n" +
              json.dumps({"page": page, "ocr_baseline": text, "ocr_alternatives": candidates,
                          "detected_issues": issues}, ensure_ascii=False))
    raw = call_api(config, prompt, [str(Path(book) / f"ai_convert/page_images/page_{page:03d}.png")])
    return extract_json(raw), config["model"]


def choose_model(result, baseline_text):
    if (not isinstance(result, dict) or not isinstance(result.get("markdown"), str)
            or type(result.get("complete")) is not bool
            or not isinstance(result.get("unresolved"), list)):
        return False, ["invalid_model_output"]
    text = result["markdown"].strip()
    if not text:
        return False, ["empty_model_output"]
    issues = list(result["unresolved"])
    if not result["complete"]:
        issues.append("model_incomplete")
    # Length is only a conservative truncation/expansion signal, not truth.
    if baseline_text:
        ratio = len(normalize(text)) / max(1, len(normalize(baseline_text)))
        if not .85 <= ratio <= 1.35:
            issues.append("model_length_change")
        return not issues, issues
    # An incomplete transcription still provides useful content if OCR is empty.
    return True, issues


def publish(folder):
    records = [read_json(p) for p in sorted((folder / "pages").glob("page_*.json"))]
    output = ["<!-- OCR优先，两轮内交付。质量信息见 report.json；未声明逐字核验完成。 -->\n"]
    for record in records:
        output.append(f"\n<!-- PDF page {record['page']} | source: {record['selected_source']} -->\n")
        output.append(record["selected_text"] or f"[第{record['page']}页暂无可用识别文本，参见原页图像。]")
        if not record["selected_text"] and record.get("image_path"):
            output.append(f"\n![第{record['page']}页原图]({record['image_path']})\n")
    atomic_text(folder / "output.md", "\n".join(output) + "\n")
    report = {"delivery_status": "produced", "quality_status": "unresolved" if any(r["issues"] for r in records) else "automatic_checks_only",
              "round_limit": 2, "pages": [{k: v for k, v in r.items() if k not in {"selected_text", "ocr_candidates", "model_candidate"}} for r in records],
              "output_sha256": file_hash(folder / "output.md")}
    atomic_json(folder / "report.json", report)
    return report


def convert(book, pages, output_dir=None, provider=None, model=None,
            ocr_only=False, preferred=None, timeout=None, model_call=None):
    from worker_call import DEFAULT_PROVIDER, PROVIDERS
    provider = provider or DEFAULT_PROVIDER
    if timeout is None:
        timeout = PROVIDERS.get(provider, {}).get("request_deadline", 120)
    book = Path(book).resolve()
    folder = Path(output_dir).resolve() if output_dir else book / "ai_convert/delivery"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pages").mkdir(exist_ok=True)
    model_call = model_call or request_model
    sources, source_issues = load_sources(book)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = []
        # Persist every OCR page before attempting any model call.
        for page in sorted(set(pages)):
            path = folder / f"pages/page_{page:03d}.json"
            selected, text, candidates, issues = baseline(page, sources, preferred)
            image = book / f"ai_convert/page_images/page_{page:03d}.png"
            image_sha = file_hash(image)
            fingerprint = digest({"book": str(book), "page": page, "sources": candidates,
                                  "image": image_sha, "preferred": preferred})
            old = read_json(path, {})
            if old.get("input_digest") == fingerprint:
                # Re-running/resuming cannot reset an exhausted model budget.
                if old.get("round2_state") == "started":
                    old.update(round2_state="interrupted")
                    old["issues"].append("model_attempt_interrupted")
                    atomic_json(path, old)
                if old.get("rounds_used", 0) < 2 and old.get("issues") and not ocr_only:
                    pending.append(page)
                continue
            if old:
                atomic_json(folder / "history" / f"page_{page:03d}-{old['input_digest']}.json", old)
            record = {"page": page, "input_digest": fingerprint, "rounds_used": 1,
                      "round2_state": "not_needed", "selected_source": selected or "unavailable",
                      "selected_text": text, "ocr_candidates": candidates,
                      "issues": source_issues + issues,
                      "image_path": str(image) if image_sha else None,
                      "image_sha256": image_sha}
            atomic_json(path, record)
            atomic_text(folder / f"ocr/page_{page:03d}.md", text)
            if record["issues"] and not ocr_only:
                pending.append(page)
        publish(folder)
        for page in pending:
            path = folder / f"pages/page_{page:03d}.json"
            record = read_json(path)
            if not record.get("image_sha256"):
                record["round2_state"] = "unavailable_no_image"
                if "page_image_missing" not in record["issues"]:
                    record["issues"].append("page_image_missing")
                atomic_json(path, record)
                continue
            # Consume the round durably BEFORE contacting any service.
            record.update(rounds_used=2, round2_state="started")
            atomic_json(path, record)
            try:
                result, model_name = model_call(book, page, record["selected_text"],
                    record["ocr_candidates"], record["issues"], provider, model, timeout)
                record["model_candidate"] = result
                record["model"] = model_name
                accepted, issues = choose_model(result, record["selected_text"])
                if file_hash(record["image_path"]) != record["image_sha256"]:
                    accepted = False
                    issues.append("image_changed_during_request")
                record["round2_state"] = "selected" if accepted else "ocr_retained"
                record["model_issues"] = issues
                if accepted:
                    record["selected_text"] = result["markdown"].strip()
                    record["selected_source"] = "model"
                    # Record source disagreements even after choosing a result.
                    record["issues"] = record["issues"] + issues + ["model_selected_without_independent_review"]
                else:
                    record["issues"] += issues
            except Exception as exc:
                record.update(round2_state="failed", model_error_type=type(exc).__name__)
                record["issues"].append("model_failed_ocr_retained")
            atomic_json(path, record)
            publish(folder)
        report = publish(folder)
        return folder / "output.md", report


def main():
    from worker_call import parse_pages
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir")
    parser.add_argument("--pages", help="PDF pages, e.g. 12,127,135-136")
    parser.add_argument("--chapter")
    parser.add_argument("--output-dir")
    parser.add_argument("--provider", help="API provider; defaults to worker_call.DEFAULT_PROVIDER")
    parser.add_argument("--model")
    parser.add_argument("--ocr-only", action="store_true")
    parser.add_argument("--ocr-source", choices=SOURCES)
    parser.add_argument("--timeout", type=int, help="Per-request seconds; provider setting or 120")
    args = parser.parse_args()
    if args.timeout is not None and args.timeout <= 0:
        parser.error("timeout must be positive")
    if args.pages:
        pages = parse_pages(args.pages)
    else:
        chapters = read_json(Path(args.book_dir) / "ai_convert/chapters.json", [])
        if args.chapter:
            chapters = [c for c in chapters if str(c.get("id")) == args.chapter]
        pages = set()
        for c in chapters:
            pages.update(range(c["start_page"], c["end_page"] + 1))
            notes = c.get("note_pages")
            if isinstance(notes, list) and len(notes) == 2 and all(isinstance(p, int) for p in notes):
                pages.update(range(notes[0], notes[1] + 1))
    if not pages:
        parser.error("no requested pages; provide --pages or valid chapters.json")
    output, report = convert(args.book_dir, pages, args.output_dir, args.provider, args.model,
                             args.ocr_only, args.ocr_source, args.timeout)
    print(json.dumps({"output": str(output), "pages": len(report["pages"]),
                      "quality_status": report["quality_status"], "round_limit": 2}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
