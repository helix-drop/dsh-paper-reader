#!/usr/bin/env python3
"""Recover a note definition (or its continuation) from OCR — SKILL.md《OCR 重建协议》.

适用（通用）：某条脚注/尾注的定义（或跨页续文）在**视觉通道连续失败 ≥2 次**后
仍然缺失或被截断，而该页 OCR 底本里逐字存在。典型场景：竖排 per_page_bottom 书，
Worker 每次要么抓全正文丢脚注、要么抓脚注丢正文（民困愁城 ch001 p37 实测：body
重转找回正文但丢注 16 续文；聚焦 notes 派单返回 0 条）。

**这是 OCR 构建内容的许可通道，不是便利通道**。硬约束：
  1. 文本**由本工具从 OCR 文件里提取**，绝不接受操作者提供的正文——命令行只能
     给"从哪句开始/到哪句结束"的**边界**，内容一律来自底本；
  2. 必须声明 `--attempts N`（N≥2 的视觉失败次数）与 `--evidence`，写入审计；
  3. 自动挑选**含起始边界且最完整**的 OCR 源，来源名记入留痕；
  4. notes 顶层 issues 写 `ocr_rebuilt: ...`，worker_audit.jsonl 写
     `task=ocr_note_recover`——事后可审计，verify 与门禁都看得见。

用法:
    # 追加续文到已有定义（跨页脚注）
    python3 recover_note_from_ocr.py <book_dir> <chapter> <page> --anchor '[^16]' \\
        --append --from-text '論卻查禁色情' \\
        --attempts 3 --evidence '视觉3次失败;mineru p37 恰为该注续文全文'

    # 新建定义（视觉从未成功捕获该条）
    python3 recover_note_from_ocr.py ... --anchor '[^7]' --from-text '…' --to-text '…'
"""

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker_call import write_audit  # noqa: E402

OCR_SOURCES = ("raw_pages_mineru.json", "raw_pages_paddle.json", "raw_pages.json")
def _moderation_exhausted(book_dir, page_num):
    """(ok, reason) — 该页是否确因内容审核被拒，且**回落通道也拒**。

    这是 OCR 重建唯一的许可条件。判据必须来自 worker_call 写下的审计记录，
    不接受操作者口述——口述"视觉试过了"正是过去绕开重派的口子。
    """
    import json as _json
    path = Path(book_dir) / "ai_convert" / "worker_audit.jsonl"
    if not path.exists():
        return False, f"没有审计日志 {path}，无从查证"
    rec = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            d = _json.loads(line)
        except Exception:
            continue
        if d.get("task") == "moderation_refusal" and d.get("page") == page_num:
            rec.append(d)
    if not rec:
        return False, f"审计日志中没有 p{page_num} 的 moderation_refusal 记录"
    if not any(d.get("is_fallback_channel") for d in rec):
        got = sorted({d.get("provider") for d in rec})
        return False, (f"p{page_num} 仅 {got} 拒答，回落通道未被记录为同样拒答——"
                       f"先让它跑完回落")
    return True, f"p{page_num} 共 {len(rec)} 条拒答记录，含回落通道"


MIN_ATTEMPTS = 2
ILLEGIBLE_RE = re.compile(r"\[\?\]|（\?）|\(\?\)|［？］|【？】")


def ocr_pages(book_dir, page_num):
    """→ [(source_name, page_markdown)] for every source that has this page."""
    out = []
    for src in OCR_SOURCES:
        p = Path(book_dir) / src
        if not p.exists():
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for page in data.get("pages", []):
            if int(page.get("bookPage", -1)) == page_num:
                md = (page.get("markdown", "") or "")
                fn = (page.get("footnotes", "") or "")
                out.append((src, (md + "\n" + fn) if fn else md))
    return out


