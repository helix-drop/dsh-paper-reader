"""Stage repairs and adopt validated versions without overwriting good pages.

Marker/metadata-only changes use structural and image-reference checks. Text or
definition changes additionally need independent content review. A pending
chapter gate is never waived here.
"""
import ctypes
import fcntl
import json
import os
import re
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from marker_evidence import atomic_json, file_hash, read_json, review_chapter

_CLONEFILE = None
if sys.platform == "darwin":
    try:
        _LIBC = ctypes.CDLL("libSystem.B.dylib")
        _LIBC.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        _LIBC.clonefile.restype = ctypes.c_int
        _CLONEFILE = _LIBC.clonefile
    except Exception:
        _CLONEFILE = None


def clone_or_copy(src_path, dst_path):
    """Use APFS CoW clonefile on macOS to avoid O(N^2) disk bloat; fall back to copy2."""
    src_s = os.fspath(src_path)
    dst_s = os.fspath(dst_path)
    if _CLONEFILE is not None:
        real_src = os.path.realpath(src_s)
        if os.path.isfile(real_src):
            try:
                Path(dst_s).unlink(missing_ok=True)
                if _CLONEFILE(os.fsencode(real_src), os.fsencode(dst_s), 0) == 0:
                    return dst_s
            except OSError:
                pass
    return shutil.copy2(src_s, dst_s)


def chapter_blocks(book, chapter):
    from verify_page_json import verify_chapter
    errors, _ = verify_chapter(str(book), chapter)
    return {e.replace(str(book), "<book>") for e in errors if "WARNING" not in e[:40]}


def create(book_dir, chapter_id, pages, container=None):
    source = Path(book_dir).resolve()
    container = Path(container) if container else source / "ai_convert/candidates" / uuid.uuid4().hex
    stage = container / "book"
    stage.mkdir(parents=True)
    for p in source.glob("raw_pages*.json"):
        (stage / p.name).symlink_to(p.resolve())
    if (source / "source.pdf").exists() and not (stage / "source.pdf").exists():
        (stage / "source.pdf").symlink_to((source / "source.pdf").resolve())
    from native_text_evidence import bind_source
    bind_source(source, stage)
    src, dst = source / "ai_convert", stage / "ai_convert"
    dst.mkdir()
    for name in ("chapters.json", "book_analysis.json", "worker_audit.jsonl", "toc.json", "provenance_baseline.json", "ocr-policy.json"):
        if (src / name).is_file():
            clone_or_copy(src / name, dst / name)
    for name in ("edits", "marker_review"):
        if (src / name).is_dir():
            shutil.copytree(src / name, dst / name, copy_function=clone_or_copy)
    if (src / "page_images").exists():
        (dst / "page_images").symlink_to((src / "page_images").resolve(), target_is_directory=True)
    hashes = {str(p.relative_to(src)): file_hash(p) for p in (src / "edits").rglob("*.json")}
    is_attempt = container is not None and "attempts" in container.parts
    manifest = {"source": str(source), "chapter": chapter_id, "pages": pages,
                "baseline_hashes": hashes, "baseline_blocks": [] if is_attempt else sorted(chapter_blocks(stage, chapter_id)),
                "status": "pending"}
    atomic_json(container / "manifest.json", manifest)
    atomic_json(stage / ".candidate.json", {"manifest": str(container / "manifest.json")})
    return stage


def marker_only(old, new):
    # Preserve all non-anchor text, order, formatting, and paragraph kind.
    def paragraphs(data):
        return [(p.get("kind"), re.sub(r"\[\^[^\]]+\]", "", p.get("text", "")))
                for p in data.get("paragraphs", [])]
    return paragraphs(old) == paragraphs(new)


