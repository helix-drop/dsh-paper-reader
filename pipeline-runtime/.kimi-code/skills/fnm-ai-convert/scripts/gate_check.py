#!/usr/bin/env python3
"""Phase gate check — 每个 phase 开始前必须运行，不通过不允许继续。

Usage:
    python gate_check.py <book_dir> --phase <0|1|2|3|3c|4>
    python gate_check.py <book_dir> --phase 3 --chapter 001

Exit code 0 = PASS, 1 = BLOCKED (print blocking reasons to stderr).

Architecture: Vision-first with OCR fallback.
  Phase 0: Setup (OCR + TOC + images)
  Phase 1: Book Analysis
  Phase 2: Chapter Segmentation
  Phase 3: Per-Chapter Transcription (vision direct / OCR fallback)
  Phase 4: Verify + Export
"""

import argparse
import json
import os
import re
import subprocess
import sys
import glob


# Audit task types that legitimately produce/overwrite body page JSON.
from marker_evidence import file_hash, read_json

BODY_PROVENANCE_TASKS = {"candidate_accept", "body", "ocr_rebuild", "spotcheck", "vision_retry", "bounded_region_repair", "textlayer_extract", "resymbol"}


def check_file_exists(path, name):
    if not os.path.isfile(path):
        return f"BLOCKED: {name} 不存在 → {path}"
    if os.path.getsize(path) < 10:
        return f"BLOCKED: {name} 为空 → {path}"
    return None


def _count_pages_json(path):
    """Return (page_count, error). page_count = len(pages array)."""
    data, err = load_json(path)
    if err:
        return None, err
    pages = data.get("pages", []) if isinstance(data, dict) else data
    if not isinstance(pages, list):
        return None, f"BLOCKED: {path} pages 不是数组"
    return len(pages), None


def _pdf_page_count(pdf_path):
    """Count PDF pages via pdfinfo (poppler), fallback pypdfium2, else None."""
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
    return None


def _find_pdf(book_dir):
    """Find the single .pdf in book_dir (excluding ai_convert/)."""
    candidates = [f for f in glob.glob(os.path.join(book_dir, "*.pdf"))]
    return candidates[0] if candidates else None


def check_triparty_page_count(book_dir):
    """三方页数一致性: PDF 页数 == Paddle bookPage 数 == MineRU bookPage 数。

    这是 OCR 交叉验证的根基——任一引擎 chunk 异常导致 bookPage 错位，
    会让"双引擎互校"变成"双引擎互错"且无告警。不一致 → BLOCKED。
    """
    errors = []
    paddle_path = os.path.join(book_dir, "raw_pages_paddle.json")
    mineru_path = os.path.join(book_dir, "raw_pages_mineru.json")

    for p, name in [(paddle_path, "raw_pages_paddle.json"), (mineru_path, "raw_pages_mineru.json")]:
        e = check_file_exists(p, name)
        if e:
            errors.append(e)

    if errors:
        return errors  # 文件缺失已是 BLOCKED，不再比对

    paddle_n, e = _count_pages_json(paddle_path)
    if e:
        errors.append(e)
    mineru_n, e = _count_pages_json(mineru_path)
    if e:
        errors.append(e)

    pdf_path = _find_pdf(book_dir)
    pdf_n = _pdf_page_count(pdf_path) if pdf_path else None

    if paddle_n is not None and mineru_n is not None and paddle_n != mineru_n:
        errors.append(f"BLOCKED: OCR 页数不一致 — Paddle={paddle_n} vs MineRU={mineru_n}，"
                      f"双引擎 bookPage 错位将导致交叉验证失效")

    if pdf_n is not None:
        if paddle_n is not None and paddle_n != pdf_n:
            errors.append(f"BLOCKED: Paddle 页数({paddle_n}) ≠ PDF 页数({pdf_n})，chunk 合并可能错位")
        if mineru_n is not None and mineru_n != pdf_n:
            errors.append(f"BLOCKED: MineRU 页数({mineru_n}) ≠ PDF 页数({pdf_n})，chunk 合并可能错位")
    elif pdf_path is None:
        errors.append("WARNING: book_dir 未找到 .pdf，跳过 PDF 页数比对（仅比对双 OCR）")

    return errors


def check_dir_nonempty(path, name, pattern="*"):
    if not os.path.isdir(path):
        return f"BLOCKED: {name} 目录不存在 → {path}"
    files = glob.glob(os.path.join(path, pattern))
    if not files:
        return f"BLOCKED: {name} 目录为空 → {path}"
    return None


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f), None
    except Exception as e:
        return None, f"BLOCKED: {path} 无法解析 → {e}"


def load_audited_body_pages(book_dir):
    """Return the set of page numbers with a body-provenance audit record.

    Reads ai_convert/worker_audit.jsonl and collects pages from entries whose
    task can legitimately write a body page JSON (worker_call body batches,
    OCR rebuild, spotcheck, vision retry). Returns None if the audit file
    does not exist.
    """
    path = os.path.join(book_dir, "ai_convert", "worker_audit.jsonl")
    if not os.path.isfile(path):
        return None
    pages = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("task") not in BODY_PROVENANCE_TASKS:
                continue
            if e.get("status") not in (None, "ok", "repaired"):
                continue
            for p in e.get("pages", []):
                try:
                    pages.add(int(p))
                except (TypeError, ValueError):
                    pass
    return pages


