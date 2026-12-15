#!/usr/bin/env python3
"""章级分诊：把"有程序可验证证据"的缺陷自动修掉，其余升级给人工视觉确认。

**适用范围是通用的**，不限于某本书或某种版式。这些缺陷在任何脚注书都会出现，
只是竖排 CJK 书版面更难、把它们同时放大了（民困愁城 ch001-003 实测）。

自动处理（每类都必须有程序可验证的证据，否则不动）：
  A. 正文残留印刷上标字形（"引子⁴⁰"）而没转成 [^40] 锚点
     证据：该字形就在正文里，且该 anchor 在 notes 有定义、在 body 无引用。
  B. 段落 continues_* 标志错配
     证据：上页末段不以句末标点收尾（未完句），或两侧文本拼接后在 OCR 中可查得。
     仅在证据明确时改；模棱两可一律升级。
  C. paragraph_summary 与 paragraphs[] 算术不符
     证据：纯算术；且该页体量/覆盖率正常（分段本身没被质疑）时才重算。

升级人工（需要看页图，工具只给证据与待确认命令，绝不代劳）：
  D. 脚注定义被当成正文段落（body 多一段、notes 少一条）
  E. 注号连续性缺口（两边都缺）
  F. 定义只在 OCR、body 里没有（需按《OCR 重建协议》计数视觉失败后再定）

用法:
    python3 triage_chapter.py <book_dir> <chapter_id>            # 只报告
    python3 triage_chapter.py <book_dir> <chapter_id> --apply    # 执行 A/B/C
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

SUP = {"0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
       "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹"}
SENT_END = "。！？；」』）】….!?;\"'»)]"
# 真正的句子终止符。SENT_END 里的 」』）】 只是**闭合括号**：句子可以在括号收尾
# 之后照常往下走（ch023 p336「…性別化（男女有別）」＋ p337「的、少反思的」是同
# 一句）。把闭合括号当句号，会让连续性判断反向出错——而且是"门禁通过了但状态是
# 错的"这种最危险的方式。判定收句时先剥掉尾部闭合括号，再看剩下的最后一个字。
#
# ⚠ **必须含西文标点**。这套规则最初只按中文标点写，在 8 本西文/法文书上回归时
# 一次性误报 621 处——每一处的末尾都是 ASCII 句点（'s.' 'e.' ').' 'n.'），因为
# ASCII '.' 不在终止符里，于是每个正常收尾的英/法文段落都被判成"未完句"。
# 法语的 » 同理不在闭合括号里。这类规则天生要跨语种，写死中文标点就是埋雷。
_TERMINATORS = "。！？；….!?;"
_CLOSERS = "」』）】〉》”’\"'»)]}"


_TRAILING_CITATION = re.compile(r"(?:[（(][^（()）]{0,60}[）)]|\[\^[^\]]+\])\s*$")


def starts_new_sentence(text):
    """Whether `text` looks like the start of a fresh sentence.

    Needed because the previous paragraph's ending is sometimes genuinely
    ambiguous: 「…dans le texte »」 and 「…性別化（男女有別）」 are structurally
    identical — a closer with no terminator before it — yet the first closes a
    sentence and the second does not. The distinguishing evidence is on the
    *other* side: French/English resume with a capital, while 「的、少反思的」
    cannot begin a sentence. Latin script carries case, so use it; CJK does not,
    so report no evidence and let the caller's other checks decide.
    """
    # 空白与引号要一起反复剥：先剥引号再剥空白会停在 '« La folie »' 的那个空格上，
    # 首字符成了空格，大写线索就丢了。
    t = re.sub(r"^[\s　「『（(《〈“‘\"'«\[]+", "", text or "")
    if not t:
        return False
    return t[0].isupper() or t[0].isdigit()


def ends_sentence(text):
    """Whether `text` really closes a sentence.

    Trailing parenthetical citations and anchors are transparent: the sentence's
    real terminator sits *before* them. 「…乳房。（Narcissism 246）」 is closed;
    「…性別化（男女有別）」 is not — and only stripping the whole parenthetical
    tells them apart (stripping just the bracket leaves a digit either way).
    """
    t = (text or "").rstrip()
    while True:
        stripped = _TRAILING_CITATION.sub("", t).rstrip()
        if stripped == t:
            break
        t = stripped
    t = t.rstrip(_CLOSERS)
    return bool(t) and t[-1] in _TERMINATORS


# ── OCR 形态判据（原属 insert_marker.py，该工具已停用；这两个函数**只读**，
# triage 的检测报告需要它们来区分"上标"与"普通数字/括号引注"）
SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")

def _norm(s):
    return re.sub(r"[\s　]+", "", s or "")


def _flatten_sup(s):
    """Fold every way OCR writes a superscript into a bare number: $^{199}$, ^199, ¹⁹⁹."""
    s = re.sub(r"\$\^\{?(\d+)\}?\$", r"\1", s or "")
    s = re.sub(r"\^\{?(\d+)\}?", r"\1", s)
    return s.translate(SUP_DIGITS)


def ocr_number_form(book_dir, page_num, after_text, number):
    """How the OCR writes `number` right after `after_text`: 'sup' | 'paren' | 'plain' | None.

    For the parenthesised case it returns ('paren', '<verbatim>') so the caller
    can restore exactly what the source shows, brackets included.

    `ocr_supports` deliberately folds every encoding together — it only asks
    whether the number is present. Telling a superscript apart from a
    parenthesised citation needs the opposite: keep the encodings distinct.
    Without that distinction a cross-reference like 「參見註腳166」 looks exactly
    like a real anchor, because the flattened forms are identical.
    """
    probe = _norm(after_text)[-10:]
    if not probe:
        return None
    best = None
    for src in OCR_SOURCES:
        p = Path(book_dir) / src
        if not p.exists():
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for page in data.get("pages", []):
            if int(page.get("bookPage", -1)) != page_num:
                continue
            raw = _norm(page.get("markdown", ""))
            for m in re.finditer(re.escape(probe), raw):
                tail = raw[m.end():m.end() + len(number) + 8]
                if re.match(rf"(?:\$\^\{{?{number}\}}?\$|\^\{{?{number}\}}?)", tail):
                    return "sup"
                if re.match(rf"[{''.join(chr(0x2070 + i) for i in range(1))}⁰¹²³⁴⁵⁶⁷⁸⁹]",
                            tail) and _flatten_sup(tail).startswith(number):
                    return "sup"
                pm = re.match(rf"[（(]\s*{number}\s*[）)]", tail)
                if pm:
                    # 连原样一起带回：Worker 把 "(29)" 转成 [^29] 时把括号也吃了，
                    # 降级时只还数字仍然缺字，得按底本原样还原。
                    best = best or ("paren", pm.group(0))
                elif tail.startswith(number):
                    best = best or "plain"
    return best


def ocr_supports(book_dir, page_num, after_text, number):
    """→ source name if some OCR source shows `number` right after `after_text`."""
    probe = _norm(after_text)[-10:]
    for src in OCR_SOURCES:
        p = Path(book_dir) / src
        if not p.exists():
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for page in data.get("pages", []):
            if int(page.get("bookPage", -1)) != page_num:
                continue
            text = _flatten_sup(_norm(page.get("markdown", "")))
            i = text.find(probe)
            while i >= 0:
                tail = text[i + len(probe):i + len(probe) + len(number) + 2]
                if tail.startswith(number):
                    return src
                i = text.find(probe, i + 1)
    return None


OCR_SOURCES = ("raw_pages_mineru.json", "raw_pages_paddle.json", "raw_pages.json")


def norm(s):
    return re.sub(r"[\s　]+", "", s or "")


_PUNCT_RE = re.compile(r"[，,、。．.；;：:！!？?（）()「」『』〈〉《》\[\]／/·・\-–—]")


def _depunct(s):
    return _PUNCT_RE.sub("", s or "")


def _depunct_map(s):
    """(punctuation-free text, index map back into `s`).

    Locating by stripped text but *reading* from the original is the only way to
    match across half/full-width punctuation differences and still be able to
    recover a punctuation mark at the match's end.
    """
    out, back = [], []
    for i, ch in enumerate(s or ""):
        if not _PUNCT_RE.match(ch):
            out.append(ch)
            back.append(i)
    return "".join(out), back


def load_ocr(book_dir):
    out = {}
    for src in OCR_SOURCES:
        p = Path(book_dir) / src
        if not p.exists():
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for page in data.get("pages", []):
            out.setdefault(int(page.get("bookPage", -1)), []).append(
                norm(page.get("markdown", "")) + norm(page.get("footnotes", "")))
    return out


HEADING_KINDS = ("subheading_h2", "subheading_h3", "chapter_title", "section_title", "heading")
_MOVED_RE = re.compile(r"reclassified|续文|continuation|drop-duplicate|duplicate_dropped")


def _stale_ctn_context(page_a, page_b, first_b):
    """Corroborate that a True `continues_to_next` is merely stale.

    这个标志会变陈旧，只有一个来路：页尾（或下页页首）的段落被搬进了 notes，
    留下的邻居还带着旧标志。所以只在能指认那个来路时才允许判 False——要么下页
    首项是标题（段落不可能续进标题），要么两页里确有段落刚被搬走。
    Returns a short reason string, or "" when nothing corroborates it.
    """
    if (first_b.get("kind") or "") in HEADING_KINDS:
        return f"下页首项为标题 {first_b.get('kind')}"
    for d, tag in ((page_a, "上页"), (page_b, "下页")):
        for iss in (d.get("metadata", {}) or {}).get("issues", []) or []:
            if _MOVED_RE.search(str(iss)):
                return f"{tag}有段落刚被搬入 notes"
    return ""


def marker_anchors(para):
    """Anchors declared in a paragraph's markers[], tolerating legacy shapes.

    Old pages carry markers as bare ints (4) or bare strings ('^26') instead of
    objects. Every call site must survive that — a crash here takes the whole
    triage down and the chapter reports nothing at all.
    """
    out = set()
    for m in para.get("markers") or []:
        if isinstance(m, dict) and m.get("anchor"):
            out.add(m["anchor"])
    return out


def glyph_for(anchor):
    d = re.sub(r"\D", "", anchor)
    return "".join(SUP.get(c, c) for c in d) if d else ""


def main():
    ap = argparse.ArgumentParser(description="Chapter triage: auto-fix evidence-backed defects.")
    ap.add_argument("book_dir")
    ap.add_argument("chapter_id")
    ap.add_argument("--apply", action="store_true",
                    help="【已停用】本工具不再写数据。检出的缺陷一律重派该页解决。")
    args = ap.parse_args()
    if args.apply:
        sys.exit(
            "✗ --apply 已停用：本工具只做检测，不再写数据。\n"
            "  原因：这些自动修复规则是**下游推断**，实测不可靠——连续性规则在全语料\n"
            "  65 处提议里只有 1 处能从底本证实，其余误判于无标点古文引文块、冒号引出\n"
            "  的引文、被写进正文的书眉、书名页与章节边界；整批应用会把书名页和著作\n"
            "  列表粘成一段、把书眉焊进正文。\n"
            "  正确做法：按报告重派对应页（worker_call.py body <book> <chapter> --pages N）。\n"
            "  唯一例外是**内容审核拒答**——重派多少次都是同一结果，见 recover_note_from_ocr.py。")

    book = Path(args.book_dir)
    ai = book / "ai_convert"
    chapters = json.load(open(ai / "chapters.json", encoding="utf-8"))
    ch = next((c for c in chapters if str(c.get("id")) == args.chapter_id), None)
    if not ch:
        sys.exit(f"✗ chapter {args.chapter_id} not in chapters.json")
    sp, ep = ch["start_page"], ch["end_page"]

    notes_path = ai / "edits" / "notes" / f"chapter_{args.chapter_id}.json"
    notes = json.load(open(notes_path, encoding="utf-8")) if notes_path.exists() else {"definitions": []}
    note_anchors = {d["anchor"] for d in notes.get("definitions", [])}

    pages = {}
    for pn in range(sp, ep + 1):
        f = ai / "edits" / "body" / f"page_{pn:03d}.json"
        if f.exists():
            pages[pn] = json.load(open(f, encoding="utf-8"))
    ocr = load_ocr(args.book_dir)

    body_anchors = set()
    anchor_pages = {}          # anchor -> {书页}，marker 出现在哪几页
    # marker 条目**不保证是对象**：早期版本的页面里有裸整数（4）和裸字符串（'^26'）
    # 两种旧形态。直接 m.get() 会 AttributeError，整个分诊崩掉——而分诊崩掉比报错
    # 更糟，它连"这一章有什么问题"都说不出来。这里只做防御，规范化交给
    # page_json_schema.normalize_body_page。
    malformed = []
    for pn, d in pages.items():
        for p in d.get("paragraphs", []):
            for m in p.get("markers", []) or []:
                if not isinstance(m, dict):
                    malformed.append(f"p{pn}:{p.get('pid')}={m!r}")
                    continue
                if m.get("anchor"):
                    body_anchors.add(m["anchor"])
                    anchor_pages.setdefault(m["anchor"], set()).add(pn)
    fixed, manual = [], []
    if malformed:
        manual.append(f"[!] {len(malformed)} 个 marker 不是对象（旧格式残留）："
                      f"{', '.join(malformed[:5])}{'…' if len(malformed) > 5 else ''}"
                      f"；先跑规范化再分诊")
    dirty = set()

    # ── A. 正文残留印刷上标 → 锚点 ───────────────────────────────
    for a in sorted(note_anchors - body_anchors):
        g = glyph_for(a)
        if not g:
            continue
        for pn, d in pages.items():
            for p in d.get("paragraphs", []):
                if g in p.get("text", ""):
                    if args.apply:
                        p["text"] = p["text"].replace(g, a, 1)
                        p.setdefault("markers", []).append(
                            {"anchor": a, "kind": "endnote_num",
                             "raw_glyph": re.sub(r"\D", "", a)})
                        d.setdefault("metadata", {}).setdefault("issues", []).append(
                            f"triage_fix[A]: 正文残留印刷上标'{g}'→锚点{a}并补 marker；"
                            f"证据=该字形原样出现在 {p['pid']} 正文中")
                        dirty.add(pn)
                    fixed.append(f"[A] p{pn}:{p['pid']} 上标'{g}' → {a}")
                    body_anchors.add(a)
                    break
            if a in body_anchors:
                break

    # ── A2. 正文残留**普通数字**形态的注号 → 锚点 ──────────────
    # 上面的 A 只认印刷上标字形（⁴⁷）。Worker 有时把上标降级成普通数字直接写进
    # 正文（"樂觀展望204。"），字形线索就没了。普通数字歧义大——年份、页码、
    # 引注都长这样——所以**必须有 OCR 佐证**：某个 OCR 源在同一上下文处把它记成
    # 上标（$^{204}$ / ²⁰⁴）。没有佐证就升级人工，绝不凭数字本身猜。
    for a in sorted(note_anchors - body_anchors):
        num = re.sub(r"\D", "", a)
        if not num:
            continue
        done = False
        for pn, d in sorted(pages.items()):
            for p in d.get("paragraphs", []):
                t = p.get("text") or ""
                # 只认前后都不是数字、且不在既有锚点里的独立数字
                m = re.search(rf"(?<![0-9^\[]){num}(?![0-9\]])", t)
                if not m:
                    continue
                src = ocr_supports(args.book_dir, pn, t[max(0, m.start() - 10):m.start()], num)
                if not src:
                    manual.append(f"[A2] {a} 正文 p{pn}:{p['pid']} 有裸数字 '{num}'，"
                                  f"但无 OCR 源佐证该处是上标，不予自动转换；需看页图")
                    done = True
                    break
                if args.apply:
                    p["text"] = t[:m.start()] + a + t[m.end():]
                    p.setdefault("markers", []).append(
                        {"anchor": a, "kind": "endnote_num",
                         "raw_glyph": "".join("⁰¹²³⁴⁵⁶⁷⁸⁹"[int(c)] for c in num)})
                    d.setdefault("metadata", {}).setdefault("issues", []).append(
                        f"triage_fix[A2]: 正文裸数字 '{num}'→锚点{a}并补 marker；"
                        f"证据={src} 在同一上下文处记为上标")
                    dirty.add(pn)
                fixed.append(f"[A2] p{pn}:{p['pid']} 裸数字'{num}' → {a}（{src} 佐证）")
                body_anchors.add(a)
                done = True
                break
            if done:
                break

    # ── A3. 正文有内联锚点、markers[] 里却没登记 ────────────────
    # 纯元数据对账：锚点已经在正文里了，markers[] 只是漏登记。正文是权威，补登记
    # 不改一个字，也不需要猜位置。
    # 值得单列，是因为它的**连带伤害**远大于本身：该页 per-page 校验一失败就被记为
    # None，章级检查的 pages[-1] 于是退到上一页，凭空报出"章末段未闭合"；同时
    # body↔notes 对账也把这个锚点算作"无引用"。实测 ch020 p312：一个漏登记的
    # [^207] 造出两条看似严重、实则全是假象的阻断。
    for pn, d in sorted(pages.items()):
        for p in d.get("paragraphs", []):
            inline = set(re.findall(r"\[\^[^\]]+\]", p.get("text") or ""))
            listed = marker_anchors(p)
            for a in sorted(inline - listed):
                if args.apply:
                    p.setdefault("markers", []).append(
                        {"anchor": a, "kind": "endnote_num",
                         "raw_glyph": "".join(SUP.get(c, c) for c in re.sub(r"\D", "", a))})
                    d.setdefault("metadata", {}).setdefault("issues", []).append(
                        f"triage_fix[A3]: {p['pid']} 正文已有内联锚点 {a}，markers[] 漏登记，"
                        f"已补登；正文未改动")
                    dirty.add(pn)
                fixed.append(f"[A3] p{pn}:{p['pid']} 内联锚点 {a} 补登 markers[]")
                body_anchors.add(a)
                anchor_pages.setdefault(a, set()).add(pn)

    # ── A4. 假锚点降级回普通数字 ────────────────────────────────
    # 两种文本本来就长得像上标，Worker 一律当锚点收了：
    #   · 括号引注   「要求『公平的交換』(29)」 → [^29]
    #   · 交叉引用   「（參見註腳166）」        → （參見註腳[^166]）
    # 危害是把注号区间凭空撑开：一个 [^18] 混进 214–231 的章里，连续性门禁就报
    # 出上百个"缺号"（ch023 实测重转后一次冒出 7 个假锚点）。
    # 双重证据才降级：**上下文形态**匹配（紧跟 註腳/注腳 之后，或整体被括号包住），
    # **且** 没有任何 OCR 源在该处把它记成上标。两条缺一就升级人工。
    _XREF = re.compile(r"(?:參見|参见|見|见|詳見|详见)?\s*註腳\s*$|(?:參見|参见)\s*注腳\s*$")
    for pn, d in sorted(pages.items()):
        for p in d.get("paragraphs", []):
            t = p.get("text") or ""
            # 倒序：替换会改变字符串长度，正序走的话后面那些预先算好的偏移量
            # 全部失效（实测 p334 三个假锚点只修掉第一个，其余因探针错位被静默跳过）。
            for m in reversed(list(re.finditer(r"\[\^(\d+)\]", t))):
                num = m.group(1)
                before, after = t[:m.start()], t[m.end():]
                is_xref = bool(_XREF.search(before[-8:]))
                is_paren = bool(re.search(r"[（(]\s*$", before)) and bool(
                    re.match(r"\s*[）)]", after))
                form = ocr_number_form(args.book_dir, pn, before[-10:], num)
                # 括号形态由 OCR 判定，不能靠正文——Worker 把 "(29)" 转成 [^29] 时
                # 连括号一起吃掉了，正文里已看不出它原本带括号。
                paren_literal = None
                if isinstance(form, tuple) and form[0] == "paren":
                    is_paren, paren_literal, form = True, form[1], "paren"
                if not (is_xref or is_paren):
                    continue
                if form == "sup":
                    manual.append(f"[A4] p{pn}:{p['pid']} {m.group(0)} 形似"
                                  f"{'交叉引用' if is_xref else '括号引注'}，但 OCR 在该处"
                                  f"确以上标形态记录，不予降级；需看页图")
                    continue
                if args.apply:
                    repl = paren_literal or num
                    p["text"] = t[:m.start()] + repl + t[m.end():]
                    p["markers"] = [x for x in (p.get("markers") or [])
                                    if x.get("anchor") != m.group(0)]
                    d.setdefault("metadata", {}).setdefault("issues", []).append(
                        f"triage_fix[A4]: {m.group(0)} 降级为普通数字 '{num}'；"
                        f"证据={'紧跟「註腳」之后，属交叉引用' if is_xref else '括号引注'}；"
                        f"OCR 在该处的形态={form or '未见'}，无一记为上标")
                    dirty.add(pn)
                    t = p["text"]
                fixed.append(f"[A4] p{pn}:{p['pid']} {m.group(0)} → '{paren_literal or num}'"
                             f"（{'交叉引用' if is_xref else '括号引注'}）")
                body_anchors.discard(m.group(0))

    # ── B0. 上标后被吞掉的句末标点 ─────────────────────────────
    # 通用失败模式：转写者写完 [^N] 就把**紧随其后的句末标点**一起丢掉，段落于是
    # 看起来"没写完"。这会直接把 B 带进沟里——B 见末尾不是句末标点就判定跨页续
    # 文，把两个各自完整的句子粘成一句。必须先补标点，再判连续性。
    # 口径极窄：段落以 [^N] 结尾，且 OCR 在同一处上下文里紧跟着一个句末标点，
    # 才补；补的是逐字取自 OCR 的**单个字符**，上下文不吻合就不动。
    for pn, d in sorted(pages.items()):
        for p in d.get("paragraphs", []):
            t = (p.get("text") or "").rstrip()
            m = re.search(r"\[\^(\d+)\]$", t)
            if not m:
                continue
            # 已经收句的段落没什么可补：西文常把上标排在句号之后（'…sentence.[^12]'），
            # 那是正常体例，不是"标点被吞"。不设这道闸，B0 会去 OCR 窗口里捡下一句
            # 的句号，凭空往正常段落尾部加标点。
            if ends_sentence(t):
                continue
            # 锚定上下文要**忽略标点**再比对：正文用全角「，」而 OCR 常出半角「,」，
            # 严格拼接匹配会整段失效（ch014 p271 实测：正文 'Slave 3，17）' vs
            # mineru 'Slave3,17）'，只差一个逗号形态，B0 就完全查不到）。剥标点做
            # 定位，但要留一份位置映射——因为要补回的**恰恰是标点**，剥完就没了。
            lead = _depunct(norm(t[:m.start()]))[-6:]
            if len(lead) < 4:
                continue
            # 中间那个注号是**可选**的：body 已经确定此处有锚点，要问的只是"这段
            # 文字之后跟的是什么标点"。OCR 经常把上标丢掉或挪位——ch014 p271 实测
            # mineru 渲染成「）；185」，把分号排在了注号之前（同一类号码错位），
            # 硬要求"lead+注号+标点"就永远匹配不上。
            got = None
            for src in ocr.get(pn, []):
                loose_src, back = _depunct_map(src)
                i = loose_src.find(lead)
                while i >= 0:
                    # 从锚定文字之后开一个小窗口向前扫：注号与标点的先后**两种顺序
                    # 都出现过**（「）186；」与「）；185」），窗口内只允许跨过数字和
                    # 闭合括号，一碰到正文字符就停——避免把下一句的标点错当成本句的。
                    start = back[i + len(lead) - 1] + 1 if i + len(lead) - 1 < len(back) else len(src)
                    for k in range(start, min(start + 8, len(src))):
                        ch = src[k]
                        # 只认真正的终止符：闭合括号正是窗口要跨过去的东西，
                        # 把它当终止符会补回一个「）」而不是其后的「；」。
                        if ch in _TERMINATORS:
                            got = ch
                            break
                        if not (ch.isdigit() or ch in _CLOSERS or ch in "（(，,、 "):
                            break
                    if got:
                        break
                    i = loose_src.find(lead, i + 1)
                if got:
                    break
            if not got:
                continue
            # 预演也要改内存里的文本：下面的 B 依赖段落结尾判连续性，不改的话
            # dry-run 会报出一个加 --apply 后其实不会发生的 [B] 修复。落盘只认 dirty。
            p["text"] = t + got
            if args.apply:
                d.setdefault("metadata", {}).setdefault("issues", []).append(
                    f"triage_fix[B0]: {p.get('pid')} 末尾补回被吞的句末标点 '{got}'；"
                    f"证据=OCR 同页 '{lead}{m.group(1)}{got}' 逐字吻合")
                dirty.add(pn)
            fixed.append(f"[B0] p{pn}:{p.get('pid')} 补回上标后被吞的 '{got}'（OCR 逐字佐证）")

    # ── B. 连续性标志错配（仅在证据明确时）──────────────────────
    nums = sorted(pages)
    for i in range(len(nums) - 1):
        pa, pb = nums[i], nums[i + 1]
        if pb != pa + 1:
            continue
        A, Bp = pages[pa], pages[pb]
        if not A.get("paragraphs") or not Bp.get("paragraphs"):
            continue
        last, first = A["paragraphs"][-1], Bp["paragraphs"][0]
        ctn, cfp = bool(last.get("continues_to_next")), bool(first.get("continues_from_prev"))
        # 尾部锚点不影响句子是否收尾：「…完成了。[^63]」是收好了的句子，只是句号
        # 后面跟着一个上标。不剥掉它，tail[-1] 会取到 ']'，整段就被误判成"未完句"
        # （ch005 p96 实测被误报）。
        tail = re.sub(r"(?:\[\^[^\]]+\])+$", "", (last.get("text") or "").rstrip()).rstrip()
        if ctn == cfp:
            # 两侧一致，通常没事——但"一致地错"是存在的：两边都说 False，文本却
            # 断在词中间（ch021 p315「…同時，惰性」＋ p316「情緒的存在事實…」＝
            # 惰性情緒）。只看"两侧是否打架"就永远发现不了，得看文本本身。
            # 证据标准与下面判 True 时完全一致：上页不以句末标点收尾 = 明确未完。
            # 上一段结尾模棱两可时（闭合括号之前没有终止符），改看下一段开头：
            # 西文以大写字母续起就是新句，不该粘连；CJK 无大小写，此项无证据，
            # 由上面的结尾判据决定。回归实测：不加这一条，法文书的 '…texte »'
            # 会被误判成未完句。
            # 下一段开头的"大写=新句"只在**上一段结尾本身模棱两可**时才作数，
            # 也就是结尾是个闭合括号（'…texte »'）。上一段若以字母收尾（'…public au'），
            # 未完是无疑的，此时下一段开头是大写也可能只是罗马数字或专名
            # （实测 Biopolitics p26→27：'…au' ＋ 'XVIᵉ siècle'），不该否决。
            _ambiguous_tail = tail[-1] in _CLOSERS
            if ctn or not tail or ends_sentence(tail) or (
                    _ambiguous_tail and starts_new_sentence(first.get("text") or "")):
                continue
            # **必须能逐字证实才自动改。** 只凭"上页没以句末标点收尾"来推断连续，
            # 在真实语料上站不住：全语料 65 处提议里只有 1 处能在 OCR 中查到拼接
            # 结果。误判来源五花八门——无标点的古文引文块（Mad_acts）、冒号引出
            # 的引文、被写进正文的书眉（Heidegger）、书名页/丛书页、章节边界。
            # 整批应用会把书名页和著作列表粘成一段、把书眉焊进正文。
            # 故：拼接文本能在任一 OCR 源逐字查到才自动改，否则升级人工。
            _tj = norm(tail)[-10:] + norm(first.get("text") or "")[:10]
            if not any(_tj in t for t in (ocr.get(pa, []) + ocr.get(pb, []))):
                manual.append(
                    f"[B?] p{pa}→p{pb} 两侧都标 False 且上页未以句末标点收尾，疑为同一"
                    f"未完句，但拼接结果在 OCR 中查不到，无法自动判定；需看两页页图"
                    f"（末尾…{tail[-8:]!r} ＋ 开头 {(first.get('text') or '')[:12]!r}）")
                continue
            truth = True
            why = (f"两侧都标 False，p{pa} 末段以'{tail[-6:]}'收尾（非句末标点），"
                   f"且拼接结果在 OCR 中逐字可查")
            if args.apply:
                last["continues_to_next"] = True
                first["continues_from_prev"] = True
                for dd, pp, tag in ((A, pa, "continues_to_next"), (Bp, pb, "continues_from_prev")):
                    dd.setdefault("metadata", {}).setdefault("issues", []).append(
                        f"triage_fix[B]: {tag}→True；证据={why}")
                    dirty.add(pp)
            fixed.append(f"[B] p{pa}→p{pb} 连续性标志由 False/False 改为 True（{why}）")
            continue
        # 未以句末标点收尾 = 明确未完，两侧都应为 True
        if tail and not ends_sentence(tail):
            truth = True
            why = f"p{pa}末段以'{tail[-6:]}'收尾，非句末标点，与 p{pb} 首段为同一未完句"
        elif (not cfp) and _stale_ctn_context(A, Bp, first):
            # 反方向：上页以句末标点收尾、下页首段自称"非续文"，且两页中至少有一页
            # 刚有段落被搬进 notes（或下页首项是标题）——continues_to_next 是脚注段
            # 被搬走后留下的陈旧标志。段落不可能"续进"一个标题，标点也已收句。
            truth = False
            why = (f"p{pa}末段以'{tail[-1:]}'收句，p{pb} 首段自称非续文"
                   f"（{_stale_ctn_context(A, Bp, first)}）")
        else:
            manual.append(f"[B?] p{pa}→p{pb} 标志错配({ctn}/{cfp})，但上页以'{tail[-1:]}'收尾，"
                          f"无法程序判定，需人工核对")
            continue
        if args.apply:
            last["continues_to_next"] = truth
            first["continues_from_prev"] = truth
            for dd, pp, tag in ((A, pa, "continues_to_next"), (Bp, pb, "continues_from_prev")):
                dd.setdefault("metadata", {}).setdefault("issues", []).append(
                    f"triage_fix[B]: {tag}→{truth}；证据={why}")
                dirty.add(pp)
        fixed.append(f"[B] p{pa}→p{pb} 连续性标志统一为 {truth}（{why}）")

    # ── C. paragraph_summary 算术不符 → 重算 ────────────────────
    for pn, d in pages.items():
        ps, paras = d.get("paragraph_summary"), d.get("paragraphs", [])
        if not ps or not paras:
            continue
        cfp = bool(paras[0].get("continues_from_prev"))
        ctn = bool(paras[-1].get("continues_to_next"))
        want = max(0, len(paras) - (1 if cfp else 0) - (1 if ctn else 0))
        cur = (bool(ps.get("continues_from_prev")), bool(ps.get("continues_to_next")),
               ps.get("complete_paragraph_count"))
        if cur == (cfp, ctn, want):
            continue
        # 体量健康才认为分段可信（否则可能是漏转，不该只改元数据）
        conv = norm(" ".join(p.get("text", "") for p in paras))
        conv += norm(" ".join(x.get("text", "") for x in notes.get("definitions", [])
                              if pn in (x.get("source_page"), x.get("continued_on_page"))))
        cand = [len(t) for t in ocr.get(pn, []) if len(t) >= 400]
        if cand and len(conv) < min(cand) * 0.55:
            manual.append(f"[C?] p{pn} summary 不符，但体量偏低({len(conv)}/{min(cand)})，"
                          f"疑似漏转而非元数据问题，需人工核对")
            continue
        if args.apply:
            d["paragraph_summary"] = {"continues_from_prev": cfp, "continues_to_next": ctn,
                                      "complete_paragraph_count": want}
            d.setdefault("metadata", {}).setdefault("issues", []).append(
                f"triage_fix[C]: paragraph_summary 按 paragraphs[] 重算为 "
                f"cfp={cfp}/ctn={ctn}/complete={want}（纯算术，体量正常）")
            dirty.add(pn)
        fixed.append(f"[C] p{pn} summary 重算 → cfp={cfp} ctn={ctn} complete={want}")

    # ── D. 有引用无定义：先用 OCR 佐证定位被误分类的段落 ─────────
    # 证据链：OCR 页底有"N <文字>"编号条目，且某 body 段落与该文字逐字对应，
    # 且 [^N] 的 marker 已在正文别处 —— 三者同时成立时归属是确定的，不需要
    # 人眼看图（marker 无需移动，只是定义站错了地方）。任一条不成立即升级。
    #
    # ⚠ 竖排 RTL 的号码错配（必读）：一页有多个脚注块时，OCR 对"号码↔块"的
    # 配对不可信，且错得很稳定：
    #   · paddle 把**左邻块**的号码排在本块正文之前 → "123"+122的文字
    #   · mineru 把同页多个号码压成一行 → "136135" + 135的文字
    # 两者都造成 off-by-one，而且逐字比对照样通过（文字是真的，只有号错了）。
    # 单个脚注块的页面没有相邻号可串，才是安全的。故下面两道闸：
    #   闸1 同一页上有 ≥2 个待定注 → 该页存在多个脚注块，配对不可信，拒绝
    #   闸2 匹配到的号码前后紧邻另一个 2–3 位数 → 多号码挤在一起，拒绝
    # 任一闸触发即升级人工看页图，绝不自动写入。
    # 闸1 按**页**收而不是按号收：只有一个脚注块的页没有相邻号可串，仍可自动修
    # （这是绝大多数情况），只在真正有歧义的页上才要人眼。
    _undefined = sorted(body_anchors - note_anchors)
    _pending_on_page = {}
    for x in _undefined:
        for pn in anchor_pages.get(x, ()):
            _pending_on_page.setdefault(pn, set()).add(x)
    for a in _undefined:
        num = re.sub(r"\D", "", a)
        if not num:
            manual.append(f"[D] {a} 有引用无定义：非数字锚点，需人工")
            continue
        _amb = sorted(pn for pn in anchor_pages.get(a, ())
                      if len(_pending_on_page.get(pn, ())) > 1)
        if _amb:
            _sib = sorted(set().union(*(_pending_on_page[pn] for pn in _amb)) - {a})
            manual.append(
                f"[D] {a} 有引用无定义：p{_amb[0]} 上还有待定注 {_sib}，"
                f"该页有多个脚注块；竖排 RTL 下 OCR 的号码↔块配对在这种情况下会"
                f"稳定差一（paddle 把左邻块的号排在本块前，mineru 把多个号压成一行），"
                f"不予自动配对；需看页图确认哪一块归 {a}，然后**重派该页**")
            continue
        cand = None
        for pn in sorted(pages):
            for t in ocr.get(pn, []):
                for m in re.finditer(rf"(?<!\d){num}(?=[^\d])", t):
                    # 闸2：号码紧邻另一个 2–3 位数 → 同页多号码被 OCR 挤在一起，
                    # 归属不可信（见上方竖排 RTL 说明）。
                    if re.search(r"\d{2,3}\s*$", t[max(0, m.start() - 5):m.start()]) or \
                       re.match(r"\s*\d{2,3}(?!\d)", t[m.end():m.end() + 6]):
                        continue
                    probe = t[m.end():m.end() + 14]
                    if len(probe) < 10:
                        continue
                    for p in pages[pn].get("paragraphs", []):
                        if p.get("markers"):
                            continue  # 带 marker 的段是正文，不是定义
                        if probe in norm(p.get("text", "")):
                            cand = (pn, p["pid"], probe)
                            break
                    if cand:
                        break
                if cand:
                    break
            if cand:
                break
        if cand:
            pn, pid, probe = cand
            if args.apply:
                import subprocess
                r = subprocess.run(
                    [sys.executable, str(Path(__file__).parent / "reclassify_footnote.py"),
                     args.book_dir, args.chapter_id, str(pn), "--anchor", a,
                     "--from-paragraph", pid, "--evidence",
                     f"triage[D]: OCR p{pn} 的编号条目 '{num} {probe}…' 与 {pid} 逐字对应，"
                     f"判定该段为 {a} 的定义被误分类为正文；marker 已在正文别处"],
                    capture_output=True, text=True)
                if r.returncode == 0:
                    fixed.append(f"[D] {a} ← p{pn}:{pid}（OCR 编号条目逐字佐证）")
                    continue
                manual.append(f"[D] {a} 自动重分类被拒（{r.stdout.strip()[:70]}），需人工")
            else:
                fixed.append(f"[D] {a} ← p{pn}:{pid}（OCR 编号条目逐字佐证，可自动重分类）")
            continue
        manual.append(f"[D] {a} 有引用无定义：OCR 中找不到对应编号条目，"
                      f"需看页图确认最左列/页底脚注块，然后**重派该页**")

    for a in sorted(note_anchors - body_anchors):
        manual.append(f"[D] {a} 有定义无引用：正文里找不到对应上标字形，"
                      f"需看页图确认 marker 位置")
    numeric = sorted(int(re.sub(r"\D", "", x)) for x in (body_anchors | note_anchors)
                     if re.fullmatch(r"\[\^\d+\]", x))
    if len(numeric) >= 2:
        gaps = [n for n in range(numeric[0], numeric[-1] + 1) if n not in numeric]
        if gaps:
            manual.append(f"[E] 注号缺口 {gaps}（body 与 notes 两边都缺）："
                          f"先查 OCR 是否有该定义，再按协议决定视觉重派或 OCR 恢复")

    # ── 落盘 ────────────────────────────────────────────────────
    if args.apply and dirty:
        for pn in dirty:
            f = ai / "edits" / "body" / f"page_{pn:03d}.json"
            shutil.copy2(f, str(f) + ".bak")
            json.dump(pages[pn], open(f, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
        write_audit(args.book_dir, {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "task": "triage", "chapter": args.chapter_id,
            "pages": sorted(dirty), "auto_fixed": fixed, "escalated": manual,
        })

    total = len(fixed) + len(manual)
    print(f"=== ch{args.chapter_id} 分诊：检出 {total} 项 "
          f"（本工具**只检测**，修复一律重派对应页）===")
    for x in fixed:
        print(f"  • {x}")
    for x in manual:
        print(f"  ⚠ {x}")
    if total:
        pgs = sorted(dirty) or "（见上面各条的页号）"
        print(f"\n下一步：重派受影响页 —— "
              f"python3 worker_call.py body <book> {args.chapter_id} --pages {pgs}")
        print("重派后**必须重跑本工具与 verify**：重转本身可能引入新缺陷"
              "（实测一次重派 9 页冒出 7 个假锚点）。")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
