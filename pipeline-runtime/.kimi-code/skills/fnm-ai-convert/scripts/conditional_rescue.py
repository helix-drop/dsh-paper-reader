"""Opt-in final correction with new source images; never a review loop."""
import json
import re
import shutil
from pathlib import Path

from candidate_workflow import clone_or_copy
from marker_evidence import atomic_json, digest, file_hash, read_json


def input_hashes(book, chapter, page):
    paths = [f"ai_convert/edits/body/page_{page:03d}.json",
             f"ai_convert/edits/notes/chapter_{chapter}.json",
             f"ai_convert/page_images/page_{page:03d}.png",
             "ai_convert/book_analysis.json", "ai_convert/chapters.json"]
    paths += [p.name for p in Path(book).glob("raw_pages*.json")]
    from native_text_evidence import source_version
    return dict({p: file_hash(Path(book) / p) for p in paths}, native_source_version=source_version(book))


def options(book, chapter, jobs, folder, state, errors, ledger):
    result = []
    by_page = {entry["page"]: entry for entry in ledger}
    allowed_pages = {p for _, p in jobs}
    for task, page in jobs:
        budget = state.get("attempts", {}).get(str(page), {})
        if budget.get("used") != 2:
            continue
        # A service failure alone is not a transcription problem. Repeated
        # failed requests and explicit refusal/authentication failures stop.
        history = budget.get("history", [])
        if sum(e.get("state") == "failed" or e.get("request_outcome") == "failed" for e in history) >= 2:
            continue
        if history and history[-1].get("failure_kind") in {"authentication", "refusal"}:
            continue
        regions = by_page.get(page, {}).get("regions", [])
        previous = read_json(Path(folder) / f"attempts/page_{page:03d}_round_2/regional/result.json", {})
        # A keep decision is scoped to the exact version inspected. It settles
        # this OCR discrepancy only; program blockers still apply below.
        kept = {d.get('region_id'): d.get('expected_sha256') for d in previous.get('decisions', [])
                if d.get('status') == 'keep' and d.get('region_id') not in previous.get('unresolved_regions', [])}
        issues = []
        for r in regions:
            if r["status"] == "disagreement" and kept.get(r["id"]) != r["expected_sha256"]:
                issues.append({"kind": "source_disagreement", "region_id": r["id"],
                               "expected_sha256": r["expected_sha256"]})
        for error in errors:
            from bounded_chapter import error_pages
            if "WARNING" not in error[:40] and page in error_pages(error):
                issues.append({"kind": "program_finding", "detail": error})
        for decision in previous.get("decisions", []):
            if decision.get("status") == "uncertain":
                issues.append({"kind": "model_uncertain", "region_id": decision.get("region_id"), "detail": decision.get("basis")})
        if not issues:
            continue
        for issue in issues:
            issue["id"] = digest([page, issue])
        related = {p for p in (page - 1, page + 1) if p in allowed_pages}
        related |= {r["page"] for r in regions if isinstance(r.get("page"), int)}
        supplied = {page}
        # New requests record every supplied source page, including context.
        for event in history:
            supplied.update(event.get("evidence_pages", []))
        candidates = []
        seen = {file_hash(Path(book) / f"ai_convert/page_images/page_{p:03d}.png") for p in supplied}
        for p in sorted((related - supplied) & allowed_pages):
            if state.get("attempts", {}).get(str(p), {}).get("used", 1) >= 3:
                continue
            sha = file_hash(Path(book) / f"ai_convert/page_images/page_{p:03d}.png")
            if sha and sha not in seen:
                candidates.append({"page": p, "sha256": sha})
                seen.add(sha)
        if candidates:
            result.append({"schema_version": 1, "chapter": chapter, "page": page, "task": task,
                "input_hashes": input_hashes(book, chapter, page), "issues": issues,
                "available_evidence": candidates})
    return result


def public_options(offers):
    """Compact model-facing choices; exact input versions remain host-owned."""
    result = []
    for offer in offers:
        result.append({"schema_version": 2, "offer_id": digest(offer)[:12],
            "chapter": offer["chapter"], "page": offer["page"],
            "issues": [{"id": f"I{i+1}", **{k: v for k, v in issue.items()
                       if k not in {"id", "expected_sha256"}}} for i, issue in enumerate(offer["issues"])],
            "evidence_pages": [e["page"] for e in offer["available_evidence"]]})
    return result


