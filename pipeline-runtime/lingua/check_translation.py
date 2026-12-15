#!/usr/bin/env python3
"""check_translation.py — LinguaGacha 逐行 MD 译文的译后校验与双语对照生成

LinguaGacha 的 MD 处理是逐行翻译且行序不变，因此原文与译文可按行号一一对应。
本脚本利用这一点做校验，并可选生成双语对照版：
  0. 脚注完整性：单文件内定义 id 不得重复、正文标记必须有定义（❌）
  1. 行数 parity：每个文件原文/译文行数必须一致（❌）
  2. 脚注标记 parity：每行 [^...] 标记的多重集必须一致（❌）
  3. 标题层级 parity：行首 # 数量必须一致（⚠️）
  4. 疑似未翻译：非空、含字母、非纯标记的行,译文与原文完全相同（⚠️）
  5. 疑似截断：长行译文长度比显著低于全书中位数且句子数减少（⚠️，阈值按语料自标定）
  6. 方括号 parity：脚注标记以外的 [ ] 数量不一致，多为引注 [1809/2005] 被模型改写（⚠️）

双语对照版额外规则：目录中的成对 [[#标题]] 链接合并为指向"译文 | 原文"
合并标题的单条链接（Obsidian 中标题内竖线须转义）。

用法:
  check_translation.py --src-dir <原文目录> --dst-dir <译文目录> \
      [--report <报告.md>] [--bilingual-dir <对照版目录>]
"""

import argparse
import re
import statistics
import sys
import unicodedata
from collections import Counter
from pathlib import Path

FOOTNOTE_RE = re.compile(r"\[\^[^\]]+\]|\[footnote-\d+\]")
HEADING_RE = re.compile(r"^(#{1,6})\s")

LETTER_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")
MARKER_ONLY_RE = re.compile(r"^[\s#>\*\-\[\]\^:.\d]*$")
SRC_SENT_RE = re.compile(r"[.!?…]+[»\"')\]]*\s|[.!?…]+$")
DST_SENT_RE = re.compile(r"[。！？…]+[”’）』\]]*")
CITATION_RE = re.compile(r"\[[^\]]*\d[^\]]*\]")
WIKILINK_RE = re.compile(r"\[\[[^\]]+\]\]")
DIGIT_RUN_RE = re.compile(r"\d{3,}")
LONG_LINE = 200  # 截断检测只看这个长度以上的行
STD_FNDEF_RE = re.compile(r"^\[\^([^\]]+)\]:")
CUSTOM_FNDEF_RE = re.compile(r"^\[footnote-(\d+)\]\\(\S+)")
MARKER_RE = re.compile(r"\[\^([^\]]+)\]")
HEADING_TOC_RE = re.compile(r"^- \[\[#(.+)\]\](.*)$")


def check_footnote_integrity(lines, label):
    """单文件脚注完整性：定义 id 不得重复；正文标记必须有对应定义。

    重复定义多由"分章锚点未命名空间化就拼成单文件"造成（Markdown/Obsidian
    的脚注 id 全文唯一，冲突后跳转全部错位）。自定义页下注块
    [footnote-P]\\L 由 FNM Notes 插件渲染，对应标记是 [^pP_L] 或其
    命名空间变体 [^cNNN-pP_L]，不计入缺失。
    """
    errs = []
    std_defs = [m.group(1) for l in lines if (m := STD_FNDEF_RE.match(l))]
    dups = sorted(a for a, c in Counter(std_defs).items() if c > 1)
    if dups:
        errs.append(f"{label}脚注定义 id 重复: {dups[:5]}{'…' if len(dups) > 5 else ''}"
                    f"（分章锚点未命名空间化即拼接所致，禁止发布）")
    customs = {(int(m.group(1)), m.group(2)) for l in lines
               if (m := CUSTOM_FNDEF_RE.match(l))}

    def has_def(anchor):
        if anchor in std_defs:
            return True
        pm = re.search(r"(?:^|-)p0*(\d+)_(.+)$", anchor)
        return bool(pm) and (int(pm.group(1)), pm.group(2)) in customs

    missing = set()
    for l in lines:
        if STD_FNDEF_RE.match(l) or CUSTOM_FNDEF_RE.match(l):
            continue
        for a in MARKER_RE.findall(l):
            if not has_def(a):
                missing.add(a)
    if missing:
        errs.append(f"{label}脚注标记缺定义: {sorted(missing)[:5]}"
                    f"{'…' if len(missing) > 5 else ''}")
    return errs



