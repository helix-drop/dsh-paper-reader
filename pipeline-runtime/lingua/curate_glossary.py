#!/usr/bin/env python3
"""curate_glossary.py — 整合 master 母表与新分析候选，执行冲突消解与去噪，输出最终术语表

用法:
  curate_glossary.py --book <书名> [--min-freq 2] [--master <master术语表>] [--force]
  curate_glossary.py --book-dir <目录> [--min-freq 2] [--master <master术语表>] [--force]

输入:
  - Book/<书名>/translation/analysis/new_candidates.json 或 glossary.json（新提取候选）
  - lingua/glossaries/master_academic.json（母表权威术语）
  - Book/<书名>/translation/_src/*.md（原文语料）

输出:
  - Book/<书名>/glossary.json + translation/glossary_curation_report.md
  - Book/<书名>/translation/analysis/glossary.json（固化归档）

冲突消解与整理规则:
  1. 母表绝对优先（Master Dominance）：新词与母表冲突时，无条件沿用母表译名与类型，记录冲突覆盖日志；
  2. 保护母表词频：母表已有权威词只需在本文出现（freq >= 1）即保留，不被 min-freq 误杀；
  3. 新词准入门槛：新提取词汇必须满足 freq >= min-freq（默认2），排除一次性偶现词；
  4. 子串与人名碎片抑制：独立词频 standalone_freq < 1 的单字/单名片段剔除，防止破坏复合短语；
  5. 停用词与黑名单清洗：过滤法语/英语功能词、纯数字及 ≤2 字符噪音；
  6. 输出 LinguaGacha 规范格式。
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

BOOKS = (Path(__file__).resolve().parents[1] / "Book")
DEFAULT_MASTER = Path(__file__).resolve().parent / "glossaries" / "master_academic.json"

STOPWORDS = {
    "de", "d", "des", "du", "la", "le", "les", "un", "une", "par", "et", "ou", "en",
    "au", "aux", "ce", "se", "que", "qui", "sur", "dans", "pour", "pas", "plus",
    "fils", "juin", "l", "il", "elle", "on", "son", "sa", "ses", "mais", "avec",
    "sans", "sous", "entre", "the", "of", "and", "in", "to", "a", "an", "for",
    "is", "are", "was", "were", "it", "its", "by", "from", "at", "as", "or",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    scope = ap.add_mutually_exclusive_group(required=True)
    scope.add_argument("--book")
    scope.add_argument("--book-dir", type=Path)
    ap.add_argument("--min-freq", type=int, default=2)
    ap.add_argument("--master", type=Path, default=DEFAULT_MASTER)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    book_dir = args.book_dir if args.book_dir else BOOKS / args.book
    src_dir = book_dir / "translation" / "_src"
    out_path = book_dir / "glossary.json"
    archive_path = book_dir / "translation" / "analysis" / "glossary.json"
    report_path = book_dir / "translation" / "glossary_curation_report.md"

    if out_path.exists() and not args.force:
        sys.exit(f"✗ {out_path} 已存在（可能已人工修订），覆盖请加 --force")

    corpus = "\n".join(p.read_text(encoding="utf-8") for p in sorted(src_dir.glob("*.md"))) if src_dir.exists() else ""
    if not corpus:
        # 兜底找全文
        fulls = list(book_dir.glob("ai_convert/book/*/*-full.md")) + list(book_dir.glob("document/ai_convert/book/*/*-full.md"))
        if fulls:
            corpus = fulls[0].read_text(encoding="utf-8")

    def freq(term: str) -> int:
        pat = re.compile(r"(?<![\w'’])" + re.escape(term) + r"(?![\w])", re.IGNORECASE)
        return len(pat.findall(corpus))

    # 1. 加载母表
    master_map = {}
    master_matched = []
    if args.master.exists():
        raw_master = json.loads(args.master.read_text(encoding="utf-8"))
        for e in raw_master:
            src = str(e.get("src", "")).strip()
            dst = str(e.get("dst", "")).strip()
            if src and dst:
                key = src.lower()
                master_map[key] = {
                    "src": src,
                    "dst": dst,
                    "info": str(e.get("info", "理论概念")).strip(),
                    "from_master": True
                }
                # 检查在当前语料中是否出现
                f = freq(src)
                if f > 0:
                    entry = dict(master_map[key])
                    entry["_freq"] = f
                    master_matched.append(entry)

    # 2. 加载新候选
    new_cands = []
    cand_paths = [
        book_dir / "translation" / "analysis" / "new_candidates.json",
        book_dir / "translation" / "analysis" / "glossary.json"
    ]
    for cp in cand_paths:
        if cp.exists():
            try:
                data = json.loads(cp.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    new_cands = data
                    break
            except Exception:
                pass

    # 3. 拼合与冲突消解（母表优先）
    seen = set()
    uniq = []
    conflicts = []
    aligned_count = 0

    # 先放母表匹配项（确保权威译名占坑）
    for m in master_matched:
        k = m["src"].lower()
        if k not in seen:
            seen.add(k)
            uniq.append(m)

    # 再处理新分析提取的候选
    for c in new_cands:
        src = str(c.get("src", "")).strip()
        dst = str(c.get("dst", "")).strip()
        info = str(c.get("info", "理论概念")).strip()
        if not src or not dst:
            continue
        k = src.lower()
        if k in master_map:
            aligned_count += 1
            m = master_map[k]
            if m["dst"] != dst:
                # 记录冲突覆盖：新候选译名不同，强制沿用母表
                conflicts.append((src, dst, m["dst"]))
            # 若母表词尚未加入 uniq（比如之前 freq 计算边界略有出入），补入
            if k not in seen:
                seen.add(k)
                e = dict(m)
                e["_freq"] = freq(m["src"])
                uniq.append(e)
        else:
            if k not in seen:
                seen.add(k)
                uniq.append({
                    "src": src,
                    "dst": dst,
                    "info": info,
                    "from_master": False,
                    "_freq": freq(src)
                })

    # 多词候选（空格或连字符分隔），用于人名/短语碎片判断
    multi = [e["src"] for e in uniq if re.search(r"[ \-]", e["src"])]

    def standalone_freq(e) -> int:
        total = e["_freq"]
        for ms in multi:
            if ms.lower() == e["src"].lower():
                continue
            if re.search(r"(?<![\w'’])" + re.escape(e["src"]) + r"(?![\w])", ms, re.IGNORECASE):
                total -= freq(ms)
        return total

    kept = []
    dropped_junk = []
    dropped_rare = []
    dropped_frag = []
    new_adopted = []

    for e in uniq:
        s = e["src"]
        is_master = e.get("from_master", False)

        # 停用词、纯数字、超短
        if s.lower() in STOPWORDS or s.isdigit() or len(s) <= 2:
            dropped_junk.append(e)
            continue

        # 词频门禁：母表词在本文出现即保（>=1），新提取词必须 >= min_freq
        if is_master:
            if e["_freq"] < 1:
                dropped_rare.append(e)
                continue
        else:
            if e["_freq"] < args.min_freq:
                dropped_rare.append(e)
                continue

        # 碎片判断：不含空格/连字符的单词，若全部落在更长候选内且自身独立频次<1，则剔除
        if not re.search(r"[ \-]", s) and standalone_freq(e) < 1:
            dropped_frag.append(e)
            continue

        kept.append(e)
        if not is_master:
            new_adopted.append(e)

    kept.sort(key=lambda e: (-e.get("from_master", False), -e["_freq"]))

    out = [
        {
            "src": e["src"],
            "dst": e["dst"],
            "info": e.get("info", ""),
            "regex": False,
            "case_sensitive": False
        }
        for e in kept
    ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    formatted_json = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    out_path.write_text(formatted_json, encoding="utf-8")
    archive_path.write_text(formatted_json, encoding="utf-8")

    lines = [
        f"# {args.book or book_dir.name} 术语整理与冲突消解报告", "",
        f"- 母表命中 {len(master_matched)} 条，新分析候选 {len(new_cands)} 条 → 去重合并 {len(uniq)} 条 → **保留 {len(out)} 条**",
        f"- **母表权威对齐**: 共对齐 {aligned_count} 条，覆盖译名冲突 {len(conflicts)} 条",
        f"- **新增准入术语**: 新增采纳 {len(new_adopted)} 条高频有效术语",
        f"- **过滤剔除**: 停用词/数字/超短 {len(dropped_junk)} 条、低频(<{args.min_freq}) {len(dropped_rare)} 条、短语碎片 {len(dropped_frag)} 条",
        "",
    ]
    if conflicts:
        lines += ["## 译名冲突消解记录（母表权威强制覆盖）", ""]
        for s, old, new in conflicts:
            lines.append(f"- `[冲突覆盖]` **{s}**: 放弃新分析建议「{old}」→ 沿用母表权威译名「**{new}**」")
        lines.append("")

    lines += ["## 核心高频术语前 40 条（按词频排序）", ""]
    for e in kept[:40]:
        tag = "[母表]" if e.get("from_master") else "[新词]"
        lines.append(f"- {e['_freq']:>4}× {tag} **{e['src']}** → {e['dst']} ({e.get('info', '')})")

    if new_adopted:
        lines += ["", f"## 新增有效术语抽样（前 20 条，供审校参考）", ""]
        for e in new_adopted[:20]:
            lines.append(f"- {e['_freq']:>4}× **{e['src']}** → {e['dst']} ({e.get('info', '')})")

    if dropped_frag:
        lines += ["", "## 剔除的子串/人名碎片（防止切碎复合短语）", ""]
        for e in dropped_frag[:25]:
            lines.append(f"- {e['src']} ({e['dst']})")

    if dropped_junk:
        lines += ["", "## 剔除的黑名单与噪音项", ""]
        for e in dropped_junk[:20]:
            lines.append(f"- {e['src']} → {e['dst']}")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"✓ 术语整理完成: 保留 {len(out)} 条 → {out_path}")
    print(f"  消解冲突 {len(conflicts)} 条，采纳新词 {len(new_adopted)} 条")
    print(f"  详细对齐审计报告 → {report_path}")


if __name__ == "__main__":
    main()