def materialize_plan(plan, offers):
    if not isinstance(plan, dict) or plan.get("schema_version") != 2:
        return plan  # legacy plans still undergo the original exact checks
    offer = next((o for o in offers if digest(o)[:12] == plan.get("offer_id")
                  and o["page"] == plan.get("page") and o["chapter"] == plan.get("chapter")), None)
    if offer is None:
        raise ValueError("stale_rescue_offer")
    issues = {f"I{i+1}": issue["id"] for i, issue in enumerate(offer["issues"])}
    evidence = {e["page"]: e for e in offer["available_evidence"]}
    try:
        return dict(plan, schema_version=1, input_hashes=offer["input_hashes"],
                    issue_ids=[issues[i] for i in plan["issue_ids"]],
                    evidence=[evidence[p] for p in plan["evidence_pages"]])
    except (KeyError, TypeError):
        raise ValueError("invalid_rescue_selection")


def validate(plan, offers):
    if (not isinstance(plan, dict) or type(plan.get("schema_version")) is not int or plan["schema_version"] != 1
            or type(plan.get("page")) is not int):
        raise ValueError("invalid_rescue_plan")
    offer = next((o for o in offers if o["page"] == plan.get("page") and o["chapter"] == plan.get("chapter")), None)
    if not offer:
        raise ValueError("no_eligible_unresolved_problem_or_budget")
    if plan.get("input_hashes") != offer["input_hashes"]:
        raise ValueError("stale_rescue_input")
    issues = plan.get("issue_ids")
    if not isinstance(issues, list) or not issues or not all(isinstance(i, str) for i in issues) or not set(issues) <= {i["id"] for i in offer["issues"]}:
        raise ValueError("missing_or_stale_problem")
    evidence = plan.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 2 or any(e not in offer["available_evidence"] for e in evidence):
        raise ValueError("no_new_relevant_source_image")
    if len({e["page"] for e in evidence}) != len(evidence):
        raise ValueError("repeated_evidence")
    if not isinstance(plan.get("reason"), str) or not plan["reason"].strip():
        raise ValueError("missing_repair_objective")
    return offer