def adopt(stage):
    stage = Path(stage).resolve()
    mf = Path(read_json(stage / ".candidate.json")["manifest"])
    manifest = read_json(mf)
    source = Path(manifest["source"])
    from native_text_evidence import bind_source
    bind_source(source, stage)
    src, dst = source / "ai_convert", stage / "ai_convert"
    chapter, pages = manifest["chapter"], manifest["pages"]
    lock_path = src / ".candidate-adoption.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        allowed = {f"edits/body/page_{p:03d}.json" for p in pages} | {f"edits/notes/chapter_{chapter}.json"}
        current = {str(p.relative_to(dst)): file_hash(p) for p in (dst / "edits").rglob("*.json")}
        changed = {p for p in set(current) | set(manifest["baseline_hashes"])
                   if current.get(p) != manifest["baseline_hashes"].get(p)}
        from candidate_review import valid_review
        content_reviewed = valid_review(stage)
        reasons = []
        actual_source = {str(p.relative_to(src)): file_hash(p) for p in (src / "edits").rglob("*.json")}
        if actual_source != manifest["baseline_hashes"]:
            reasons.append("source changed while candidate was running")
        audit_hashes, note_sha = {}, None
        for line in (dst / "worker_audit.jsonl").read_text().splitlines():
            event = json.loads(line)
            if event.get("status") not in ("ok", "repaired"):
                continue
            audit_hashes.update(event.get("body_hashes", {}))
            if str(event.get("chapter")) == str(chapter) and event.get("notes_sha256"):
                note_sha = event["notes_sha256"]
        for rel in changed:
            if rel.startswith("edits/body/") and audit_hashes.get(Path(rel).name) != current.get(rel):
                reasons.append(f"{rel}: current candidate has no matching writer hash")
            if rel.startswith("edits/notes/") and note_sha != current.get(rel):
                reasons.append(f"{rel}: current notes have no matching writer hash")
        if changed - allowed:
            reasons.append("candidate changed files outside dispatched pages/notes")
        for rel, sha in manifest["baseline_hashes"].items():
            if file_hash(src / rel) != sha:
                reasons.append("source changed while candidate was running")
                break
        for p in pages:
            rel = f"edits/body/page_{p:03d}.json"
            if rel in changed and not content_reviewed and (src / rel).exists() and not marker_only(read_json(src / rel), read_json(dst / rel)):
                reasons.append(f"page {p}: non-marker text or paragraph structure changed; preserve for review")
        errors = chapter_blocks(stage, chapter)
        new_errors = errors - set(manifest["baseline_blocks"])
        reasons.extend(sorted(new_errors))
        report = review_chapter(stage, chapter)
        for pg in pages:
            rel = f"edits/body/page_{pg:03d}.json"
            if rel in changed:
                old, new = read_json(src / rel, {}), read_json(dst / rel, {})
                from marker_evidence import occurrences
                signature = lambda d: [(o["anchor"], o["offset"], o["printed_label"]) for o in occurrences(d)]
                if signature(old) != signature(new) and pg not in report["visually_confirmed_pages"]:
                    reasons.append(f"page {pg}: changed references require independent image confirmation")
        note_rel = f"edits/notes/chapter_{chapter}.json"
        if note_rel in changed:
            old_defs = read_json(src / note_rel, {}).get("definitions", [])
            new_defs = read_json(dst / note_rel, {}).get("definitions", [])
            old_text = {d["anchor"]: (d.get("text"), d.get("source_page")) for d in old_defs}
            new_text = {d["anchor"]: (d.get("text"), d.get("source_page")) for d in new_defs}
            if old_text != new_text and not content_reviewed:
                reasons.append("note definitions changed; retain candidate for source-page verification")
        for c in report["conflicts"]:
            if c["page"] in pages:
                reasons.append(f"page {c['page']}: unresolved {c['kind']}")
        from gate_check import check_body_provenance
        chapters = read_json(dst / "chapters.json")
        reasons.extend(e for e in check_body_provenance(str(stage), chapters, only_ids={chapter})
                       if "BLOCKED" in e)
        if reasons:
            manifest.update(status="pending", reasons=sorted(set(reasons)))
            atomic_json(mf, manifest)
            return False, manifest
        # Promote candidate-local image evidence together with its accepted
        # content. Otherwise the source book could not reproduce this verdict.
        evidence_files = set()
        evidence_events = []
        from marker_evidence import load_observation
        for pg in pages:
            if pg not in report["visually_confirmed_pages"]:
                continue
            observation = load_observation(stage, pg)
            if observation is None:
                continue
            rel = f"marker_review/observations/page_{pg:03d}.json"
            index = read_json(dst / rel)
            record_rel = f"marker_review/observations/{index['record']}"
            if file_hash(src / rel) == file_hash(dst / rel):
                # The observation may already exist in the formal book.
                try:
                    if load_observation(source, pg) is not None:
                        continue
                except (ValueError, KeyError, TypeError, OSError):
                    pass
            evidence_files.update((rel, record_rel))
            evidence_events.append({"task": "marker_observation", "chapter": chapter,
                                    "pages": [pg], "model": observation["model"],
                                    "observation_file": str(src / record_rel),
                                    "observation_sha256": index["sha256"], "status": "ok",
                                    "promoted_from_candidate": str(mf)})
        commit_files = changed | evidence_files
        # Notes and pages form one transaction. The gate refuses any pending
        # journal; failed writes roll back from this immutable before-copy.
        backup = mf.parent / "before"
        backup.mkdir(exist_ok=True)
        for rel in commit_files:
            if (src / rel).exists():
                dest = backup / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, dest)
        journal = src / "candidate_commit.json"
        atomic_json(journal, {"status": "pending", "candidate": str(mf), "files": sorted(commit_files)})
        try:
            for rel in commit_files:
                if (dst / rel).is_file():
                    atomic_json(src / rel, read_json(dst / rel))
                else:
                    (src / rel).unlink(missing_ok=True)
            from worker_call import write_audit
            for event in evidence_events:
                write_audit(str(source), event)
            write_audit(str(source), {"timestamp": datetime.now(timezone.utc).isoformat(),
                        "task": "candidate_accept", "chapter": chapter, "pages": pages,
                        "candidate": str(mf), "status": "ok",
                        "body_files": [str(src / rel) for rel in changed if rel.startswith("edits/body/")],
                        "notes_replaced": int(f"edits/notes/chapter_{chapter}.json" in changed),
                        "before_hashes": {p: manifest["baseline_hashes"].get(p) for p in changed}})
            atomic_json(journal, {"status": "complete", "candidate": str(mf)})
        except Exception:
            for rel in commit_files:
                if (backup / rel).exists():
                    shutil.copy2(backup / rel, src / rel)
                else:
                    (src / rel).unlink(missing_ok=True)
            atomic_json(journal, {"status": "rolled_back", "candidate": str(mf)})
            raise
        manifest.update(status="accepted", files=sorted(changed))
        atomic_json(mf, manifest)
        return True, manifest


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("candidate_book")
    args = ap.parse_args()
    accepted, manifest = adopt(args.candidate_book)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    raise SystemExit(0 if accepted else 1)