def pair_files(src_dir: Path, dst_dir: Path):
    """按文件名配对原文与译文。译文名可能带语言后缀，按 stem 前缀模糊匹配。"""
    pairs, missing = [], []
    dst_files = sorted(dst_dir.rglob("*.md"))
    for src in sorted(src_dir.rglob("*.md")):
        stem = src.stem
        match = None
        for dst in dst_files:
            if dst.stem == stem or dst.stem.startswith(stem + ".") or dst.stem.startswith(stem + "_"):
                match = dst
                break
        if match:
            pairs.append((src, match))
        else:
            missing.append(src)
    return pairs, missing


def corpus_median_ratio(pairs) -> float:
    """全语料长行的 len(译)/len(原) 中位数，用于截断检测自标定。"""
    ratios = []
    for src, dst in pairs:
        s_lines = src.read_text(encoding="utf-8").splitlines()
        d_lines = dst.read_text(encoding="utf-8").splitlines()
        for s, d in zip(s_lines, d_lines):
            if len(s) >= LONG_LINE and s.strip() != d.strip():
                ratios.append(len(d) / len(s))
    return statistics.median(ratios) if len(ratios) >= 20 else 0.0


def read_lines(p: Path) -> list:
    """读取并去掉尾部空行——LinguaGacha 写出的译文不带尾空行,原文常带,
    这个 writer 特性会造成假性的行数差 1。"""
    lines = p.read_text(encoding="utf-8").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def check_pair(src: Path, dst: Path, median_ratio: float = 0.0):
    """返回 (hard_errors, warnings)，均为描述字符串列表。"""
    hard, warn = [], []
    s_lines = read_lines(src)
    d_lines = read_lines(dst)
    # 0. 单文件脚注完整性（原文/译文各自独立检查，先于逐行 parity）
    hard.extend(check_footnote_integrity(s_lines, "原文"))
    hard.extend(check_footnote_integrity(d_lines, "译文"))
    if len(s_lines) != len(d_lines):
        hard.append(f"行数不一致: 原文 {len(s_lines)} 行, 译文 {len(d_lines)} 行")
        return hard, warn
    for i, (s, d) in enumerate(zip(s_lines, d_lines), 1):
        s_fn = sorted(FOOTNOTE_RE.findall(s))
        d_fn = sorted(FOOTNOTE_RE.findall(d))
        if s_fn != d_fn:
            hard.append(f"L{i} 脚注标记不一致: {s_fn} → {d_fn}")
        s_h = HEADING_RE.match(s)
        d_h = HEADING_RE.match(d)
        if bool(s_h) != bool(d_h) or (s_h and d_h and s_h.group(1) != d_h.group(1)):
            warn.append(f"L{i} 标题层级不一致: {s[:40]!r} → {d[:40]!r}")
        if s.strip() and not d.strip():
            hard.append(f"L{i} 译文为空行但原文非空: {s[:60]!r}")
        elif (
            s.strip() == d.strip()
            and LETTER_RE.search(s)
            and not MARKER_ONLY_RE.match(s)
            and len(s.strip()) > 2
        ):
            warn.append(f"L{i} 疑似未翻译: {s.strip()[:60]!r}")
        elif s.strip() != d.strip():
            # 疑似截断：长行 + 长度比显著偏低 + 译文句子数减少（阈值按语料中位数自标定）
            if median_ratio and len(s) >= LONG_LINE:
                ratio = len(d) / len(s)
                if ratio < median_ratio * 0.85:
                    ss = len(SRC_SENT_RE.findall(s))
                    ds = len(DST_SENT_RE.findall(d))
                    if ds < ss - 1:
                        warn.append(
                            f"L{i} 疑似截断/漏译: 长度比 {ratio:.2f}"
                            f"(全书中位 {median_ratio:.2f}), 句数 {ss}→{ds}, 请对照尾部"
                        )
            # Obsidian 双链的链接目标(| 前的部分)必须保留,翻译即断链;
            # [[目标|译名]] 别名形式合法。[[#…]] 文内标题链接豁免：其目标随标题
            # 一起翻译属预期行为,发布时由 publish-book 按位置重新对齐。
            s_wl = sorted(w[2:-2].split("|")[0] for w in WIKILINK_RE.findall(s)
                          if not w[2:-2].split("|")[0].startswith("#"))
            d_wl = sorted(w[2:-2].split("|")[0] for w in WIKILINK_RE.findall(d)
                          if not w[2:-2].split("|")[0].startswith("#"))
            if s_wl != d_wl:
                hard.append(f"L{i} 双链目标被改写(断链): {s_wl} → {d_wl}")
            # 方括号引注中的年份/页码数字串(≥3位)必须保留;
            # [1800]→[1800年] 属正常翻译不报,[1809/2005]→[1809] 丢数字才报
            s_body = WIKILINK_RE.sub("", FOOTNOTE_RE.sub("", s))
            d_body = WIKILINK_RE.sub("", FOOTNOTE_RE.sub("", d))
            s_cit = sorted(sum((DIGIT_RUN_RE.findall(g) for g in CITATION_RE.findall(s_body)), []))
            d_cit = sorted(sum((DIGIT_RUN_RE.findall(g) for g in CITATION_RE.findall(d_body)), []))
            if s_cit != d_cit:
                warn.append(f"L{i} 引注数字串不一致: {s_cit} → {d_cit}")
    return hard, warn


