"""One final image-guided repair, with independently checked local groups.

OCR alignment identifies disagreements, never ground truth. No model reviewer
or retry is called here. Unchanged content survives rejected groups verbatim.
"""
import copy
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from bounded_convert import load_sources, ocr_text, atomic_text
from marker_evidence import atomic_json, digest, file_hash, read_json


def normalized(text):
    # Keep digits (including disputed note digits); ignore layout punctuation.
    return "".join(c for c in text.lower() if c.isalnum())


def aligned(text, source):
    needle, hay = normalized(text), normalized(source)
    if len(needle) < 12 or not hay:
        return {"status": "unaligned"}
    positions = [i for i, c in enumerate(source) for _ in normalized(c)]
    matches = [m for m in SequenceMatcher(None, needle, hay, autojunk=False).get_matching_blocks() if m.size >= 4]
    if not matches or sum(m.size for m in matches) / len(needle) < .65:
        return {"status": "unaligned"}
    left = max(0, matches[0].b - matches[0].a)
    last = matches[-1]
    right = min(len(hay), last.b + last.size + len(needle) - last.a - last.size)
    if right <= left or right - left > len(needle) * 1.5:
        return {"status": "unaligned"}
    start, end = positions[left], positions[right - 1] + 1
    snippet = source[start:end]
    similarity = SequenceMatcher(None, needle, normalized(snippet), autojunk=False).ratio()
    return {"status": "agrees" if similarity == 1 else "differs", "similarity": round(similarity, 5),
            "start": start, "end": end, "text": snippet}


def inventory(book, chapter, page, task="body", sources=None):
    book = Path(book)
    sources = load_sources(book)[0] if sources is None else sources
    data = read_json(book / f"ai_convert/edits/body/page_{page:03d}.json", {})
    notes = read_json(book / f"ai_convert/edits/notes/chapter_{chapter}.json", {})
    paragraphs = data.get("paragraphs", []) if task == "body" else []
    refs = set(re.findall(r"\[\^[^\]]+\]", json.dumps(paragraphs, ensure_ascii=False)))
    regions = []
    items = [("paragraph", p.get("pid"), p) for p in paragraphs]
    items += [("definition", d.get("anchor"), d) for d in notes.get("definitions", [])
              if d.get("anchor") in refs or d.get("source_page") == page or d.get("continued_on_page") == page]
    for kind, key, item in items:
        if not key:
            continue
        source_page = page if kind == "paragraph" else item.get("source_page", page)
        evidence, seen = {}, {}
        for name, pages in sources.items():
            text = ocr_text(pages.get(source_page, {}))
            if not text.strip():
                evidence[name] = {"status": "unavailable"}
                continue
            sha = digest(text)
            # A copied generic raw_pages is not a third independent vote.
            if sha in seen:
                evidence[name] = {"status": "same_text_as", "source": seen[sha]}
                continue
            seen[sha] = name
            evidence[name] = dict(aligned(item.get("text", ""), text), source_sha256=sha)
        states = {e["status"] for e in evidence.values()}
        status = "disagreement" if "differs" in states else "aligned_agreement" if "agrees" in states else "insufficient_evidence"
        regions.append({"id": f"{kind}:{key}", "kind": kind, "key": key, "page": source_page,
                        "expected_sha256": digest(item), "current": item, "ocr": evidence, "status": status})
    return {"page": page, "chapter": chapter, "regions": regions}


def blocker_counts(errors):
    # Hashes are instance IDs, not types of failure; retain multiplicity so an
    # extra same-kind failure is still a regression.
    return Counter(re.sub(r"\([a-f0-9]{24}\)", "(conflict)", e) for e in errors if "WARNING" not in e[:40])


def marker_blockers(book, chapter):
    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()
                    if k not in {"conflict_id", "candidate_id", "occurrence_id", "offset", "matched"}}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value
    result = Counter()
    report = read_json(Path(book) / f"ai_convert/marker_review/chapter_{chapter}.json", {})
    for c in report.get("conflicts", []):
        detail = c.get("detail", {})
        if c.get("kind") == "visual_reference_mismatch":
            for kind in ("missing", "extra"):
                for item in detail.get(kind, []):
                    result[digest([c["page"], c["kind"], kind, clean(item)])] += 1
        else:
            result[digest([c.get("page"), c.get("kind"), clean(detail)])] += 1
    return result


