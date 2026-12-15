#!/usr/bin/env python3
"""Hook guard for fnm-ai-convert harness enforcement.

Called by Kimi Code hooks (PreToolUse). Receives tool input on stdin as JSON.
Exit 0 = allow, exit 2 = block (stdout = reason shown to orchestrator).

Enforced rules:
  1. Orchestrator MUST NOT read page images (ReadMediaFile) — that's Worker work
  2. Orchestrator MUST NOT use Agent tool for P3 Worker dispatch — use worker_call.py
  3. Orchestrator MUST NOT write body/notes JSON from scratch — use worker_call.py
     (including via Bash: redirection, tee, sed -i, inline python writes)
  4. Orchestrator MUST NOT modify skill scripts/ (read-only; suspected bug →
     stop and report to user)
  5. Orchestrator MUST NOT touch golden/ (eval reference; only golden_diff.py
     may read it)

Allowed:
  - Edit body JSON for mechanical metadata fixes (kind, pid, continues_*)
  - Read body/notes JSON for verification
  - Write to non-body/notes paths (toc.json, chapters.json, etc.)
  - Copy/backup operations via Bash (cp, mv)

Actions (argv[1]): read_media, write, edit, agent, bash, read
"""

import json
import re
import sys


# Content JSON that only worker_call.py / ocr_rebuild / spotcheck may create.
GUARDED_CONTENT_RE = re.compile(r"edits/(?:body/page_\d+\.json|notes/chapter_\d+\.json)")
# Skill scripts are read-only for the orchestrator.
SCRIPTS_RE = re.compile(r"skills/fnm-ai-convert/scripts/[^\s'\"]+\.(?:py|sh)")
# golden/ is the human-corrected eval reference; never read or write it.
GOLDEN_RE = re.compile(r"(?:^|[/\s'\"])golden/")
# Ledger files the gates depend on: the provenance log and the OCR ground
# truth. Writable only by pipeline scripts, never by the orchestrator directly
# (a forged audit line would bypass provenance; forged OCR blinds similarity).
LEDGER_RE = re.compile(r"(?:worker_audit\.jsonl|raw_pages\w*\.json|provenance_baseline\.json)")


def _block(msg):
    print(msg)
    sys.exit(2)


