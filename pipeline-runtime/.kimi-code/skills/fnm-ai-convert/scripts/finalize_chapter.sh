#!/bin/bash
# 章末收尾一条命令：verify → assemble → 章间 gate。
# 设计动机：编排者曾两次在"派发后等待"或"分步收尾"中断头（回合终止陷阱/预算耗尽），
# 把纯脚本收尾压缩为单命令可将断头面降到最低。
# 用法: finalize_chapter.sh <book_dir> <chapter_id> [next_chapter_id]
set -o pipefail
BOOK="$1"; CH="$2"; NEXT="$3"
S="$(dirname "$0")"
[ -z "$BOOK" ] || [ -z "$CH" ] && { echo "usage: finalize_chapter.sh <book_dir> <chapter_id> [next_id]"; exit 2; }

echo "── resymbol editor_symbol anchors ──"
python3 "$S/resymbol_chapter.py" "$BOOK" "$CH" || exit 1

echo "── verify --chapter $CH ──"
python3 "$S/verify_page_json.py" "$BOOK" --chapter "$CH" || { echo "✗ verify 未通过，须由编排者查 OCR 核对后修复"; exit 1; }

echo "── assemble ──"
python3 "$S/assemble_chapter.py" "$BOOK" --chapter "$CH" || exit 1

echo "── verify_output (md 层硬检查) ──"
# md 层阻断项（经普查校准、近零误报）：duplicate_chapter_title / header_residue。
# 其余类别（suspicious_short_def 等）误报率高，只报告不阻断。
VO_OUT=$(python3 "$S/verify_output.py" "$BOOK/ai_convert/chapters" 2>&1)
VO_BAD=$(echo "$VO_OUT" | awk -v ch="${CH}-" '
  /^--- / { f=$2 }
  /duplicate_chapter_title|header_residue/ && index(f, ch) == 1 { print }
')
if [ -n "$VO_BAD" ]; then
  echo "✗ md 层硬检查未通过（须由编排者修复后重跑）:"
  echo "$VO_BAD"
  exit 1
fi

if [ -n "$NEXT" ]; then
  echo "── gate → chapter $NEXT ──"
  python3 "$S/gate_check.py" "$BOOK" --phase 3 --chapter "$NEXT" || exit 1
fi
echo "✓ chapter $CH finalized"
