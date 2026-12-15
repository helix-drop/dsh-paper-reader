#!/usr/bin/env python3
"""curate_textlayer.py — 使用 Worker 模型（mimo-v2.6-flash）针对数字原生（Born-Digital）PDF抽取文本进行排版清洗与矫正

功能:
1. 清除外置水印、数据库下载戳记、高校IP记录、孤立页眉页脚；
2. 修复字体连字缺失（Ligature Dropouts：fi, fl, ff, oe 等）与首字下沉（Drop Caps）；
3. 消除机械分页符（|PAGE N），缝合被截断的句子；
4. 重构层次化 Markdown 标题、引用块（>）、以及规范参考文献列表（条目化）；
5. 规整注标（如 (1) -> [^1]）。

用法:
  python3 curate_textlayer.py <input_md> --out <output_md> [--provider mimo] [--model mimo-v2.6-flash]
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent / ".kimi-code" / "skills" / "fnm-ai-convert"


def load_env():
    env = {}
    env_file = SKILL_DIR / ".worker_env"
    if env_file.exists():
        with open(env_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env


SYSTEM_PROMPT = """你是一个专业的学术出版物数字原生（Born-Digital）排版清洗与矫正专家。
待处理的文本是从出版社数字原生 PDF 文本层直接抽取的原始 Markdown，由于缺少模型排版认知，包含了严重的排版瑕疵。
你的任务是严格根据学术出版规范与真实排版意图，进行【排版清洗】与【版面矫正】：

1. 【清除外置水印与杂质】：
   - 彻底删除平台数据库下载戳记、版权水印、高校 IP 记录（例如包含 "Éditions Sciences Humaines", "cairn.info", "Téléchargé le", "Sun Yat-Sen University", "IP:", "JSTOR is a not-for-profit", "Downloaded from" 等水印行）；
   - 彻底删除误插入正文的页眉、页脚孤行（如页面标题、刊名在正文中的机械重复）；
   - 缝合被这些水印或页眉硬生生切断的正文句子（例如 "Laissons ... de côté l’histoire"、"biolo-... gistes" 必须无缝缝合回完整句子）。

2. 【修复字体编码缺失与连字（Ligatures）】：
   - 数字原生 PDF 字体编码常缺失 fi, fl, ff, f, oe 等连字，导致字符脱落。必须精准补全：
     例如：inement -> finement, déinir -> définir, scientiiques -> scientifiques, ièvre -> fièvre, suf-it -> suffit, efet -> effet, afaire -> affaire, ofre -> offre, soufrance -> souffrance, dii-culté -> difficulté, diférencier -> différencier, difus -> diffus, afections -> affections, Wakeield -> Wakefield, ille -> fille, vrier -> février, etc.
   - 补全被剥离的首字下沉（例如：句首 "l est facile" -> "Il est facile"）。

3. 【清除机械分页符与标记】：
   - 彻底删除 "|PAGE N"、"PAGE N" 等机械注入的分页标记，将被分页截断的半句平滑接续。

4. 【排版规范化与结构还原】：
   - 保留并规整各级 Markdown 标题（# , ## , ### ），根据语义结构合理分级；
   - 规范引用块（> 引用）与破折号、引号；
   - 若有参考文献列表（References / Bibliographie），将挤压在一起的多个学者专著拆分为标准的条目列表（每条以 "- " 或缩进独立占行）；
   - 若有尾注或脚注，将正文中游离的数字标注如 "(1)"、"[1]" 规范为 Markdown 标准注标 "[^1]"，并在节末建立对应的注标定义。

