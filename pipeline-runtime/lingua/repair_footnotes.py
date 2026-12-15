#!/usr/bin/env python3
"""修复 LinguaGacha 译文中脚注标记不一致的行（通用）。

用法: repair_footnotes.py {prepare|splice} <工作目录> --book <书名>

阶段 prepare: 机械修复编号错位(数量一致),导出需重翻的行到 <工作目录>/repair_src.md;
             重翻用单文件 CLI 调用(资源同 translate-book,见 lingua/README.md §5),
             输出到 <工作目录>/out/
阶段 splice : 把重翻结果按行拼回 ZH 文件并校验标记 parity
"""
import json
import re
import sys
from pathlib import Path

FOOT = re.compile(r"\[\^[^\]]+\]|\[footnote-\d+\]")  # 与 check_translation.py 保持一致
_book = sys.argv[sys.argv.index("--book") + 1]
TRANS = (Path(__file__).resolve().parents[1] / "Book") / _book / "translation"
SRC, DST = TRANS / "_src", TRANS / "ZH"
WORK = Path(sys.argv[2])


def read_lines(p: Path) -> list:
    """与 check_translation.py 相同的尾空行归一化,避免 writer 尾空行差异导致行数断言失败"""
    lines = p.read_text(encoding="utf-8").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines
MANIFEST = WORK / "manifest.json"


def scan():
    """返回 {文件名: {'renum': [行号], 'retrans': [行号]}}(行号 0 起)"""
    issues = {}
    for src in sorted(SRC.glob("*.md")):
        dst = DST / src.name
        s_lines = read_lines(src)
        d_lines = read_lines(dst)
        assert len(s_lines) == len(d_lines), f"{src.name} 行数不一致，先处理行数问题"
        renum, retrans = [], []
        for i, (s, d) in enumerate(zip(s_lines, d_lines)):
            sf, df = FOOT.findall(s), FOOT.findall(d)
            if sf == df:
                continue
            (renum if len(sf) == len(df) else retrans).append(i)
        if renum or retrans:
            issues[src.name] = {"renum": renum, "retrans": retrans}
    return issues


def prepare():
    WORK.mkdir(parents=True, exist_ok=True)
    issues = scan()
    order = []  # [(文件名, 行号)] 与 repair_src.md 行序一致
    repair_lines = []
    for name, iss in issues.items():
        s_lines = read_lines(SRC / name)
        d_path = DST / name
        d_lines = read_lines(d_path)
        for i in iss["renum"]:
            sf = FOOT.findall(s_lines[i])
            it = iter(sf)
            d_lines[i] = FOOT.sub(lambda _: next(it), d_lines[i])
            print(f"  机械回填 {name} L{i+1}: {sf}")
        # 已知模型缺陷:定义行丢行首 [ (输出 ^N]:),机械补回后从重翻名单剔除
        still_retrans = []
        for i in iss["retrans"]:
            if s_lines[i].startswith("[^") and re.match(r"^\^[^\]]+\]:", d_lines[i]):
                d_lines[i] = "[" + d_lines[i]
                if FOOT.findall(d_lines[i]) == FOOT.findall(s_lines[i]):
                    print(f"  补行首[  {name} L{i+1}")
                    continue
            still_retrans.append(i)
        iss["retrans"] = still_retrans
        for i in iss["retrans"]:
            order.append([name, i])
            repair_lines.append(s_lines[i])
            print(f"  待重翻   {name} L{i+1}")
        d_path.write_text("\n".join(d_lines) + "\n", encoding="utf-8")
    if repair_lines:
        # 行间留空行,保持"每行一个条目"且互不干扰
        (WORK / "repair_src.md").write_text("\n\n".join(repair_lines) + "\n", encoding="utf-8")
        MANIFEST.write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
        print(f"共 {len(repair_lines)} 行待重翻 → {WORK}/repair_src.md")
    else:
        print("无需重翻")


def splice():
    order = json.loads(MANIFEST.read_text(encoding="utf-8"))
    out_lines = (WORK / "out" / "repair_src.md").read_text(encoding="utf-8").splitlines()
    translated = [l for l in out_lines if l.strip()]
    assert len(translated) == len(order), f"重翻输出 {len(translated)} 行 != 预期 {len(order)} 行"
    per_file = {}
    for (name, i), new in zip(order, translated):
        per_file.setdefault(name, []).append((i, new))
    for name, fixes in per_file.items():
        d_path = DST / name
        d_lines = read_lines(d_path)
        s_lines = read_lines(SRC / name)
        for i, new in fixes:
            ok = "✓" if FOOT.findall(new) == FOOT.findall(s_lines[i]) else "✗ 仍不一致"
            print(f"  拼回 {name} L{i+1} {ok}")
            d_lines[i] = new
        d_path.write_text("\n".join(d_lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    {"prepare": prepare, "splice": splice}[sys.argv[1]]()