def apply_operations(body, notes, operations, regions, page, other_refs, image_pages=None):
    body, notes = copy.deepcopy(body), copy.deepcopy(notes)
    used = set()
    for op in operations:
        rid = op.get("region_id")
        region = regions.get(rid)
        if not region or rid in used:
            raise ValueError("unknown_or_repeated_region")
        used.add(rid)
        kind = region["kind"]
        collection = body.get("paragraphs", []) if kind == "paragraph" else notes.get("definitions", [])
        key = "pid" if kind == "paragraph" else "anchor"
        matches = [i for i, item in enumerate(collection) if item.get(key) == region["key"]]
        if len(matches) != 1:
            raise ValueError("ambiguous_region")
        index = matches[0]
        old = collection[index]
        if digest(old) != region["expected_sha256"]:
            raise ValueError("stale_region")
        action = op.get("action")
        if action == "replace":
            new = copy.deepcopy(op.get("value"))
            if not isinstance(new, dict) or new.get(key) != old.get(key) or not isinstance(new.get("text"), str) or not new["text"].strip():
                raise ValueError("invalid_replacement")
            if kind == "paragraph" and isinstance(new.get("markers"), list):
                valid_kinds = {"endnote_num", "page_footnote_num", "editor_symbol"}
                old_by_anchor = {m.get("anchor"): m.get("kind") for m in (old.get("markers") or [])
                                 if isinstance(m, dict) and m.get("kind") in valid_kinds}
                def_by_anchor = {d.get("anchor"): d.get("kind")
                                 for d in list(notes.get("definitions") or []) + list(body.get("notes_definitions") or [])
                                 if isinstance(d, dict) and d.get("kind") in valid_kinds}
                old_kinds = {k for k in old_by_anchor.values() if k in valid_kinds}
                for m in new["markers"]:
                    if isinstance(m, dict) and not m.get("kind"):
                        anc = str(m.get("anchor") or "")
                        glyph = str(m.get("raw_glyph") or "")
                        inferred = old_by_anchor.get(anc) or def_by_anchor.get(anc)
                        if not inferred and len(old_kinds) == 1:
                            inferred = next(iter(old_kinds))
                        if not inferred:
                            if re.search(r"[*†‡§¶‖◆]", glyph) or re.fullmatch(r"\[\^(?:p\d+_)?[*†‡§¶‖◆]+\]", anc):
                                inferred = "editor_symbol"
                            elif re.fullmatch(r"\[\^p\d+_\d+[a-z]?\]", anc):
                                inferred = "page_footnote_num"
                            else:
                                inferred = "endnote_num"
                        m["kind"] = inferred
            if kind == "definition" and region["page"] not in (image_pages or {page}):
                raise ValueError("definition_image_not_in_request")
            collection[index] = new
        elif action == "delete_duplicate" and kind == "definition":
            keep = [d for d in collection if d.get("anchor") == op.get("keep_anchor") and d.get("anchor") != old.get("anchor")]
            if len(keep) != 1 or {k: v for k, v in old.items() if k != "anchor"} != {k: v for k, v in keep[0].items() if k != "anchor"}:
                raise ValueError("not_exact_duplicate")
            collection.pop(index)
        else:
            raise ValueError("unsupported_operation")
    # Evaluate deletion references after the complete atomic group, independent
    # of operation order. Unique definitions can never be deleted here.
    live_refs = other_refs | set(re.findall(r"\[\^[^\]]+\]", json.dumps(body.get("paragraphs", []), ensure_ascii=False)))
    for op in operations:
        if op.get("action") == "delete_duplicate" and regions[op["region_id"]]["key"] in live_refs:
            raise ValueError("duplicate_still_referenced")
    return body, notes