def strip_width(text: str) -> str:
    return text.strip()


def build_bilingual(pairs, out_dir: Path):
    """生成双语对照版：普通行 = 原文段 + 译文段；标题行 = 译文 | 原文 合一行。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    for src, dst in pairs:
        s_lines = read_lines(src)
        d_lines = read_lines(dst)
        if len(s_lines) != len(d_lines):
            continue  # 行数不一致的文件先修复再生成
        fndef_re = re.compile(r"^\[\^[^\]]+\]:\s*")
        out = []
        for s, d in zip(s_lines, d_lines):
            if not s.strip():
                continue  # 空行由每组后的统一空行提供
            if s.strip() == d.strip():
                out.append(s)
            elif HEADING_RE.match(s) and HEADING_RE.match(d):
                level = HEADING_RE.match(d).group(1)
                s_title = HEADING_RE.sub("", s).strip()
                d_title = HEADING_RE.sub("", d).strip()
                out.append(f"{level} {d_title} | {s_title}")
            elif fndef_re.match(s) and fndef_re.match(d):
                # 脚注定义:译文为主,原文作缩进续行挂在同一条脚注下,避免重复标签
                out.append(d)
                out.append(f"    {fndef_re.sub('', s)}")
            else:
                sm = HEADING_TOC_RE.match(s.strip())
                dm = HEADING_TOC_RE.match(d.strip())
                if sm and dm and sm.group(2) == dm.group(2):
                    # 目录项：双语版章标题合并为 "译文 | 原文"，[[#译文]] 与
                    # [[#原文]] 都断链；合并为指向合并标题的单条（Obsidian 中
                    # 标题里的竖线须转义为 \|）
                    out.append(f"- [[#{dm.group(1)} \\| {sm.group(1)}]]{dm.group(2)}")
                else:
                    out.append(s)
                    out.append("")
                    out.append(d)
            out.append("")
        (out_dir / src.name).write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")


def markdown_blocks(text):
    """Conservative structural blocks; multiline paragraphs are one unit."""
    lines=text.splitlines(); out=[]; i=0
    while i<len(lines):
        if not lines[i].strip(): i+=1; continue
        start=i; first=lines[i]; fence=re.match(r"^\s*(`{3,}|~{3,})",first)
        kind="heading" if HEADING_RE.match(first) else "footnote" if STD_FNDEF_RE.match(first) else "quote" if first.startswith(">") else "list" if re.match(r"^\s*(?:[-+*]|\d+[.)])\s",first) else "paragraph"
        if fence:
            kind="code"; i+=1
            while i<len(lines) and not re.match(r"^\s*"+re.escape(fence[1][0])+"{"+str(len(fence[1]))+r",}\s*$",lines[i]): i+=1
            if i<len(lines): i+=1
        elif kind=="heading": i+=1
        else:
            i+=1
            while i<len(lines) and lines[i].strip() and not HEADING_RE.match(lines[i]) and not STD_FNDEF_RE.match(lines[i]) and not re.match(r"^\s*(`{3,}|~{3,})",lines[i]): i+=1
        raw="\n".join(lines[start:i]); level=len(first.split()[0]) if kind=="heading" else None
        if kind=="paragraph" and re.search(r"\n\s*\|?\s*:?-{3,}",raw): kind="table"
        out.append((kind,level,raw))
    return out

def check_pair_blocks(src, dst):
    source=src.read_text(encoding="utf-8");target=dst.read_text(encoding="utf-8")
    a=markdown_blocks(source);b=markdown_blocks(target)
    hard=check_footnote_integrity(source.splitlines(),"原文")+check_footnote_integrity(target.splitlines(),"译文");warn=[]
    if len(a)!=len(b): hard.append(f"块数不一致: 原文 {len(a)} 块, 译文 {len(b)} 块"); return hard,warn
    for i,((ak,al,at),(bk,bl,bt)) in enumerate(zip(a,b),1):
        if (ak,al)!=(bk,bl): hard.append(f"块{i} 类型或标题层级变化")
        if sorted(FOOTNOTE_RE.findall(at))!=sorted(FOOTNOTE_RE.findall(bt)): hard.append(f"块{i} 脚注标记变化")
        image_pattern=r"!\[[^\]]*\]\(([^)]+)\)|!\[\[([^\]]+)\]\]"
        if sorted(re.findall(image_pattern,at))!=sorted(re.findall(image_pattern,bt)): hard.append(f"块{i} 附件路径变化")
        if at==bt and LETTER_RE.search(at) and ak not in ("code",): warn.append(f"块{i} 疑似未翻译")
    return hard,warn

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src-dir", required=True, type=Path)
    ap.add_argument("--dst-dir", required=True, type=Path)
    ap.add_argument("--report", type=Path)
    ap.add_argument("--bilingual-dir", type=Path)
    ap.add_argument("--mode", choices=["lines", "blocks"], default="lines", help="blocks: multiline paragraph correspondence for MD_V2")
    args = ap.parse_args()
    if args.mode == "blocks" and args.bilingual_dir:
        ap.error("块模式双语产物请使用统一工作台发布入口，不能套用逐行装配器")

    pairs, missing = pair_files(args.src_dir, args.dst_dir)
    median_ratio = corpus_median_ratio(pairs)
    lines = ["# 译文校验报告", ""]
    total_hard = 0
    for src in missing:
        lines.append(f"## {src.name}")
        lines.append("- **缺少对应译文文件**")
        lines.append("")
        total_hard += 1
    for src, dst in pairs:
        hard, warn = check_pair_blocks(src, dst) if args.mode == "blocks" else check_pair(src, dst, median_ratio)
        total_hard += len(hard)
        status = "✅" if not hard and not warn else ("❌" if hard else "⚠️")
        lines.append(f"## {status} {src.name}")
        for h in hard:
            lines.append(f"- ❌ {h}")
        for w in warn:
            lines.append(f"- ⚠️ {w}")
        if not hard and not warn:
            lines.append("- 通过")
        lines.append("")

    report = "\n".join(lines)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report, encoding="utf-8")
        print(f"报告已写入 {args.report}")
    else:
        print(report)

    if args.bilingual_dir:
        build_bilingual(pairs, args.bilingual_dir)
        print(f"双语对照版已写入 {args.bilingual_dir}")

    sys.exit(1 if total_hard else 0)


if __name__ == "__main__":
    main()
