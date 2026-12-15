#!/usr/bin/env python3
"""Marker 预扫描校准（Phase 3 A面 3.A2）。

从双 OCR 底本提取本章 body 页范围内的上标 marker 候选，与 NOTES 预收集得到的
权威预期集合对账，输出三个指标（coverage / dup_ratio / noise）与双通路判定：

  PASS → 通路一：输出按页 hints，编排者附进 BODY delegate context
  FAIL → 通路二：不附 hints，仅保留章末集合对账 + 定向修复

硬边界：本脚本只产提示与指标。任何情况下都不允许基于 OCR 候选自动插入、
改号、改写 marker——那是旧项目 gap_recovery 放大错误的教训。

用法:
  python3 marker_prescan.py <book_dir> --chapter 001 \
      [--min-coverage 0.6] [--max-dup 1.3] [--max-noise 0.05]

前置: ai_convert/edits/notes/chapter_NNN.json 必须已由 NOTES delegate 生成。
"""

import argparse
import json
import re
import sys
from pathlib import Path
from marker_evidence import prescan_policy, atomic_json, file_hash, digest

SUP_CHARS = "¹²³⁴⁵⁶⁷⁸⁹⁰"
SUP_MAP = str.maketrans(SUP_CHARS, "1234567890")

# 只认显式上标形态；不做"词尾裸数字"这类高噪声猜测
CANDIDATE_PATTERNS = [
    re.compile(r"[" + SUP_CHARS + r"]{1,3}"),                 # unicode 上标
    re.compile(r"\$\s*\^?\{\s*(\d{1,3})\s*\}\s*\$"),          # $^{N}$ / $ ^{N} $
    re.compile(r"(?<!\$)\^\{(\d{1,3})\}"),                     # 裸 ^{N}
    re.compile(r"<sup>(\d{1,3})</sup>"),                       # <sup>N</sup>（纯数字；<sup>e</sup> 序数自然排除）
]


def page_text(page: dict) -> str:
    parts = [page.get("markdown", "") or ""]
    fn = page.get("footnotes", "")
    if fn:
        parts.append(str(fn))
    fb = page.get("fnBlocks", "")
    if fb:
        parts.append(json.dumps(fb, ensure_ascii=False) if not isinstance(fb, str) else fb)
    return "\n".join(parts)


def extract_candidates(text: str) -> list[tuple[int, str]]:
    """返回 [(编号, 上下文)]，按文中出现顺序。"""
    hits = []
    for pat in CANDIDATE_PATTERNS:
        for m in pat.finditer(text):
            raw = m.group(1) if m.groups() else m.group(0)
            num_str = raw.translate(SUP_MAP)
            if not num_str.isdigit():
                continue
            n = int(num_str)
            ctx = text[max(0, m.start() - 30):m.end() + 8].replace("\n", " ").strip()
            hits.append((m.start(), n, ctx))
    hits.sort(key=lambda h: h[0])
    return [(n, ctx) for _, n, ctx in hits]


def load_expected(notes_path: Path) -> set[int]:
    data = json.loads(notes_path.read_text())
    expected = set()
    for d in data.get("definitions", []):
        if d.get("kind") != "endnote_num":
            continue
        num = str(d.get("displayed_number", "")).strip().rstrip(".")
        if num.isdigit():
            expected.add(int(num))
    return expected


def body_pages(chapter: dict) -> list[int]:
    pages = list(range(chapter["start_page"], chapter["end_page"] + 1))
    np_ = chapter.get("note_pages")
    if np_:
        # note_pages[0] may be a transition page: upper half still body,
        # lower half starts endnotes. Keep it in body scan range so the
        # BODY Worker can process the body portion and the transition branch
        # can decide how to split. Pure note pages after [0] are excluded.
        note_set = set(range(np_[0] + 1, np_[1] + 1))
        pages = [p for p in pages if p not in note_set]
    return pages