def load_provenance_baseline(book_dir):
    """经人工确认的遗留章清单(审计机制之前处理的章)。

    格式: {"chapters": {"001": "<确认理由>"}, "approved_by": ..., "date": ...}
    该文件只能由人工授权写入(harness_guard 对编排者只读)。
    """
    path = os.path.join(book_dir, "ai_convert", "provenance_baseline.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("chapters", {})
    except Exception:
        return {}


def replay_audit_row(entry, latest, latest_notes, book_dir, seen_notes=None):
    """Advance the accepted hashes for one audit row.

    adopted_page_definitions is intentionally outside BODY_PROVENANCE_TASKS
    and is not a notes task. Those two names replace a notes hash with no
    check of the definition bytes.
    """
    if entry.get("task") in BODY_PROVENANCE_TASKS and entry.get("status") in (None, "ok", "repaired"):
        latest.update(entry.get("body_hashes") or {})
    if entry.get("input_policy") == "deterministic_summary_v1":
        from summary_normalization import valid_receipt
        for name, sha in (entry.get("body_hashes") or {}).items():
            if valid_receipt(entry, {latest.get(name)}, name):
                latest[name] = sha
    if (entry.get("task") in BODY_PROVENANCE_TASKS | {"notes"}
            and entry.get("status") in ("ok", "repaired") and entry.get("notes_sha256")):
        cid = str(entry.get("chapter"))
        latest_notes[cid] = entry["notes_sha256"]
        if seen_notes is not None:
            seen_notes.setdefault(cid, set()).add(entry["notes_sha256"])
    if entry.get("input_policy") == "source_checked_blank_v1":
        from issue_annotations import valid_blank_receipt
        for name, sha in (entry.get("body_hashes") or {}).items():
            if valid_blank_receipt(entry, {latest.get(name)}, book_dir, name): latest[name] = sha
    if entry.get("task") == "source_checked_note_continuation":
        from note_continuation import valid_receipt
        cid = str(entry.get("chapter"))
        body_parent_ok = all(latest.get(name) == entry.get('parent_body_sha256') for name in entry.get('body_hashes', {}))
        if body_parent_ok and valid_receipt(entry, latest_notes.get(cid), book_dir):
            latest_notes[cid] = entry["notes_sha256"]
            if seen_notes is not None:
                seen_notes.setdefault(cid, set()).add(entry["notes_sha256"])
            latest.update(entry.get('body_hashes') or {})
    if entry.get("task") == "source_checked_edit":
        from source_checked_edit import valid_receipt
        cid = str(entry.get("chapter"))
        body_parent_ok = all(latest.get(name) == entry.get('parent_body_sha256') for name in entry.get('body_hashes', {}))
        if body_parent_ok and valid_receipt(entry, latest_notes.get(cid), latest, book_dir):
            if entry.get("notes_sha256"):
                latest_notes[cid] = entry["notes_sha256"]
                if seen_notes is not None:
                    seen_notes.setdefault(cid, set()).add(entry["notes_sha256"])
            latest.update(entry.get('body_hashes') or {})
    if entry.get("task") == "adopted_page_definitions":
        from note_adoption import valid_receipt
        cid = str(entry.get("chapter"))
        if valid_receipt(entry, latest_notes.get(cid), book_dir, latest):
            latest_notes[cid] = entry["notes_sha256"]
            if seen_notes is not None:
                seen_notes.setdefault(cid, set()).add(entry["notes_sha256"])
    if entry.get("task") == "merged_notes_attempts":
        from note_adoption import valid_merge_receipt
        cid = str(entry.get("chapter"))
        allowed_shas = set(seen_notes.get(cid, set())) if seen_notes is not None else set()
        if latest_notes.get(cid):
            allowed_shas.add(latest_notes[cid])
        if valid_merge_receipt(entry, latest_notes.get(cid), book_dir, allowed_shas):
            latest_notes[cid] = entry["notes_sha256"]
            if seen_notes is not None:
                seen_notes.setdefault(cid, set()).add(entry["notes_sha256"])


_ACCEPTED_HASHES_CACHE = {}


def accepted_hashes(book_dir):
    """Return (body_hashes, notes_hashes) accepted by the provenance replay."""
    audit_path = os.path.join(book_dir, "ai_convert", "worker_audit.jsonl")
    try:
        st = os.stat(audit_path)
    except OSError:
        return {}, {}
    key = (os.path.abspath(audit_path), st.st_mtime_ns, st.st_size)
    cached = _ACCEPTED_HASHES_CACHE.get(key)
    if cached is not None:
        return dict(cached[0]), dict(cached[1])
    latest, latest_notes, seen_notes = {}, {}, {}
    with open(audit_path, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            replay_audit_row(entry, latest, latest_notes, book_dir, seen_notes=seen_notes)
    _ACCEPTED_HASHES_CACHE[key] = (dict(latest), dict(latest_notes))
    return latest, latest_notes



def check_body_provenance(book_dir, chapters, only_ids=None):
    """每个 body JSON 必须能在 worker_audit.jsonl 中找到出生记录。

    这是"编排者永不直接产出 body/notes JSON"铁律的事后审计:
    - audit 文件缺失但存在 body JSON → BLOCKED(内容来路不明)
    - 某章部分页面无记录 → BLOCKED(编排者自产,或调用在落盘后、写审计前
      中断;两种情况的处置相同——用 worker_call.py 重跑该页即可恢复出处)
    - 某章全部页面均无记录:在 provenance_baseline.json(人工授权的遗留章
      清单)内 → WARNING;不在 → BLOCKED(新书不存在"遗留",全章零记录
      即全章来路不明)
    """
    errors = []
    body_dir = os.path.join(book_dir, "ai_convert", "edits", "body")
    if not os.path.isdir(body_dir):
        return errors
    audited = load_audited_body_pages(book_dir)
    baseline = load_provenance_baseline(book_dir)

    for c in chapters:
        cid = c.get("id")
        if only_ids is not None and cid not in only_ids:
            continue
        sp, ep = c.get("start_page"), c.get("end_page")
        if sp is None or ep is None:
            continue
        pages_with_files = []
        for p in range(sp, ep + 1):
            if os.path.isfile(os.path.join(body_dir, f"page_{p:03d}.json")):
                pages_with_files.append(p)
        if not pages_with_files:
            continue
        if audited is None:
            errors.append(
                f"BLOCKED: chapter {cid} 有 {len(pages_with_files)} 个 body JSON "
                f"但 worker_audit.jsonl 不存在 — body 内容必须经 worker_call.py "
                f"产生(自动写审计);手写/脚本自产内容一律无效"
            )
            continue
        covered = [p for p in pages_with_files if p in audited]
        missing = [p for p in pages_with_files if p not in audited]
        if not covered:
            if cid in baseline:
                errors.append(
                    f"WARNING: chapter {cid} 的 {len(pages_with_files)} 个 body JSON "
                    f"全部没有 worker_audit.jsonl 记录 — 已列入 provenance_baseline"
                    f"(人工确认的遗留章: {str(baseline[cid])[:50]})"
                )
            else:
                errors.append(
                    f"BLOCKED: chapter {cid} 的 {len(pages_with_files)} 个 body JSON "
                    f"全部没有 worker_audit.jsonl 记录,且不在 provenance_baseline "
                    f"遗留清单内 — 全章来路不明;用 worker_call.py 重跑,或经用户"
                    f"人工确认后写入 provenance_baseline.json"
                )
        elif missing:
            shown = ", ".join(str(p) for p in missing[:8])
            more = "..." if len(missing) > 8 else ""
            errors.append(
                f"BLOCKED: chapter {cid} 的 body page {shown}{more} 没有 "
                f"worker_audit.jsonl 出生记录(该章其余页有)— 编排者自产内容或"
                f"调用中断;用 worker_call.py body 重跑这些页恢复出处,绝不手写"
            )
    # New records bind current bytes; legacy birth records remain compatible.
    latest, latest_notes = accepted_hashes(book_dir)
    for c in chapters:
        if only_ids and str(c.get("id")) not in only_ids:
            continue
        cid = str(c.get("id"))
        notes_path = os.path.join(book_dir, "ai_convert", "edits", "notes", f"chapter_{cid}.json")
        if cid in latest_notes and file_hash(notes_path) != latest_notes[cid]:
            from note_adoption import matches_verified_notes
            if not matches_verified_notes(book_dir, cid, latest_notes[cid]):
                errors.append(f"BLOCKED: chapter {cid} notes hash differs from accepted audit record")
        for page in range(c.get("start_page", 0), c.get("end_page", -1) + 1):
            name = f"page_{page:03d}.json"
            path = os.path.join(body_dir, name)
            from issue_annotations import matches_verified_content
            if name in latest and os.path.isfile(path) and file_hash(path) != latest[name] and not matches_verified_content(book_dir, page, {latest[name]}):
                errors.append(f"BLOCKED: page {page} content hash differs from accepted audit record")
    return errors


def check_unresolved_reports(book_dir, chapter_ids):
    """similarity_report / actions 文件存在 = 有未处理的可疑/阻断项。

    verify_page_json.py 在全部 flag 被 waive 或修复后会自动删除这些文件,
    所以"文件存在"即"编排者尚未按 §3.A4 完成核查"。存在 → BLOCKED。
    """
    errors = []
    commit = read_json(os.path.join(book_dir, "ai_convert", "candidate_commit.json"), {})
    if commit.get("status") == "pending":
        errors.append("BLOCKED: candidate adoption transaction is incomplete")
    for cid in chapter_ids:
        review = read_json(os.path.join(book_dir, "ai_convert", "marker_review", f"chapter_{cid}.json"), {})
        if review.get("status") == "pending":
            errors.append(f"BLOCKED: chapter {cid} marker_review has unresolved visual conflicts")
        sim = os.path.join(book_dir, "ai_convert", "similarity_report",
                           f"chapter_{cid}.json")
        if os.path.isfile(sim):
            errors.append(
                f"BLOCKED: chapter {cid} 存在未处理的 similarity_report → {sim} "
                f"— 按 Phase 3 §3.A4 ①–⑥ 逐条核查(使用 source_edit type=similarity_waive，"
                f"或正文写 edits/body/page_NNN.json metadata.issues、注释写 edits/notes/chapter_{cid}.json 顶层 issues[])后重跑 "
                f"verify 清空报告,才能通过门禁"
            )
        act = os.path.join(book_dir, "ai_convert", "actions",
                           f"chapter_{cid}.json")
        if os.path.isfile(act):
            errors.append(
                f"BLOCKED: chapter {cid} 存在未处理的 actions 文件 → {act} "
                f"— 该章仍有 BLOCKED/SUSPICIOUS 页未修复;修复后重跑 verify 清空"
            )
    return errors


def check_harness_hooks():
    """harness_guard 事前拦截层是否已安装(WARNING 级,不阻断)。

    双宿主:Kimi Code 经 ~/.kimi-code/config.toml hooks(手动安装);
    opencode 经项目内 .opencode/plugin/harness-guard.ts(随仓库自动加载)。
    任一宿主配置完整即视为已装——gate 无法得知当前运行在哪个宿主下。
    hooks 是事前拦截层;即使未安装,provenance 审计(check_body_provenance)
    也能事后抓到越权产物,故仅提醒。
    """
    expected_actions = ["read_media", "write", "edit", "agent", "bash", "read"]

    def _check(path, action_re_tpl, label, hint):
        """返回 None=该宿主配置完整;否则返回缺失说明。"""
        if not os.path.isfile(path):
            return f"{label} 配置不存在({hint})"
        try:
            with open(path, encoding="utf-8") as f:
                content = f.read()
        except OSError:
            return f"{label} 配置无法读取"
        if "harness_guard" not in content:
            return f"{label} 未接入 harness_guard({hint})"
        missing = [a for a in expected_actions
                   if not re.search(action_re_tpl.format(a=a), content)]
        if missing:
            return f"{label} 缺少 action: {', '.join(missing)}"
        return None

    # gate_check.py 位于 <root>/.kimi-code/skills/fnm-ai-convert/scripts/
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
    kimi = _check(os.path.expanduser("~/.kimi-code/config.toml"),
                  r"harness_guard\.py\s+{a}\b",
                  "Kimi Code", "安装方法见 .kimi-code/AGENTS.md")
    oc = _check(os.path.join(root, ".opencode", "plugin", "harness-guard.ts"),
                r"""["']{a}["']""",
                "opencode", "项目应含 .opencode/plugin/harness-guard.ts")
    if kimi is None or oc is None:
        return []
    return [
        f"WARNING: harness_guard 事前拦截在任何宿主中都未完整安装 — {kimi};{oc}。"
        "编排者越权仅靠 prompt 约束 + 事后 provenance 审计兜底"
    ]


def find_chapter_md(chapters_dir, chapter_id):
    """Find chapter markdown file by ID prefix (e.g. 001-*)."""
    pattern = os.path.join(chapters_dir, f"{chapter_id}-*", f"{chapter_id}-*.md")
    matches = glob.glob(pattern)
    if matches:
        return matches[0]
    pattern2 = os.path.join(chapters_dir, f"{chapter_id}*", f"{chapter_id}*.md")
    matches2 = glob.glob(pattern2)
    if matches2:
        return matches2[0]
    pattern3 = os.path.join(chapters_dir, f"{chapter_id}*.md")
    return glob.glob(pattern3)[0] if glob.glob(pattern3) else None


def gate_phase0(book_dir):
    """Phase 0 出口门禁 → 进入 Phase 1 的前提"""
    errors = []
    profile_path = os.path.join(book_dir, "document_profile.json")
    profile, _ = load_json(profile_path) if os.path.isfile(profile_path) else ({}, None)
    single_document = isinstance(profile, dict) and profile.get("confirmed") is True and profile.get("document_type") in ("paper", "chapter")
    if profile and "source_page_map" in profile:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
        from document_pipeline import validate_normalized_scope
        errors.extend(validate_normalized_scope(book_dir))
    raw = os.path.join(book_dir, "raw_pages.json")
    regional_ocr = read_json(os.path.join(book_dir,"ai_convert/ocr-policy.json"), {}).get("mode") == "on-demand-regions"
    e = check_file_exists(raw, "raw_pages.json (OCR 验证用)")
    if e:
        if not regional_ocr: errors.append(e)
    else:
        data, e2 = load_json(raw)
        if e2:
            errors.append(e2)
        elif not data.get("pages"):
            errors.append("BLOCKED: raw_pages.json 没有 pages 数组")
        else:
            n = len(data["pages"])
            if n < 1 or (n < 5 and not single_document):
                errors.append(f"BLOCKED: raw_pages.json 只有 {n} 页，疑似不完整")

    toc = os.path.join(book_dir, "ai_convert", "toc.json")
    e = check_file_exists(toc, "toc.json (目录结构)")
    if e:
        errors.append(e)
    else:
        data, e2 = load_json(toc)
        if e2:
            errors.append(e2)
        else:
            entries = data if isinstance(data, list) else data.get("entries", [])
            chapters = []
            if not isinstance(entries, list) or len(entries) < (1 if single_document else 2):
                errors.append(f"BLOCKED: toc.json 条目数不足 ({len(entries) if isinstance(entries, list) else 'not a list'})")
            else:
                if any(not isinstance(x, dict) for x in entries):
                    errors.append("BLOCKED: toc.json 含有非对象条目")
                chapters = [x for x in entries if isinstance(x, dict) and x.get("role_hint") == "chapter"]
            if not chapters:
                errors.append("BLOCKED: toc.json 没有 role_hint='chapter' 的条目")
            missing_pdf = [x for x in chapters if not x.get("target_pdf_page")]
            if missing_pdf:
                errors.append(f"BLOCKED: {len(missing_pdf)} 个 chapter 缺少 target_pdf_page")
            for entry in chapters:
                printed, target, offset = (entry.get(k) for k in ('printed_start', 'target_pdf_page', 'offset'))
                if all(type(v) is int for v in (printed, target, offset)) and target != printed + offset:
                    errors.append(f"BLOCKED: toc page mapping inconsistent: target_pdf_page={target}, printed_start={printed}, offset={offset}; offset must be logical page minus printed page")

    img_dir = os.path.join(book_dir, "ai_convert", "page_images")
    e = check_dir_nonempty(img_dir, "page_images (主数据源)", "*.png")
    if e:
        errors.append(e)

    # 三方页数一致性（PDF == Paddle == MineRU）
    if not regional_ocr:
        errors.extend(check_triparty_page_count(book_dir))
    else:
        pdf = _find_pdf(book_dir)
        count = _pdf_page_count(pdf) if pdf else None
        if not count:
            errors.append("BLOCKED: 无法核对原 PDF 页数")
        else:
            for page in range(1, count + 1):
                if not os.path.isfile(os.path.join(img_dir, f"page_{page:03d}.png")):
                    errors.append(f"BLOCKED: 缺少原页图像 page_{page:03d}.png")
            for file in glob.glob(os.path.join(book_dir, "raw_pages*.json")):
                n, err = _count_pages_json(file)
                if err: errors.append(err)
                elif n != count: errors.append(f"BLOCKED: 已有 OCR 页数 {n} 与 PDF {count} 不一致")

    # harness_guard hooks 在场检查（WARNING 级）
    errors.extend(check_harness_hooks())

    return errors


def _has_block(errors):
    """WARNING 级条目不阻断级联;只有 BLOCKED 才算上游未完成。"""
    return any(e.startswith("BLOCKED") for e in errors)


def gate_phase1(book_dir):
    """Phase 1 出口门禁 → 进入 Phase 2 的前提"""
    errors = gate_phase0(book_dir)
    if _has_block(errors):
        errors.insert(0, "BLOCKED: Phase 0 未完成，不能进入 Phase 1")
        return errors

    ba = os.path.join(book_dir, "ai_convert", "book_analysis.json")
    e = check_file_exists(ba, "book_analysis.json")
    if e:
        errors.append(e)
    else:
        data, e2 = load_json(ba)
        if e2:
            errors.append(e2)
        else:
            required = ["book_type", "language"]
            for field in required:
                if field not in data:
                    errors.append(f"BLOCKED: book_analysis.json 缺少字段 '{field}'")
            valid_types = ["footnote_only", "endnote_only", "mixed", "no_notes"]
            if data.get("book_type") not in valid_types:
                errors.append(f"BLOCKED: book_type='{data.get('book_type')}' 不合法, 应为 {valid_types}")

    return errors


def gate_phase2(book_dir):
    """Phase 2 出口门禁 → 进入 Phase 3 的前提"""
    errors = gate_phase1(book_dir)
    if _has_block(errors):
        errors.insert(0, "BLOCKED: Phase 1 未完成，不能进入 Phase 2")
        return errors

    ch = os.path.join(book_dir, "ai_convert", "chapters.json")
    e = check_file_exists(ch, "chapters.json")
    if e:
        errors.append(e)
    else:
        data, e2 = load_json(ch)
        if e2:
            errors.append(e2)
        elif not isinstance(data, list) or len(data) == 0:
            errors.append("BLOCKED: chapters.json 为空数组")
        else:
            pdf_path = _find_pdf(book_dir)
            pdf_n = _pdf_page_count(pdf_path) if pdf_path else None
            seen_ids = set()
            for i, c in enumerate(data):
                if not isinstance(c, dict):
                    errors.append(f"BLOCKED: chapters.json[{i}] 不是对象")
                    continue
                identifier = c.get("id")
                if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identifier) or identifier in seen_ids:
                    errors.append(f"BLOCKED: chapters.json[{i}] id 无效或重复")
                if isinstance(identifier, str): seen_ids.add(identifier)
                start, end = c.get("start_page"), c.get("end_page")
                if type(start) is not int or type(end) is not int or not 1 <= start <= end or (pdf_n is not None and end > pdf_n):
                    errors.append(f"BLOCKED: chapters.json[{i}] 页码范围无效")
                if "start_page" not in c:
                    errors.append(f"BLOCKED: chapters.json[{i}] 缺少 start_page")
                if "end_page" not in c:
                    errors.append(f"BLOCKED: chapters.json[{i}] 缺少 end_page")
                if "id" not in c:
                    errors.append(f"BLOCKED: chapters.json[{i}] 缺少 id")

            if _has_block(errors):
                return errors
            ba_path = os.path.join(book_dir, "ai_convert", "book_analysis.json")
            toc_path = os.path.join(book_dir, "ai_convert", "toc.json")
            toc_raw, _ = load_json(toc_path)
            toc = toc_raw if isinstance(toc_raw, list) else (toc_raw.get("entries", []) if isinstance(toc_raw, dict) else None)
            if os.path.isfile(ba_path):
                ba, _ = load_json(ba_path)
                if ba and ba.get("book_type") in ("endnote_only", "mixed"):
                    no_notes = [c for c in data
                                if c.get("note_pages") is None
                                and c.get("id", "").startswith("0")]
                    is_book_end_notes = ba.get("note_location") == "book_end_notes"
                    if is_book_end_notes:
                        endnote_toc_pages = [
                            t.get("target_pdf_page") for t in (toc or [])
                            if isinstance(t, dict)
                            and t.get("role_hint") in ("notes", "endnotes")
                            and isinstance(t.get("target_pdf_page"), int)
                        ]
                        for c in data:
                            title = str(c.get("title") or "").strip()
                            sp, ep = c.get("start_page"), c.get("end_page")
                            is_notes_title = bool(re.fullmatch(r"(?i)(?:notes?|endnotes?|anmerkungen|annotations?|注释)", title))
                            covers_endnotes_toc = (
                                isinstance(sp, int) and isinstance(ep, int)
                                and any(sp <= tp <= ep for tp in endnote_toc_pages)
                                and bool(re.search(r"(?i)\b(?:notes?|endnotes?|anmerkungen|annotations?)\b|注释", title))
                            )
                            if (is_notes_title or covers_endnotes_toc) and c.get("note_pages") is None:
                                errors.append(
                                    f"BLOCKED: 整书末尾注 (book_end_notes) 书籍不能将尾注区「{title}」(p.{sp}–{ep}) "
                                    f"作为独立章放入 chapters.json — 请从 chapters.json 移除该条目（仅在 toc.json 保留 "
                                    f"role_hint='endnotes'），并为各正文章节分配 note_pages: [起, 止]（可运行 runtime/resolve_endnotes.py）"
                                )
                    if is_book_end_notes and len(data) >= 2 and all(c.get("note_pages") is None for c in data):
                        errors.append(
                            f"BLOCKED: 整书末尾注 (book_end_notes) 书籍的所有 {len(data)} 章均未设置 note_pages — "
                            f"不能全部留空进入转写，否则各正文章节将因缺少 edits/notes/chapter_NNN.json 全数阻断；"
                            f"请为各正文章节设置 note_pages: [起, 止]（可运行 runtime/resolve_endnotes.py）"
                        )
                    elif no_notes:
                        errors.append(
                            f"WARNING: 尾注书有 {len(no_notes)} 章未设置 note_pages"
                        )

            # toc ↔ chapters 一致性（WARNING 级，不阻断）
            # 每章 start_page 应落在某 export-role toc 条目 target_pdf_page 的 ±5 窗口内。
            # AI 可能在 chapters.json 手工修正页码，故仅 WARNING 提示人工复核。
            if toc and isinstance(toc, list):
                export_targets = [
                    t.get("target_pdf_page") for t in toc
                    if t.get("role_hint") in ("chapter", "part", "front_matter", "post_body", "back_matter")
                    and t.get("target_pdf_page") is not None
                ]
                if export_targets:
                    drifted = []
                    for c in data:
                        sp = c.get("start_page")
                        if sp is None:
                            continue
                        if not any(abs(sp - t) <= 5 for t in export_targets):
                            drifted.append(f"{c.get('id')}@p{sp}")
                    if drifted:
                        errors.append(
                            f"WARNING: {len(drifted)} 章 start_page 偏离 toc 条目 ±5 窗口: "
                            f"{', '.join(drifted[:5])} — 人工复核章节切分"
                        )

                # toc → chapters 覆盖性：export 角色的 toc 条目必须落在
                # chapters.json 某条目的页范围内。下游全链路（verify --all /
                # provenance / assemble_book）均以 chapters.json 为唯一真相来源，
                # Phase 2 切分遗漏不会被任何后续门禁发现——
                # Neuropsychoanalysis_in_Practice 附录+尾声 18 页漏转即此盲区所致。
                # chapter/post_body 未覆盖 → BLOCKED（均为实质内容）；
                # front_matter 未覆盖 → WARNING（多为插图列表等书首噪声，
                # 实质内容如 Preface 须补切分）。
                uncovered_hard = []
                uncovered_soft = []
                for t in toc:
                    role = t.get("role_hint")
                    tp = t.get("target_pdf_page")
                    if role not in ("chapter", "post_body", "front_matter"):
                        continue
                    if not isinstance(tp, int):
                        continue
                    covered = any(
                        isinstance(c.get("start_page"), int)
                        and isinstance(c.get("end_page"), int)
                        and c["start_page"] <= tp <= c["end_page"]
                        for c in data
                    )
                    if covered:
                        continue
                    label = f"{role} «{str(t.get('title', '?'))[:40]}» @p{tp}"
                    if role == "front_matter":
                        uncovered_soft.append(label)
                    else:
                        uncovered_hard.append(label)
                if uncovered_hard:
                    errors.append(
                        f"BLOCKED: {len(uncovered_hard)} 个 chapter/post_body toc 条目未被 "
                        f"chapters.json 覆盖: {'; '.join(uncovered_hard[:5])} — "
                        f"为其补切分（post_body 续编 id 并标 role_hint: \"post_body\"）；"
                        f"若确属不应导出的内容，将 toc.json 该条目 role_hint 改为 back_matter"
                    )
                if uncovered_soft:
                    errors.append(
                        f"WARNING: {len(uncovered_soft)} 个 front_matter toc 条目未被 "
                        f"chapters.json 覆盖: {'; '.join(uncovered_soft[:5])} — "
                        f"书首噪声（插图列表/版权页）可忽略；实质内容（Preface 等）须补切分"
                    )

    return errors


def gate_phase3(book_dir, chapter_id=None):
    """Phase 3 入口门禁 / 单章门禁。

    检查上一章的 .md 文件是否已生成（Vision Direct 或 OCR Fallback 均可）。
    """
    errors = gate_phase2(book_dir)
    if _has_block(errors):
        errors.insert(0, "BLOCKED: Phase 2 未完成，不能进入 Phase 3")
        return errors

    if chapter_id:
        ch_path = os.path.join(book_dir, "ai_convert", "chapters.json")
        chapters, _ = load_json(ch_path)
        if chapters:
            idx = None
            for i, c in enumerate(chapters):
                if c.get("id") == chapter_id:
                    idx = i
                    break
            if idx is not None and idx > 0:
                prev_id = chapters[idx - 1]["id"]
                chapters_dir = os.path.join(book_dir, "ai_convert", "chapters")
                prev_md = find_chapter_md(chapters_dir, prev_id)
                if not prev_md:
                    errors.append(
                        f"BLOCKED: 上一章 {prev_id} 的 .md 文件不存在 → "
                        f"必须按顺序处理，先完成 {prev_id} 再处理 {chapter_id}"
                    )

    return errors


def gate_phase3_complete(book_dir):
    """Phase 3 出口门禁 → 进入 Phase 4 的前提: 所有章的 .md 文件都存在"""
    errors = gate_phase2(book_dir)
    if _has_block(errors):
        return errors

    ch_path = os.path.join(book_dir, "ai_convert", "chapters.json")
    chapters, e = load_json(ch_path)
    if e:
        return [e]

    chapters_dir = os.path.join(book_dir, "ai_convert", "chapters")
    missing = []
    for c in chapters:
        cid = c.get("id", "???")
        md = find_chapter_md(chapters_dir, cid)
        if not md:
            missing.append(cid)

    if missing:
        errors.append(
            f"BLOCKED: {len(missing)} 章的 .md 文件缺失: {', '.join(missing[:5])}"
            + ("..." if len(missing) > 5 else "")
        )

    return errors


def gate_phase4(book_dir):
    """Phase 4 入口门禁: 所有章 .md 存在"""
    return gate_phase3_complete(book_dir)


def verify_chapter_pages(book_dir, chapter):
    """Delegate to verify_page_json's --chapter mode (v2 schema).

    The chapter-wide verifier handles per-page schema validation, cross-page
    continuity pairing, body↔notes anchor alignment, bare-superscript scan,
    and cross-page hyphen detection in one pass.
    """
    chapter_id = chapter.get("id")
    if not chapter_id:
        return ["BLOCKED: chapter missing id"]

    import subprocess
    result = subprocess.run(
        [sys.executable,
         os.path.join(os.path.dirname(__file__), "verify_page_json.py"),
         book_dir, "--chapter", chapter_id],
        capture_output=True, text=True
    )
    errors = []
    if result.returncode != 0:
        # verify_page_json prints to stderr; surface its messages verbatim
        for line in result.stderr.splitlines():
            line = line.strip()
            if not line or line.startswith("=") or "VERIFICATION FAILED" in line:
                continue
            if line.startswith("✗"):
                errors.append(f"BLOCKED: chapter {chapter_id}: {line[1:].strip()}")
            elif line.startswith("⚠"):
                errors.append(f"WARNING: chapter {chapter_id}: {line[1:].strip()}")
            else:
                errors.append(f"BLOCKED: chapter {chapter_id}: {line}")
    return errors


def verify_all_pages(book_dir):
    """Delegate to verify_page_json --all (v2 schema). Returns list of errors."""
    import subprocess
    result = subprocess.run(
        [sys.executable,
         os.path.join(os.path.dirname(__file__), "verify_page_json.py"),
         book_dir, "--all"],
        capture_output=True, text=True
    )
    errors = []
    if result.returncode != 0:
        for line in result.stderr.splitlines():
            line = line.strip()
            if not line or line.startswith("=") or "VERIFICATION FAILED" in line:
                continue
            if line.startswith("✗"):
                errors.append(f"BLOCKED: {line[1:].strip()}")
            elif line.startswith("⚠"):
                errors.append(f"WARNING: {line[1:].strip()}")
            else:
                errors.append(f"BLOCKED: {line}")
    return errors


def main():
    ap = argparse.ArgumentParser(description="Phase gate check")
    ap.add_argument("book_dir", help="Book directory (e.g. Book/Heidegger)")
    ap.add_argument("--phase", required=True,
                     choices=["0", "1", "2", "3", "3c", "4"],
                     help="Phase to check: 0=setup, 1=analysis, 2=segmentation, "
                          "3=transcription(entry), 3c=transcription(complete), "
                          "4=verify+export")
    ap.add_argument("--chapter", default=None,
                     help="Chapter ID for phase 3 per-chapter gate (e.g. 002)")
    args = ap.parse_args()

    phase = args.phase
    book_dir = args.book_dir

    if phase == "0":
        errors = gate_phase0(book_dir)
    elif phase == "1":
        errors = gate_phase1(book_dir)
    elif phase == "2":
        errors = gate_phase2(book_dir)
    elif phase == "3":
        errors = gate_phase3(book_dir, args.chapter)
        # If nothing blocked so far, verify all pages for previous completed chapters
        if not _has_block(errors) and args.chapter:
            # gate_phase3 already checked previous chapter .md exists
            # Now verify all pages for that previous chapter
            chapters_path = os.path.join(book_dir, "ai_convert", "chapters.json")
            chapters, _ = load_json(chapters_path)
            if chapters:
                prev_id = None
                for i, c in enumerate(chapters):
                    if c.get("id") == args.chapter and i > 0:
                        prev_id = chapters[i-1]["id"]
                        prev_chapter = chapters[i-1]
                        errors.extend(verify_chapter_pages(book_dir, prev_chapter))
                        break
                if prev_id:
                    # provenance + 未处理报告检查（在 verify 刷新报告状态之后跑）
                    errors.extend(check_body_provenance(
                        book_dir, chapters, only_ids={prev_id}))
                    errors.extend(check_unresolved_reports(book_dir, [prev_id]))
    elif phase == "3c":
        errors = gate_phase3_complete(book_dir)
        # If nothing blocked so far, verify all pages in entire book
        if not _has_block(errors):
            errors.extend(verify_all_pages(book_dir))
            chapters_path = os.path.join(book_dir, "ai_convert", "chapters.json")
            chapters, _ = load_json(chapters_path)
            if chapters:
                errors.extend(check_body_provenance(book_dir, chapters))
                errors.extend(check_unresolved_reports(
                    book_dir, [c.get("id") for c in chapters if c.get("id")]))
    elif phase == "4":
        errors = gate_phase4(book_dir)
        if not _has_block(errors):
            chapters_path = os.path.join(book_dir, "ai_convert", "chapters.json")
            chapters, _ = load_json(chapters_path)
            if chapters:
                errors.extend(check_body_provenance(book_dir, chapters))
                errors.extend(check_unresolved_reports(
                    book_dir, [c.get("id") for c in chapters if c.get("id")]))

    warnings = [e for e in errors if e.startswith("WARNING")]
    blocks = [e for e in errors if e.startswith("BLOCKED")]

    if warnings:
        for w in warnings:
            print(f"⚠ {w}", file=sys.stderr)

    if blocks:
        print(f"\n{'='*60}", file=sys.stderr)
        print(f"  GATE CHECK FAILED — Phase {phase} 不允许进入", file=sys.stderr)
        print(f"{'='*60}", file=sys.stderr)
        for b in blocks:
            print(f"  ✗ {b}", file=sys.stderr)
        print(f"\n  修复上述问题后重新运行 gate_check.py --phase {phase}", file=sys.stderr)
        sys.exit(1)
    else:
        print(f"✓ Phase {phase} gate check PASSED")
        if args.chapter:
            print(f"  Chapter {args.chapter} 可以开始处理")
        sys.exit(0)


if __name__ == "__main__":
    main()
