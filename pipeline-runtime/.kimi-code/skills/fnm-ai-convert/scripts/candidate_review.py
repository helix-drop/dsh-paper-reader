#!/usr/bin/env python3
"""Read-only visual review of candidate text/definitions before adoption.

Reviewing does not adopt files or waive structural/marker conflicts.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from marker_evidence import atomic_json, digest, file_hash, read_json

CHECKS = {"text", "paragraphs", "references", "definitions", "typography"}


def inputs(stage):
    stage = Path(stage).resolve()
    manifest_path = Path(read_json(stage / ".candidate.json")["manifest"])
    manifest = read_json(manifest_path)
    source = Path(manifest["source"])
    original = manifest["baseline_hashes"]
    current = {str(p.relative_to(stage / "ai_convert")): file_hash(p)
               for p in (stage / "ai_convert/edits").rglob("*.json")}
    changed = {p: sha for p, sha in current.items() if original.get(p) != sha}
    pages = set()
    payload = []
    for rel in changed:
        before = read_json(source / "ai_convert" / rel, {})
        after = read_json(stage / "ai_convert" / rel, {})
        if rel.startswith("edits/body/"):
            pages.add(after["book_page"])
            payload.append({"kind": "body", "page": after["book_page"],
                            "original": before, "candidate": after})
        elif rel.startswith("edits/notes/"):
            a = {d["anchor"]: d for d in before.get("definitions", [])}
            b = {d["anchor"]: d for d in after.get("definitions", [])}
            for anchor in sorted(set(a) | set(b)):
                if a.get(anchor) == b.get(anchor):
                    continue
                for d in (a.get(anchor), b.get(anchor)):
                    if d:
                        for field in ("source_page", "continued_on_page"):
                            if isinstance(d.get(field), int):
                                pages.add(d[field])
                payload.append({"kind": "definition", "anchor": anchor,
                                "original": a.get(anchor), "candidate": b.get(anchor)})
        else:
            raise ValueError("candidate changed data outside body/notes")
    # Body JSON intentionally stores references separately from chapter notes.
    # Supply unchanged definitions too, so omission from the diff is not
    # mistaken for deletion from the candidate.
    notes_rel = f"ai_convert/edits/notes/chapter_{manifest['chapter']}.json"
    referenced = set()
    for item in payload:
        if item["kind"] == "body":
            for version in (item["original"], item["candidate"]):
                for paragraph in version.get("paragraphs", []):
                    for marker in paragraph.get("markers", []):
                        if isinstance(marker, dict):
                            referenced.add(marker.get("anchor"))
    def relevant_notes(book):
        return [d for d in read_json(book / notes_rel, {}).get("definitions", [])
                if d.get("anchor") in referenced or d.get("source_page") in pages]
    payload.append({"kind": "notes_context", "original": relevant_notes(source),
                    "candidate": relevant_notes(stage)})
    image_hashes = {str(p): file_hash(stage / f"ai_convert/page_images/page_{p:03d}.png") for p in sorted(pages)}
    return manifest, changed, image_hashes, payload


def current_writer_models(stage):
    models = {}
    audit = Path(stage) / "ai_convert/worker_audit.jsonl"
    for line in audit.read_text().splitlines() if audit.exists() else []:
        e = json.loads(line)
        if e.get("task") in {"body", "notes", "spotcheck", "vision_retry", "bounded_region_repair"}:
            for page in e.get("pages", []):
                if e.get("model"):
                    models[str(page)] = e["model"]
    return models


def valid_review(stage):
    try:
        manifest, changed, images, payload = inputs(stage)
        record = read_json(Path(stage).parent / "content_review.json")
        if not record or not changed:
            return False
        if record.get("candidate_hashes") != changed or record.get("image_hashes") != images:
            return False
        if record.get("baseline_digest") != digest(manifest["baseline_hashes"]):
            return False
        if record.get("context_digest") != digest(payload):
            return False
        if record.get("model") in {m for p, m in current_writer_models(stage).items() if p in images}:
            return False
        verdict = record["verdict"]
        if (set(verdict.get("checks", {})) != CHECKS or
                any(value is not True for value in verdict["checks"].values()) or verdict.get("discrepancies") != []):
            return False
        sha = file_hash(Path(stage).parent / "content_review.json")
        for line in (Path(stage) / "ai_convert/worker_audit.jsonl").read_text().splitlines():
            e = json.loads(line)
            if e.get("task") == "candidate_content_review" and e.get("status") == "ok" and e.get("review_sha256") == sha:
                return True
    except (ValueError, TypeError, KeyError, OSError):
        return False
    return False


def main():
    from worker_call import get_provider_config, call_api, extract_json, extract_spec, write_audit
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("candidate_book")
    ap.add_argument("--provider", choices=["xai", "kimi", "gemini", "openai"], default="kimi")
    ap.add_argument("--model")
    args = ap.parse_args()
    stage = Path(args.candidate_book).resolve()
    manifest, changed, images, payload = inputs(stage)
    if not changed or not images or any(v is None for v in images.values()) or len(images) > 8:
        ap.error("review needs 1–8 existing source images; split larger repairs")
    cfg = get_provider_config(args.provider, args.model)
    if cfg["model"] in {m for p, m in current_writer_models(stage).items() if p in images}:
        ap.error("use a different model from the candidate writer")
    prompt = (extract_spec("WORKER_SPEC_CANDIDATE_REVIEW") + "\n图像按 PDF 页码顺序提供：" +
              ",".join(images) + "\n待核查材料：\n" + json.dumps(payload, ensure_ascii=False))
    try:
        raw = call_api(cfg, prompt, [str(stage / f"ai_convert/page_images/page_{int(p):03d}.png") for p in images])
        verdict = extract_json(raw)
    except Exception as exc:
        write_audit(str(stage), {"task": "candidate_content_review", "chapter": manifest["chapter"],
                                "pages": [int(p) for p in images], "model": cfg["model"],
                                "status": "error", "error_type": type(exc).__name__})
        print(f"candidate review failed ({type(exc).__name__}); content remains pending")
        return 2
    if (not isinstance(verdict, dict) or set(verdict.get("checks", {})) != CHECKS or
            any(type(v) is not bool for v in verdict["checks"].values()) or not isinstance(verdict.get("discrepancies"), list)):
        raise ValueError("malformed candidate review")
    if inputs(stage)[1:] != (changed, images, payload):
        raise ValueError("candidate changed during review")
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "provider": args.provider,
              "model": cfg["model"], "candidate_hashes": changed, "image_hashes": images,
              "baseline_digest": digest(manifest["baseline_hashes"]), "context_digest": digest(payload),
              "prompt_sha256": digest(prompt),
              "verdict": verdict}
    path = stage.parent / "content_review.json"
    if path.exists():
        old = read_json(path)
        atomic_json(stage.parent / "reviews" / f"{digest(old)}.json", old)
    atomic_json(path, record)
    write_audit(str(stage), {"task": "candidate_content_review", "chapter": manifest["chapter"],
                            "pages": [int(p) for p in images], "model": cfg["model"],
                            "review_sha256": file_hash(path), "status": "ok"})
    print(json.dumps(verdict, ensure_ascii=False, indent=2))
    return 0 if valid_review(stage) else 1


if __name__ == "__main__":
    raise SystemExit(main())