def main():
    ap = argparse.ArgumentParser(
        description="Recover a note definition from OCR under the OCR 重建协议.")
    ap.add_argument("book_dir")
    ap.add_argument("chapter_id")
    ap.add_argument("page_num", type=int)
    ap.add_argument("--anchor", required=True)
    ap.add_argument("--from-text", required=True,
                    help="verbatim snippet in the OCR where the definition starts")
    ap.add_argument("--to-text", default=None,
                    help="verbatim snippet where it ends (inclusive); default = end of page")
    ap.add_argument("--append", action="store_true",
                    help="append to the EXISTING definition (cross-page continuation)")
    ap.add_argument("--replace-illegible", action="store_true",
                    help="替换一条 Worker 自认不可辨（文本含 [?] 标记）的残缺定义；"
                         "不带该标记的正常定义一律拒绝覆盖")
    ap.add_argument("--moderation-page", type=int, required=True,
                    help="被审核拒答的页号；工具会去 worker_audit.jsonl 查证该页确有"
                         "moderation_refusal 记录，且回落通道同样拒答")
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--source", default=None,
                    help="指定 OCR 源（如 raw_pages_paddle.json）。默认自动选"
                         "「含起始边界且最完整」的源，但**最长≠最准**：实测 p306 mineru 段更长，"
                         "却把 Goldie 误作 Gordie、把引注 (7,47) 误作 (√.47)。逐字导入前请比对两源。")
    ap.add_argument("--kind", default="endnote_num")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ok, why = _moderation_exhausted(args.book_dir, args.moderation_page)
    if not ok:
        sys.exit(f"✗ OCR 重建仅对**内容审核拒答**开放，本页不满足：{why}\n"
                 f"  网络失败／限额／超时／转写质量差都**不是**理由——那些重派就能解决，"
                 f"请重派该页（worker_call.py body ... --pages {args.moderation_page}）。")

    notes_path = (Path(args.book_dir) / "ai_convert" / "edits" / "notes"
                  / f"chapter_{args.chapter_id}.json")
    if not notes_path.exists():
        sys.exit(f"✗ not found: {notes_path}")
    notes = json.load(open(notes_path, encoding="utf-8"))
    existing = next((d for d in notes.get("definitions", [])
                     if d.get("anchor") == args.anchor), None)
    if args.append and existing is None:
        sys.exit(f"✗ --append given but {args.anchor} has no existing definition")
    replaced_text = None
    if not args.append and existing is not None:
        # 例外：既有定义是 Worker **自认不可辨**的残缺读数（正文里留了 [?] 标记）。
        # 这不是"已有定义"，是一条读坏了的记录——把它当障碍挡住，等于让残缺读数
        # 永久占位。实测 ch010 [^127]：Worker 交出「…仍出現與困惑矣[?]」并自行在
        # 页 issue 记了"识别模糊"，paddle 同处也是乱码，而 mineru 一读即通。
        # 口径故意收窄到"有 [?] 标记"：没有这个自认标记就仍旧拒绝，避免本工具
        # 变成覆盖正常定义的通道。旧文一律留痕，可事后审计。
        if not args.replace_illegible:
            sys.exit(f"✗ {args.anchor} already defined — use --append for a continuation"
                     + (f", or --replace-illegible (its text carries a [?] illegibility "
                        f"marker: {(existing.get('text') or '')[:50]!r})"
                        if ILLEGIBLE_RE.search(existing.get("text") or "") else ""))
        if not ILLEGIBLE_RE.search(existing.get("text") or ""):
            sys.exit(f"✗ --replace-illegible given but {args.anchor}'s text carries no [?] "
                     f"illegibility marker — it reads as a complete definition, and this "
                     f"tool will not overwrite one: {(existing.get('text') or '')[:60]!r}")
        replaced_text = existing.get("text")

    # --- pick the OCR source that carries the boundary and the most text -----
    best = None
    sources = ocr_pages(args.book_dir, args.page_num)
    if args.source:
        sources = [(s_, t_) for s_, t_ in sources if s_ == args.source]
        if not sources:
            sys.exit(f"✗ --source {args.source} has no text for page {args.page_num}; "
                     f"available: {[s_ for s_, _ in ocr_pages(args.book_dir, args.page_num)]}")
    for src, text in sources:
        i = text.find(args.from_text)
        if i < 0:
            continue
        if args.to_text:
            j = text.find(args.to_text, i)
            if j < 0:
                continue
            seg = text[i:j + len(args.to_text)]
        else:
            seg = text[i:]
        seg = re.sub(r"\s+", "", seg)
        if best is None or len(seg) > len(best[1]):
            best = (src, seg)
    if best is None:
        sys.exit(f"✗ --from-text not found in any OCR source for page {args.page_num}: "
                 f"{args.from_text!r}")
    source_name, seg_text = best
    if len(seg_text) < 10:
        sys.exit(f"✗ extracted segment is only {len(seg_text)} chars — check the boundaries")

    _mode = ("continuation from" if args.append else
             "replacement for an illegible reading from" if replaced_text is not None
             else "definition from")
    trace = (f"ocr_rebuilt: {args.anchor} "
             f"{_mode} page "
             f"{args.page_num}, attempts={args.attempts}, source={source_name}; "
             f"evidence: {args.evidence}")

    if args.dry_run:
        print("— DRY RUN —")
        print(f"  source   : {source_name}")
        print(f"  chars    : {len(seg_text)}")
        print(f"  head     : {seg_text[:60]}")
        print(f"  tail     : {seg_text[-40:]}")
        print(f"  mode     : {_mode} {args.anchor}")
        if replaced_text is not None:
            print(f"  replaces : {replaced_text[:70]!r}")
        print(f"  trace    : {trace}")
        return

    shutil.copy2(notes_path, str(notes_path) + ".bak")
    if args.append:
        existing["text"] = existing.get("text", "") + seg_text
        existing["continued_on_page"] = args.page_num
        existing["ocr_recovered"] = True
    elif replaced_text is not None:
        # 就地替换残缺读数，保留 source_page/anchor_page 等既有元数据，
        # 旧文原样存进 replaced_illegible 以备核对。
        existing["text"] = seg_text
        existing["ocr_recovered"] = True
        existing["replaced_illegible"] = replaced_text
    else:
        notes.setdefault("definitions", []).append({
            "anchor": args.anchor,
            "kind": args.kind,
            "displayed_number": re.sub(r"\D", "", args.anchor) or None,
            "text": seg_text,
            "source_page": args.page_num,
            "anchor_page": None,
            "ocr_recovered": True,
        })
    issues = notes.setdefault("issues", [])
    if trace not in issues:
        issues.append(trace)
    json.dump(notes, open(notes_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    write_audit(args.book_dir, {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task": "ocr_note_recover",
        "chapter": args.chapter_id,
        "pages": [args.page_num],
        "anchor": args.anchor,
        "append": bool(args.append),
        "chars": len(seg_text),
        "ocr_source": source_name,
        "attempts": args.attempts,
        "evidence": args.evidence,
    })
    print(f"✓ {args.anchor}: recovered {len(seg_text)} chars from {source_name} "
          f"(page {args.page_num}); "
          f"{'appended' if args.append else 'replaced illegible reading' if replaced_text is not None else 'created'}"
          f"; trace written")


if __name__ == "__main__":
    main()