【极其重要的纪律】：
- 绝不擅自删减、概括正文内容，绝不缩写；
- 绝对不要翻译文本！保持原文语言不变（如果是法语保持法语，英语保持英语）；
- 仅做清洗、连字补全、消噪与排版规范化；
- 直接输出矫正后的纯 Markdown 文本，不要带有外部多余的解释，不要用代码块包裹。
"""


def call_api(provider: str, model: str, chunk: str, env: dict, max_retries: int = 3) -> str:
    if provider == "mimo":
        url = "https://api.xiaomimimo.com/v1/chat/completions"
        key = os.environ.get("MIMO_API_KEY") or env.get("MIMO_API_KEY")
    else:
        url = "https://api.deepseek.com/v1/chat/completions"
        key = os.environ.get("DEEPSEEK_API_KEY") or env.get("DEEPSEEK_API_KEY")

    if not key:
        raise ValueError(f"缺少 {provider} API Key")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"请对以下数字原生原始抽取文本进行清洗与排版矫正，保持原文语言不变：\n\n{chunk}"}
        ],
        "temperature": 0.1,
        "max_tokens": 8192
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    )
    # Use direct opener to prevent proxy interference
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(1, max_retries + 1):
        try:
            with opener.open(req, timeout=120) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                content = res["choices"][0]["message"].get("content", "")
                content = content.strip()
                if content.startswith("```markdown") and content.endswith("```"):
                    content = content[len("```markdown"): -3].strip()
                elif content.startswith("```") and content.endswith("```"):
                    content = content[3:-3].strip()
                return content
        except Exception as e:
            print(f"  [warn] {provider} 第 {attempt} 次请求失败: {e}", file=sys.stderr)
            if attempt == max_retries:
                # If mimo fails, try fallback or raise
                raise
            time.sleep(2 * attempt)
    return chunk


def split_into_chunks(text: str, max_chunk_size: int = 6000) -> list:
    """Split markdown text into semantic chunks along major headings (##) or paragraphs."""
    sections = re.split(r"(?=\n## |\n# )", text)
    chunks = []
    current = ""
    for sec in sections:
        if len(current) + len(sec) < max_chunk_size:
            current += sec
        else:
            if current:
                chunks.append(current)
            if len(sec) > max_chunk_size:
                paras = sec.split("\n\n")
                sub = ""
                for p in paras:
                    if len(sub) + len(p) < max_chunk_size:
                        sub += ("\n\n" if sub else "") + p
                    else:
                        if sub:
                            chunks.append(sub)
                        sub = p
                if sub:
                    current = sub
                else:
                    current = ""
            else:
                current = sec
    if current:
        chunks.append(current)
    return chunks


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path, help="待清洗的原始 Markdown 文件")
    ap.add_argument("--out", type=Path, required=True, help="清洗矫正后的输出 Markdown 文件")
    ap.add_argument("--provider", default="mimo", choices=["mimo", "deepseek"], help="模型服务商 (默认 mimo)")
    ap.add_argument("--model", default="mimo-v2.6-flash", help="模型名 (默认 mimo-v2.6-flash)")
    ap.add_argument("--chunk-size", type=int, default=6000, help="分块字符大小 (默认 6000)")
    args = ap.parse_args()

    env = load_env()
    text = args.source.read_text(encoding="utf-8")
    chunks = split_into_chunks(text, max_chunk_size=args.chunk_size)
    print(f"[*] 待清洗文档: {args.source.name} ({len(text)} 字符, 切分为 {len(chunks)} 个语义块)")

    cleaned_chunks = []
    for idx, c in enumerate(chunks, 1):
        print(f"  [{idx}/{len(chunks)}] 正在由 {args.provider}/{args.model} 进行排版清洗与连字/水印矫正 ({len(c)} 字符)...", flush=True)
        t0 = time.time()
        try:
            cleaned = call_api(args.provider, args.model, c, env)
        except Exception as e:
            if args.provider == "mimo":
                print(f"  [fallback] mimo 出现异常 ({e})，尝试切换 deepseek...", flush=True)
                cleaned = call_api("deepseek", "deepseek-chat", c, env)
            else:
                raise e
        elapsed = time.time() - t0
        print(f"    ✓ 块 {idx} 完成 ({len(cleaned)} 字符, 耗时 {elapsed:.1f}s)", flush=True)
        cleaned_chunks.append(cleaned)

    result = "\n\n".join(cleaned_chunks)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(result + "\n", encoding="utf-8")
    print(f"[✓] 清洗与矫正完成，已写入: {args.out} (原始 {len(text)} 字符 -> 清洗后 {len(result)} 字符)")


if __name__ == "__main__":
    main()
