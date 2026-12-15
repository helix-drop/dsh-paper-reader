#!/bin/bash
# 全书收尾单命令:gate 3c → verify --all → verify_output → assemble_book。
# 与 finalize_chapter.sh 同理:纯脚本收尾压缩为单命令,消除分步断头面。
# 全书单文件 <书名>-full.md(含目录头)由 assemble_book 必产出,无需加 flag。
# 每步输出同时写入 ai_convert/verify_report.txt(Phase 4 规定产物;
# 此前只走 stdout 从未落盘,2026-07-17 补上)。
# 用法: finalize_book.sh <book_dir> [--title "书名"] [--allow-partial]
set -o pipefail
BOOK="$1"; shift
S="$(dirname "$0")"
[ -z "$BOOK" ] && { echo "usage: finalize_book.sh <book_dir> [--title X] [--allow-partial]"; exit 2; }

REPORT="$BOOK/ai_convert/verify_report.txt"
{
  echo "# verify_report — $(date '+%Y-%m-%d %H:%M:%S %z')"
  echo "# book: $BOOK"
  echo
} > "$REPORT"

run_step() {
  local label="$1"; shift
  echo "── $label ──" | tee -a "$REPORT"
  "$@" 2>&1 | tee -a "$REPORT"
  return "${PIPESTATUS[0]}"
}

run_step "gate 3c(全章完成 + provenance + 报告清零)" \
  python3 "$S/gate_check.py" "$BOOK" --phase 3c || exit 1

run_step "verify --all(全书章级校验)" \
  python3 "$S/verify_page_json.py" "$BOOK" --all || { echo "✗ 全书 verify 未通过" | tee -a "$REPORT"; exit 1; }

run_step "verify_output(装配 md 质量扫描)" \
  python3 "$S/verify_output.py" "$BOOK/ai_convert/chapters/" --logs "$BOOK/ai_convert/logs" || {
  echo "⚠ verify_output 有残留项——按 Phase 4 §4.1.2 归零后重跑" | tee -a "$REPORT"; exit 1; }

run_step "assemble_book" \
  python3 "$S/assemble_book.py" "$BOOK" "$@" || exit 1
echo "✓ book finalized" | tee -a "$REPORT"
