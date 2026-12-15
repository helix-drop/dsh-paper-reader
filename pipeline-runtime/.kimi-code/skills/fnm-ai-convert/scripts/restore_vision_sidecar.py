#!/usr/bin/env python3
"""Revert a page from a failed OCR rebuild back to its preserved vision transcription.

《OCR 重建协议》#3 要求重建结果必须经视觉抽查确认。抽查没过 = 重建**无效**，
此时页面上留着的是一份未经确认的 OCR 产物，而 worker_call.py 在重建前已把原来的
视觉转写存成 `page_NNN.json.vision`。正确处置是退回那一份。

为什么不能放着不管：OCR 重建在这类书上会**丢正文**。实测 p191——重建版把整段
正文「對該婚事之異議）…」连同其中的 [^117][^118] 两个上标一起丢掉，反而把三条
脚注定义当成正文段落塞了进来；`.vision` 备份里这段正文和两个上标都好端端的。
留着重建版的代价是正文缺失 + 定义变孤儿，比退回严重得多。

**硬约束**：
  1. 只在当前页 mode 为 ocr_fallback（即确是重建产物）时还原，绝不覆盖视觉页；
  2. 当前文件先备份为 .ocr_rebuild，可回滚、可事后比对；
  3. 还原后清掉 ocr_rebuild/spotcheck_failed 的 issues（它们描述的产物已不在），
     并写入还原留痕；
  4. 写 worker_audit.jsonl（task=restore_vision）。

用法:
    python3 restore_vision_sidecar.py <book_dir> <chapter_id> <page_num> \\
        --evidence 'spotcheck 未通过；重建版丢失正文段落与 [^117][^118]'
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker_call import write_audit  # noqa: E402

STALE_ISSUE_MARKERS = ("ocr_rebuild", "spotcheck_failed", "ocr_fallback")


def summarize(page):
    paras = page.get("paragraphs", []) or []
    anchors = [m.get("anchor") for p in paras for m in (p.get("markers") or []) if m.get("anchor")]
    return {
        "mode": page.get("mode"),
        "paragraphs": len(paras),
        "chars": sum(len(p.get("text") or "") for p in paras),
        "anchors": anchors,
    }


def main():
    ap = argparse.ArgumentParser(
        description="Restore a page's preserved vision transcription after a failed OCR rebuild.")
    ap.add_argument("book_dir")
    ap.add_argument("chapter_id")
    ap.add_argument("page_num", type=int)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--force", action="store_true",
                    help="即使当前页 mode 不是 ocr_fallback 也还原（须在 evidence 说明）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    book = Path(args.book_dir)
    body = book / "ai_convert" / "edits" / "body" / f"page_{args.page_num:03d}.json"
    sidecar = body.with_suffix(".json.vision")
    if not body.exists():
        sys.exit(f"✗ not found: {body}")
    if not sidecar.exists():
        sys.exit(f"✗ no vision sidecar at {sidecar} — nothing to restore. The page has never "
                 f"had a vision transcription preserved; re-dispatch it via worker_call.py.")

    cur = json.load(open(body, encoding="utf-8"))
    vis = json.load(open(sidecar, encoding="utf-8"))
    if cur.get("mode") != "ocr_fallback" and not args.force:
        sys.exit(f"✗ current page mode is '{cur.get('mode')}', not 'ocr_fallback' — refusing to "
                 f"overwrite a non-rebuild page. Pass --force with a reason if this is intended.")

    a, b = summarize(cur), summarize(vis)
    print(f"  current  : {a}")
    print(f"  sidecar  : {b}")
    lost = [x for x in b["anchors"] if x not in a["anchors"]]
    gained = [x for x in a["anchors"] if x not in b["anchors"]]
    if lost:
        print(f"  → restore brings back marker(s) the rebuild dropped: {lost}")
    if gained:
        print(f"  ⚠ restore drops marker(s) only the rebuild had: {gained} — check these are "
              f"not real before proceeding")
    if args.dry_run:
        print("  (dry-run, nothing written)")
        return

    shutil.copy2(body, str(body) + ".ocr_rebuild")
    kept = [i for i in (vis.get("metadata", {}) or {}).get("issues", []) or []
            if not any(k in str(i) for k in STALE_ISSUE_MARKERS)]
    vis.setdefault("metadata", {})["issues"] = kept + [
        f"restored_from_vision_sidecar: OCR 重建的 spotcheck 未通过（协议#3 未满足），"
        f"已退回重建前的视觉转写；重建产物备份于 page_{args.page_num:03d}.json.ocr_rebuild；"
        f"evidence: {args.evidence}"]
    json.dump(vis, open(body, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    write_audit(book, {
        "task": "restore_vision",
        "chapter_id": args.chapter_id,
        "page": args.page_num,
        "replaced": a,
        "restored": b,
        "markers_recovered": lost,
        "markers_dropped": gained,
        "evidence": args.evidence,
    })
    print(f"✓ page {args.page_num} restored from vision sidecar "
          f"({a['paragraphs']}→{b['paragraphs']} paragraphs, {a['chars']}→{b['chars']} chars)")


if __name__ == "__main__":
    main()