def scan_engine(raw_path: Path, pages: list[int], expected: set[int]) -> dict:
    by_bp = {p["bookPage"]: p for p in json.loads(raw_path.read_text())["pages"]}
    per_page: dict[int, list[tuple[int, str]]] = {}
    seq: list[int] = []  # 页序展开的候选编号序列（仅 in-range，用于单调性）
    total = 0
    out_of_range = 0
    max_ok = max(expected) if expected else 0
    for bp in pages:
        page = by_bp.get(bp)
        if not page:
            continue
        cands = [(n, ctx) for n, ctx in extract_candidates(page_text(page)) if n <= max(999, max_ok * 3)]
        if not cands:
            continue
        per_page[bp] = cands
        for n, _ in cands:
            total += 1
            if n in expected:
                seq.append(n)
            else:
                out_of_range += 1
    unique = {n for cs in per_page.values() for n, _ in cs}
    matched = unique & expected
    inversions = sum(1 for a, b in zip(seq, seq[1:]) if b < a)
    coverage = len(matched) / len(expected) if expected else 0.0
    dup_ratio = total / len(unique) if unique else 0.0
    noise = (out_of_range + inversions) / total if total else 0.0
    return {
        "coverage": round(coverage, 3),
        "dup_ratio": round(dup_ratio, 3),
        "noise": round(noise, 3),
        "total_candidates": total,
        "unique_candidates": len(unique),
        "matched": sorted(matched),
        "missing": sorted(expected - unique),
        "out_of_range": out_of_range,
        "inversions": inversions,
        "per_page": per_page,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Marker 预扫描校准（双通路判定）")
    ap.add_argument("book_dir")
    ap.add_argument("--chapter", required=True)
    ap.add_argument("--refresh", action="store_true", help="Archive the previous prescan before regeneration")
    ap.add_argument("--min-coverage", type=float, default=0.60)
    ap.add_argument("--max-dup", type=float, default=1.30)
    ap.add_argument("--max-noise", type=float, default=0.05)
    args = ap.parse_args()

    book = Path(args.book_dir)
    out_dir = book / "ai_convert"
    target = out_dir / "edits" / "prescan" / f"chapter_{args.chapter}.json"
    if target.exists() and not args.refresh:
        print("ERROR: prescan exists; use --refresh to archive and regenerate")
        return 2
    if not prescan_policy(book):
        print("SKIP: book policy forbids marker hints")
        return 0
    notes_path = out_dir / "edits" / "notes" / f"chapter_{args.chapter}.json"
    if not notes_path.exists():
        print(f"ERROR: {notes_path} 不存在——先完成 NOTES 预收集（3.A1）再校准", file=sys.stderr)
        return 2

    chapters = json.loads((out_dir / "chapters.json").read_text())
    chapter = next((c for c in chapters if c["id"] == args.chapter), None)
    if chapter is None:
        print(f"ERROR: chapters.json 中无 id={args.chapter}", file=sys.stderr)
        return 2

    expected = load_expected(notes_path)
    if not expected:
        print("ERROR: notes JSON 中没有 endnote_num 定义——本章无需预扫描（或预收集失败）", file=sys.stderr)
        return 2

    pages = body_pages(chapter)
    engines = {}
    for name, fname in [("paddle", "raw_pages_paddle.json"), ("mineru", "raw_pages_mineru.json")]:
        raw = book / fname
        if raw.exists():
            engines[name] = scan_engine(raw, pages, expected)

    if not engines:
        print("ERROR: 找不到任何 raw_pages_*.json", file=sys.stderr)
        return 2

    def passes(m: dict) -> bool:
        return (m["coverage"] >= args.min_coverage
                and m["dup_ratio"] <= args.max_dup
                and m["noise"] <= args.max_noise)

    passing = {k: v for k, v in engines.items() if passes(v)}
    # 通路一用 coverage 最高的达标引擎
    best = max(passing, key=lambda k: passing[k]["coverage"]) if passing else None
    verdict = "PASS" if best else "FAIL"

    hints = {}
    if best:
        for bp, cands in engines[best]["per_page"].items():
            page_hints = [{"anchor": f"[^{n}]", "context": ctx}
                          for n, ctx in cands if n in expected]
            if page_hints:
                hints[str(bp)] = page_hints

    result = {
        "schema_version": 2,
        "source_hashes": {fname: file_hash(book / fname)
                          for fname in ("raw_pages_paddle.json", "raw_pages_mineru.json")
                          if (book / fname).exists()},
        "notes_sha256": file_hash(notes_path),
        "chapter_id": args.chapter,
        "expected_count": len(expected),
        "expected_max": max(expected),
        "thresholds": {"min_coverage": args.min_coverage,
                       "max_dup": args.max_dup, "max_noise": args.max_noise},
        "engines": {k: {kk: vv for kk, vv in v.items() if kk != "per_page"}
                    for k, v in engines.items()},
        "verdict": verdict,
        "hint_engine": best,
        "hints": hints,
    }

    prescan_dir = out_dir / "edits" / "prescan"
    prescan_dir.mkdir(parents=True, exist_ok=True)
    out_path = prescan_dir / f"chapter_{args.chapter}.json"
    if out_path.exists():
        previous = json.loads(out_path.read_text())
        archive = prescan_dir / "history" / f"chapter_{args.chapter}-{digest(previous)}.json"
        if not archive.exists():
            atomic_json(archive, previous)
    atomic_json(out_path, result)

    print(f"chapter {args.chapter}: expected {len(expected)} markers (1..{max(expected)})")
    for name, m in engines.items():
        flag = "✓" if passes(m) else "✗"
        print(f"  [{name}] {flag} coverage={m['coverage']:.0%} dup_ratio={m['dup_ratio']:.2f} "
              f"noise={m['noise']:.2%} (missing: {m['missing']})")
    print(f"verdict: {verdict}"
          + (f" → 通路一（hints from {best}，{sum(len(v) for v in hints.values())} 条，按页写入 {out_path}）"
             if best else f" → 通路二（不使用 hints；依赖章末集合对账 + 定向修复）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