def run(book, chapter, jobs, folder, state, plan_path, provider, model, timeout, worker_fn):
    """Called under bounded_chapter's lock, after round-two output exists."""
    from bounded_chapter import chapter_checks, export_result, select_attempt, merge_attempt
    from candidate_workflow import create
    book, folder = Path(book), Path(folder)
    state_path = folder / "state.json"
    recover_selection(book, folder)
    recover_attempt_states(folder, state)
    from marker_evidence import prescan_policy
    if prescan_policy(book) and not state.get("prescan_verified"):
        import subprocess, sys
        scanned = subprocess.run([sys.executable, str(Path(__file__).with_name("marker_prescan.py")),
                                  str(book), "--chapter", chapter, "--refresh"], capture_output=True, text=True)
        state["prescan_verified"] = scanned.returncode == 0
        atomic_json(state_path, state)
    export_result(book, chapter, jobs, folder, state)
    try:
        plan = read_json(plan_path)
        if any(file_hash(Path(state["source"]) / p) != sha for p, sha in state.get("source_hashes", {}).items()):
            raise ValueError("source_changed")
        offers = read_json(folder / "rescue-inputs.json", read_json(folder / "output/rescue_options.json", []))
        plan = materialize_plan(plan, offers)
        offer = validate(plan, offers)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        rejection = {"status": "not_started", "reason": str(exc)}
        state["rescue_last_request"] = rejection
        state.setdefault("rescue_decision", rejection)
        atomic_json(state_path, state)
        return
    page, task = offer["page"], offer["task"]
    budget = state["attempts"][str(page)]
    # Reserve durably before setup/network work. A crash spends the slot;
    # finished remains true, so resuming cannot restart the normal workflow.
    budget["used"] = 3
    evidence_pages = [page] + [e["page"] for e in plan["evidence"]]
    event = {"round": 3, "task": task, "state": "started", "plan_sha256": digest(plan),
             "evidence_pages": evidence_pages, "issue_ids": plan["issue_ids"]}
    budget["history"].append(event)
    context_events = []
    for p in evidence_pages[1:]:
        context_budget = state["attempts"].setdefault(str(p), {"used": 1, "history": []})
        context_budget["used"] += 1
        context_event = {"round": context_budget["used"], "task": "evidence_context", "state": "started",
                         "target_page": page, "evidence_pages": evidence_pages, "plan_sha256": digest(plan)}
        context_budget["history"].append(context_event)
        context_events.append(context_event)
    state["rescue_decision"] = {"status": "started", "page": page}
    state["rescue_last_request"] = dict(state["rescue_decision"])
    atomic_json(state_path, state)
    before = folder / "before-rescue" / f"page_{page:03d}"
    try:
        shutil.copytree(folder / "output", before)
        old_errors = chapter_checks(book, chapter)
        candidate = create(book, chapter, [page], container=folder / f"attempts/page_{page:03d}_round_3")
        resolved_plan = dict(plan, selected_issues=[i for i in offer["issues"] if i["id"] in plan["issue_ids"]])
        atomic_json(candidate / ".rescue.json", resolved_plan)
        atomic_json(candidate.parent / "rescue_plan.json", resolved_plan)
        result = worker_fn(candidate, chapter, task, page, provider, model, min(timeout, 120),
                           "第三轮最终纠正。仅修复计划中的具体问题；附加图像用于补充证据，不转写其他页。" + plan["reason"])
        require_worker_result(result)
        if input_hashes(book, chapter, page) != plan["input_hashes"] or any(
            file_hash(book / f"ai_convert/page_images/page_{e['page']:03d}.png") != e["sha256"] for e in plan["evidence"]):
            raise ValueError("evidence_changed_during_rescue")
        if any(file_hash(Path(state["source"]) / p) != sha for p, sha in state.get("source_hashes", {}).items()):
            raise ValueError("source_changed_during_rescue")
        selected, reason = select_attempt(book, candidate, chapter, task, page, old_errors, chapter_checks(candidate, chapter))
        if selected:
            commit_selection(book, candidate, chapter, page, folder, merge_attempt)
        event.update(state="selected" if selected else "retained_previous", reason=reason, worker_status=result[1],
                     outcome=attempt_outcome(candidate, selected, reason, result[1]))
    except Exception as exc:
        event.update(state="failed", outcome="failed", error_type=type(exc).__name__, failure_kind=failure_kind(exc))
    for context_event in context_events:
        context_event.update(state="context_used", request_outcome=event["state"])
    state["rescue_decision"] = {"status": "finished", "page": page, "result": event["state"]}
    state["rescue_last_request"] = dict(state["rescue_decision"])
    budget["last_failed"] = event["state"] in {"failed", "interrupted"}
    atomic_json(state_path, state)
    export_result(book, chapter, jobs, folder, state)


def recover_attempt_states(folder, state):
    transaction = read_json(Path(folder) / 'selection.json', {})
    attempts = state.get('attempts', {})
    for p, budget in attempts.items():
        for event in budget.get('history', []):
            if event.get('task') == 'evidence_context':
                continue
            if event.get('state') == 'started':
                committed = (transaction.get('status') == 'complete' and transaction.get('page') == int(p)
                             and transaction.get('attempt') == f"page_{int(p):03d}_round_{event['round']}")
                event.update(state='selected' if committed else 'interrupted',
                             outcome='recovered_commit' if committed else 'interrupted')
                budget['last_failed'] = not committed
                if not committed and event.get('round', 0) in (1, 2):
                    budget['used'] = max(0, int(budget.get('used', 1)) - 1)
            if event.get('round') == 3:
                budget['last_failed'] = event['state'] in {'failed', 'interrupted'}
                state['rescue_decision'] = {'status': 'finished', 'page': int(p), 'result': event['state']}
    for budget in attempts.values():
        for event in budget.get('history', []):
            if event.get('task') == 'evidence_context' and event.get('state') == 'started':
                history = attempts.get(str(event.get('target_page')), {}).get('history', [])
                target = next((e for e in history if e.get('round') == 3 and e.get('task') != 'evidence_context'
                               and e.get('plan_sha256') == event.get('plan_sha256')), {})
                event.update(state='context_used', request_outcome=target.get('state', 'interrupted'))