def repair(book, chapter, task, page, provider, model, timeout, errors, model_call=None):
    from bounded_chapter import chapter_checks, independent_vision_page, authorized_fallback_page
    from worker_call import get_provider_config, call_api, extract_json, extract_spec, write_audit
    book = Path(book)
    folder = book.parent / "regional"
    folder.mkdir(exist_ok=True)
    evidence = inventory(book, chapter, page, task)
    atomic_json(folder / "evidence.json", evidence)
    body_path = book / f"ai_convert/edits/body/page_{page:03d}.json"
    notes_path = book / f"ai_convert/edits/notes/chapter_{chapter}.json"
    image = book / f"ai_convert/page_images/page_{page:03d}.png"
    snapshot = {str(p): file_hash(p) for p in (body_path, notes_path, image)}
    parent_verified = independent_vision_page(book, page) or authorized_fallback_page(book, page)
    if task == 'body' and not parent_verified:
        raise ValueError('regional_repair_requires_verified_initial_input')
    if not errors and not any(r['status'] == 'disagreement' for r in evidence['regions']):
        raise ValueError('regional_repair_requires_a_recorded_finding')
    native_manifest = book / '.native-source.json'
    snapshot[str(native_manifest)] = file_hash(native_manifest)
    from native_text_evidence import binding
    native_path = binding(book).get('path')
    if native_path:
        snapshot[native_path] = file_hash(native_path)
    if not snapshot[str(image)]:
        raise ValueError("page_image_missing")
    cfg = dict(get_provider_config(provider, model))
    cfg.update(bounded_attempt=True, bounded_workflow=True, request_timeout=timeout, request_deadline=timeout)
    cfg["_trace_directory"] = str(book / "ai_convert/requests")
    cfg['input_policy'] = 'image_checked_repair_v1'
    # Transport identifiers are local to this immutable request. Hashes remain
    # exclusively in the host snapshot and evidence record.
    aliases = {f"R{i+1:03d}": r["id"] for i, r in enumerate(evidence["regions"])}
    wire = copy.deepcopy(evidence)
    for short, region in zip(aliases, wire["regions"]):
        region["id"] = short
        region.pop("expected_sha256", None)
        for item in region["ocr"].values():
            item.pop("source_sha256", None)
    metadata = {k: v for k, v in read_json(body_path, {}).items()
                if k not in {"paragraphs", "paragraph_summary", "notes"}}
    prompt = extract_spec("WORKER_SPEC_REGIONAL_REPAIR") + "\n" + json.dumps({
        "evidence": wire, "program_findings": errors, "page_metadata": metadata,
        "book_analysis": read_json(book / "ai_convert/book_analysis.json", {})}, ensure_ascii=False)
    from conditional_rescue import attach_evidence
    prompt, image_paths = attach_evidence(book, prompt, [str(image)])
    snapshot.update({p: file_hash(p) for p in image_paths})
    image_pages = {page} | {e["page"] for e in read_json(book / ".rescue.json", {}).get("evidence", [])}
    atomic_json(folder / "request.json", {"prompt": prompt, "model": cfg["model"], "inputs": snapshot})
    raw = (model_call or call_api)(cfg, prompt, image_paths)
    atomic_text(folder / "response.txt", raw)
    response = extract_json(raw)
    if not isinstance(response, dict) or not isinstance(response.get("groups"), list) or not isinstance(response.get("decisions"), list):
        raise ValueError("invalid_regional_response")
    if any(file_hash(p) != sha for p, sha in snapshot.items()):
        raise ValueError("input_changed_during_request")
    for group in response["groups"]:
        if isinstance(group, dict):
            for op in group.get("operations", []):
                if isinstance(op, dict):
                    op["region_id"] = aliases.get(op.get("region_id"), op.get("region_id"))
    for decision in response["decisions"]:
        if isinstance(decision, dict):
            decision["region_id"] = aliases.get(decision.get("region_id"), decision.get("region_id"))
    regions = {r["id"]: r for r in evidence["regions"]}
    other_refs = set()
    for p in (book / "ai_convert/edits/body").glob("page_*.json"):
        if p != body_path:
            other_refs.update(re.findall(r"\[\^[^\]]+\]", json.dumps(read_json(p, {}), ensure_ascii=False)))
    results = []
    for index, group in enumerate(response["groups"]):
        new_findings = []
        native_checks = []
        paths = (body_path, notes_path, book / "ai_convert/worker_audit.jsonl",
                 book / f"ai_convert/edits/prescan/chapter_{chapter}.json")
        backup = {p: p.read_bytes() if p.exists() else None for p in paths}
        old_errors = chapter_checks(book, chapter)
        old_markers = marker_blockers(book, chapter)
        try:
            if (not isinstance(group, dict) or not isinstance(group.get("operations"), list) or not group["operations"]
                    or not isinstance(group.get("basis"), str) or not group["basis"].strip()):
                raise ValueError("invalid_group")
            old_body, old_notes = read_json(body_path, {}), read_json(notes_path, {})
            body, notes = apply_operations(old_body, old_notes, group["operations"], regions, page, other_refs, image_pages)
            from native_text_evidence import check_changes
            native_checks = check_changes(book, page, old_body, body, old_notes, notes)
            if any(c['status'] == 'contradiction' for c in native_checks):
                raise ValueError('native_text_contradiction')
            if body == old_body and notes == old_notes:
                raise ValueError("no_content_change")
            if body != old_body:
                atomic_json(body_path, body)
            if notes != old_notes:
                atomic_json(notes_path, notes)
                # Refresh fallible OCR hints against the newly selected note
                # set; this is deterministic and cannot spend another round.
                from marker_evidence import prescan_policy
                if prescan_policy(book):
                    import subprocess, sys
                    result = subprocess.run([sys.executable, str(Path(__file__).with_name("marker_prescan.py")),
                        str(book), "--chapter", chapter, "--refresh"], capture_output=True, text=True)
                    if result.returncode:
                        raise ValueError("prescan_refresh_failed")
            audit_row = {"task": "bounded_region_repair", "chapter": chapter, "pages": [page],
                "input_policy": 'image_checked_repair_v1', "parent_input_verified": parent_verified,
                "parent_body_sha256": snapshot[str(body_path)],
                "status": "repaired", "model": cfg["model"], "provider": provider,
                "body_files": [str(body_path)] if body_path.exists() else [], "notes_replaced": notes != old_notes,
                "prompt_sha256": digest(prompt), "response_sha256": digest(raw), "image_sha256": snapshot[str(image)],
                "regions": [op["region_id"] for op in group["operations"]]}
            if notes != old_notes:
                audit_row["notes_sha256"] = file_hash(notes_path)
            write_audit(str(book), audit_row)
            new_errors = chapter_checks(book, chapter)
            new_findings = list((blocker_counts(new_errors) - blocker_counts(old_errors)).elements())
            if new_findings or marker_blockers(book, chapter) - old_markers:
                if not new_findings:
                    new_findings = ["new_marker_evidence_conflict"]
                raise ValueError("new_check_failure")
            length_warnings = [op["region_id"] for op in group["operations"]
                if op.get("action") == "replace" and not .85 <=
                len(normalized(op["value"]["text"])) / max(1, len(normalized(regions[op["region_id"]]["current"].get("text", "")))) <= 1.35]
            results.append({"group": index, "status": "selected", "length_warnings": length_warnings, "native_checks": native_checks, "regions": [op["region_id"] for op in group["operations"]]})
        except Exception as exc:
            for p, content in backup.items():
                if content is None:
                    p.unlink(missing_ok=True)
                else:
                    p.write_bytes(content)
            chapter_checks(book, chapter)
            results.append({"group": index, "status": "retained_previous", "reason": str(exc), "new_findings": new_findings, "native_checks": native_checks})
    decisions = [dict(d) for d in response["decisions"] if isinstance(d, dict) and d.get("region_id") in regions
                 and d.get("status") in {"keep", "uncertain"} and isinstance(d.get("basis"), str) and d["basis"].strip()]
    decision_counts = Counter(d["region_id"] for d in decisions)
    for decision in decisions:
        decision["expected_sha256"] = regions[decision["region_id"]]["expected_sha256"]
        if decision_counts[decision["region_id"]] > 1 or regions[decision["region_id"]]["page"] not in image_pages:
            decision["status"] = "uncertain"
            decision["validation_note"] = "Conflicting decisions or the required definition image is absent."
    selected_regions = {rid for result in results if result["status"] == "selected" for rid in result["regions"]}
    kept_regions = {d["region_id"] for d in decisions if d["status"] == "keep"}
    uncertain_regions = {d["region_id"] for d in decisions if d["status"] == "uncertain"}
    report = {"page": page, "groups": results, "decisions": decisions,
              "unresolved_regions": [r["id"] for r in evidence["regions"]
                                     if r["id"] in uncertain_regions or (r["status"] == "disagreement" and r.get("page") in image_pages and r["id"] not in selected_regions | kept_regions)],
              "notice": "Model decisions are evidence, not independent verification; deterministic gates remain in force."}
    if any(r['status'] == 'selected' for r in results):
        outcome = 'corrected' if not report['unresolved_regions'] else 'partially_corrected'
    elif results:
        outcome = 'candidate_rejected'
    elif not report['unresolved_regions'] and decisions:
        outcome = 'kept'
    else:
        outcome = 'uncertain'
    report['outcome'] = outcome
    atomic_json(folder / "result.json", report)
    return [str(body_path)], ('ok' if outcome == 'corrected' else 'kept' if outcome == 'kept' else 'review_pending')