def main():
    if len(sys.argv) < 2:
        sys.exit(0)

    action = sys.argv[1]

    try:
        tool_input = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        sys.exit(0)

    if action == "read_media":
        path = tool_input.get("path", "")
        if re.search(r"page_images/page_\d+\.png$", path):
            print(
                "⛔ HARNESS: 编排者禁止直接读取页面图片。\n"
                "页面图片由 worker_call.py 直接发送给 API。\n"
                "如需视觉复核，请用 worker_call.py 派发 SPOTCHECK 任务。"
            )
            sys.exit(2)

    elif action == "write":
        path = tool_input.get("file_path", tool_input.get("path", ""))
        if re.search(r"edits/body/page_\d+\.json$", path):
            _block(
                "⛔ HARNESS: 编排者禁止直接写入 body page JSON。\n"
                "使用 worker_call.py 调度 Worker 生成 body JSON。\n"
                "如需元数据修复，请使用 Edit 工具（仅改 kind/pid/continues_* 等字段）。"
            )
        if re.search(r"edits/notes/chapter_\d+\.json$", path):
            _block(
                "⛔ HARNESS: 编排者禁止直接写入 notes JSON。\n"
                "使用 worker_call.py 调度 Worker 生成 notes 定义。\n"
                "如需合并/修复，请使用 Edit 工具修改特定字段。"
            )
        if SCRIPTS_RE.search(path):
            _block(
                "⛔ HARNESS: skill 的 scripts/ 目录只读。\n"
                "疑似脚本 bug → 停下向用户报告，绝不自行 patch（SKILL.md 强制规则 9）。"
            )
        if GOLDEN_RE.search(path):
            _block(
                "⛔ HARNESS: golden/ 是人工校对的评测对照，禁止写入（SKILL.md 强制规则 8）。"
            )
        if LEDGER_RE.search(path):
            _block(
                "⛔ HARNESS: 账本文件（worker_audit.jsonl / raw_pages*.json / "
                "provenance_baseline.json）只能由管线脚本写入。\n"
                "伪造出生记录或 OCR 底本会旁路 provenance 与相似度防线。"
            )

    elif action == "edit":
        # Edit on body/notes JSON is the sanctioned metadata-fix channel — allowed.
        path = tool_input.get("file_path", tool_input.get("path", ""))
        if SCRIPTS_RE.search(path):
            _block(
                "⛔ HARNESS: skill 的 scripts/ 目录只读。\n"
                "疑似脚本 bug → 停下向用户报告，绝不自行 patch（SKILL.md 强制规则 9）。"
            )
        if GOLDEN_RE.search(path):
            _block(
                "⛔ HARNESS: golden/ 是评测对照，禁止修改（SKILL.md 强制规则 8）。"
            )
        if LEDGER_RE.search(path):
            _block(
                "⛔ HARNESS: 账本文件（worker_audit.jsonl / raw_pages*.json / "
                "provenance_baseline.json）对编排者只读。"
            )

    elif action == "read":
        path = tool_input.get("file_path", tool_input.get("path", ""))
        if GOLDEN_RE.search(path):
            _block(
                "⛔ HARNESS: golden/ 是评测禁区，编排者与 Worker 绝不读取"
                "（SKILL.md 强制规则 8）。评测只能通过 golden_diff.py 的分数输出进行。"
            )

    elif action == "bash":
        cmd = tool_input.get("command", "")
        # golden/ access via shell (reading or writing) — only golden_diff.py may.
        if GOLDEN_RE.search(cmd) and "golden_diff.py" not in cmd:
            _block(
                "⛔ HARNESS: golden/ 是评测禁区，禁止经 Bash 读写"
                "（SKILL.md 强制规则 8）。评测请运行 Book/golden_diff.py。"
            )
        # Write signals that produce/modify guarded content JSON, bypassing
        # the Write/Edit tools: redirection, tee, in-place editors, inline python.
        redirect_to_guarded = re.search(
            r"(?:>{1,2}|\btee\b(?:\s+-a)?)\s*['\"]?\S*"
            r"edits/(?:body/page_\d+\.json|notes/chapter_\d+\.json)", cmd)
        inplace_editor = re.search(r"\b(?:sed|perl)\s+-[a-zA-Z]*i", cmd)
        inline_py_write = (
            re.search(r"\bpython3?\b", cmd)
            and GUARDED_CONTENT_RE.search(cmd)
            and ("json.dump" in cmd
                 or re.search(r"open\([^)]*['\"][wa]\+?['\"]", cmd))
        )
        if redirect_to_guarded or (inplace_editor and GUARDED_CONTENT_RE.search(cmd)) \
                or inline_py_write:
            _block(
                "⛔ HARNESS: 禁止经 Bash 写入 body/notes JSON（重定向/tee/sed -i/"
                "内联 python 均被拦截）。\n"
                "内容生成 → worker_call.py；元数据修复 → Edit 工具；备份 → cp/mv。"
            )
        # Ledger files: any shell-side write signal targeting them is forged
        # provenance / forged OCR — block. Reading (jq/cat/script args) passes.
        redirect_to_ledger = re.search(
            r"(?:>{1,2}|\btee\b(?:\s+-a)?)\s*['\"]?\S*"
            r"(?:worker_audit\.jsonl|raw_pages\w*\.json|provenance_baseline\.json)", cmd)
        inline_py_ledger = (
            re.search(r"\bpython3?\s+-c\b", cmd)
            and LEDGER_RE.search(cmd)
            and ("json.dump" in cmd or "write(" in cmd
                 or re.search(r"open\([^)]*['\"][wa]\+?['\"]", cmd))
        )
        if redirect_to_ledger or (inplace_editor and LEDGER_RE.search(cmd)) \
                or inline_py_ledger:
            _block(
                "⛔ HARNESS: 账本文件（worker_audit.jsonl / raw_pages*.json / "
                "provenance_baseline.json）禁止经 Bash 写入——伪造出生记录/OCR 底本"
                "会旁路 provenance 与相似度防线。这些文件只能由管线脚本产生。"
            )
        # Shell-side writes to skill scripts (read-only for the orchestrator).
        if SCRIPTS_RE.search(cmd):
            script_write = (
                re.search(r"(?:>{1,2}|\btee\b(?:\s+-a)?)\s*['\"]?\S*"
                          r"skills/fnm-ai-convert/scripts/", cmd)
                or (inplace_editor and SCRIPTS_RE.search(cmd))
                or re.search(r"\b(?:rm|chmod|truncate)\b[^|;&]*"
                             r"skills/fnm-ai-convert/scripts/", cmd)
            )
            if script_write:
                _block(
                    "⛔ HARNESS: skill 的 scripts/ 目录只读，禁止经 Bash 修改/删除。\n"
                    "疑似脚本 bug → 停下向用户报告（SKILL.md 强制规则 9）。"
                )

    elif action == "agent":
        prompt = tool_input.get("prompt", "")
        desc = tool_input.get("description", "")
        combined = (prompt + " " + desc).lower()
        # NOTE: generic signals like "worker"/"视觉 worker" are USELESS here —
        # every legitimate P0/1/2/4 dispatch embeds a B面 spec that contains
        # them by design ("你是视觉 Worker…"). Only P3-exclusive signals and
        # the structural check below are safe.
        # 1. P3 specs must never travel through the Agent tool.
        if "worker_spec_p3" in combined:
            print(
                "⛔ HARNESS: 禁止使用 Agent 工具派发 P3 Worker 任务（检测到 "
                "WORKER_SPEC_P3 规格）。\n"
                "请改用 worker_call.py:\n"
                "  python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py "
                "body <book_dir> <chapter_id> --pages <pages>"
            )
            sys.exit(2)
        # 2. Structural check (wording-independent): a dispatch touching page
        # images or content JSON without carrying any verbatim B面 spec is
        # either a P3 dispatch or an observation task violating the
        # B面完整转发 rule.
        touches_content = re.search(r"page_images/|edits/(?:body|notes)/", prompt)
        has_spec = "WORKER_SPEC_" in prompt
        if touches_content and not has_spec:
            print(
                "⛔ HARNESS: Agent 派单涉及页面图片或内容 JSON,但 prompt 未携带任何 "
                "WORKER_SPEC_* B面全文。\n"
                "观察任务必须原文嵌入对应 B面;P3 转写任务禁止走 Agent,"
                "请用 worker_call.py。"
            )
            sys.exit(2)
        # 3. P3-exclusive wording (does not occur in P0/1/2/4 specs).
        p3_signals = ["p3-body", "p3-notes", "逐页正文转写", "尾注定义预收集"]
        if any(sig in combined for sig in p3_signals):
            print(
                "⛔ HARNESS: 禁止使用 Agent 工具派发 P3 Worker 任务。\n"
                "请改用 worker_call.py:\n"
                "  python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py "
                "body <book_dir> <chapter_id> --pages <pages>\n"
                "Agent 工具仅允许用于观察任务（P0/1/2/4，携带 B面全文）与非 Worker 任务。"
            )
            sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    main()