def require_worker_result(result):
    if not isinstance(result, (tuple, list)) or len(result) < 2:
        raise ValueError('invalid_worker_response')
    if result[1] in {'error', 'failed'}:
        raise RuntimeError(str(result[2]) if len(result) > 2 else 'worker_request_failed')


def failure_kind(exc):
    message = str(exc).lower()
    return next((kind for kind, words in (
        ('timeout', ('timeout', 'timed out', 'wall clock', 'deadline')),
        ('authentication', ('401', '403', 'unauthorized', 'authentication')),
        ('refusal', ('refus', 'moderation', 'content_filter')),
        ('invalid_response', ('json', 'invalid_regional_response', 'invalid_worker_response')))
        if any(word in message for word in words)), 'request_or_processing_failure')


def attempt_outcome(candidate, selected, reason, status):
    regional = read_json(Path(candidate).parent / 'regional/result.json', {})
    if not selected and reason != 'no_content_change':
        return 'candidate_rejected'
    if regional.get('outcome'):
        return regional['outcome']
    if selected:
        return 'corrected' if status == 'ok' else 'partially_corrected'
    # Unchanged without an explicit, validated keep is still uncertain.
    return 'kept' if status == 'kept' else 'uncertain'


def recover_selection(book, folder):
    # Resume deliveries made before the common transaction file was introduced.
    for name in ('rescue-selection.json', 'selection.json'):
        transaction = Path(folder) / name
        record = read_json(transaction, {})
        if record.get('status') != 'pending':
            continue
        for rel, existed in record['files'].items():
            target = Path(book) / 'ai_convert' / rel
            if existed:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(record['backup']) / rel, target)
            else:
                target.unlink(missing_ok=True)
        record['status'] = 'rolled_back'
        atomic_json(transaction, record)


def commit_selection(book, candidate, chapter, page, folder, merge):
    recover_selection(book, folder)
    backup = Path(candidate).parent / 'selected-before-merge'
    files = {}
    for rel in (f'edits/body/page_{page:03d}.json', f'edits/notes/chapter_{chapter}.json',
                f'edits/prescan/chapter_{chapter}.json', 'worker_audit.jsonl'):
        source = Path(book) / 'ai_convert' / rel
        files[rel] = source.exists()
        if source.exists():
            target = backup / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            clone_or_copy(source, target)
    transaction = Path(folder) / 'selection.json'
    record = {'status': 'pending', 'backup': str(backup), 'files': files,
              'chapter': chapter, 'page': page, 'attempt': Path(candidate).parent.name}
    atomic_json(transaction, record)
    try:
        merge(book, candidate, chapter, page)
    except Exception:
        recover_selection(book, folder)
        raise
    atomic_json(transaction, dict(record, status='complete'))


def attach_evidence(book, prompt, image_paths):
    """Attach only controller-validated plan images; full Worker spec stays intact."""
    book = Path(book)
    plan = read_json(book / ".rescue.json")
    if not plan:
        return prompt, image_paths
    paths = list(image_paths)
    for evidence in plan["evidence"]:
        path = book / f"ai_convert/page_images/page_{evidence['page']:03d}.png"
        if file_hash(path) != evidence["sha256"]:
            raise ValueError("rescue_evidence_version_changed")
        if str(path) not in paths:
            paths.append(str(path))
    context = {"target_page": plan["page"], "objective": plan["reason"],
               "problems_to_correct": [{k: v for k, v in issue.items() if k not in {"id", "expected_sha256"}} for issue in plan.get("selected_issues", [])],
               "supplemental_pages_in_image_order": [e["page"] for e in plan["evidence"]]}
    return prompt + "\n最终纠正补充材料，图像按主页面、补充页排列。只修复目标页及其相关注释，不重写其他页。\n" + json.dumps(context, ensure_ascii=False), paths
