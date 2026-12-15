#!/usr/bin/env python3
"""analyze_glossary.py — 使用编排/分析模型（DeepSeek-v4.1-flash）从原文 Markdown 提取新术语候选

用法:
  analyze_glossary.py <source_markdown> --out <output_json> [--model deepseek-chat] [--chunk-size 15000]

安全约定:
  - 纯只读读取原文与术语提示词
  - 严格受控 API 调用，不执行外部命令，不跨界读写
  - 仅输出结构化 JSON 候选到目标路径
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
PROMPT_FILE = Path(__file__).resolve().parent / "prompts" / "术语提示词.txt"


def load_api_keys():
    ds_key = os.environ.get("DEEPSEEK_API_KEY", "")
    mimo_key = os.environ.get("MIMO_API_KEY", "")
    env_file = SKILL_DIR / ".worker_env"
    if env_file.exists():
        with open(env_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not ds_key and line.startswith("DEEPSEEK_API_KEY="):
                    ds_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                elif not mimo_key and line.startswith("MIMO_API_KEY="):
                    mimo_key = line.split("=", 1)[1].strip().strip('"').strip("'")
    return ds_key, mimo_key


def call_llm(model: str, system_prompt: str, user_text: str, timeout: int = 60) -> str:
    ds_key, mimo_key = load_api_keys()
    # If model specifies mimo or DeepSeek has no key, use MiMo directly
    prefer_mimo = "mimo" in model.lower() or not ds_key
    
    prompt_user = f"请阅读以下文本，严格按照系统指令提取专有术语并给出标准中文译名。严格输出纯 JSON 数组，格式为：\n[{{\"src\": \"原文术语\", \"dst\": \"标准中文译名\", \"info\": \"类型标签\"}}]\n\n待分析文本：\n{user_text}"
    
    if prefer_mimo and mimo_key:
        url = "https://api.xiaomimimo.com/v1/chat/completions"
        m_name = "mimo-v2.6-pro" if "pro" in model.lower() else "mimo-v2.6-flash"
        payload = {
            "model": m_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt_user}
            ],
            "temperature": 0.3,
            "max_tokens": 4096
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Bearer {mimo_key}",
                "Content-Type": "application/json"
            }
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res["choices"][0]["message"]["content"]

    # Try DeepSeek, fallback to MiMo if 503 or error
    try:
        url = "https://api.deepseek.com/v1/chat/completions"
        payload = {
            "model": model if "deepseek" in model else "deepseek-chat",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt_user}
            ],
            "temperature": 0.3,
            "max_tokens": 4096
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Bearer {ds_key}",
                "Content-Type": "application/json"
            }
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return res["choices"][0]["message"]["content"]
    except Exception as e:
        if mimo_key:
            print(f"  [info] DeepSeek API 异常 ({e})，自动切换至 MiMo v2.6 Pro 兜底...", file=sys.stderr)
            return call_llm("mimo-v2.6-pro", system_prompt, user_text, timeout=timeout)
        raise e


def parse_terms_json(content: str):
    raw = content.strip()
    # Strip markdown fence if present
    match = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", raw)
    if match:
        raw = match.group(1).strip()
    else:
        start = raw.find("[")
        end = raw.rfind("]")
        if start != -1 and end != -1 and end > start:
            raw = raw[start:end+1]
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            valid = []
            for item in data:
                if isinstance(item, dict) and item.get("src") and item.get("dst"):
                    valid.append({
                        "src": str(item["src"]).strip(),
                        "dst": str(item["dst"]).strip(),
                        "info": str(item.get("info", "理论概念")).strip()
                    })
            return valid
    except Exception as e:
        print(f"  [warn] JSON 解析失败: {e}", file=sys.stderr)
    return []


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path, help="待分析的原文 Markdown 文件")
    ap.add_argument("--out", type=Path, required=True, help="候选术语输出路径 (.json)")
    ap.add_argument("--model", default="deepseek-chat", help="使用的模型名 (默认 deepseek-chat)")
    ap.add_argument("--chunk-size", type=int, default=15000, help="文本切片字符数 (默认 15000)")
    ap.add_argument("--force", action="store_true", help="强制覆盖已存在文件")
    args = ap.parse_args()

    if not args.source.exists():
        sys.exit(f"✗ 源文件不存在: {args.source}")
    if args.out.exists() and not args.force:
        print(f"已有候选文件，保留现有产物: {args.out}")
        return

    ds_key, mimo_key = load_api_keys()
    if not ds_key and not mimo_key:
        sys.exit("✗ 未找到 DEEPSEEK_API_KEY 或 MIMO_API_KEY，请检查环境变量或 .worker_env")

    system_prompt = PROMPT_FILE.read_text(encoding="utf-8") if PROMPT_FILE.exists() else "提取学术理论概念、专有名词、机构名、人名，输出标准中文译名。"
    text = args.source.read_text(encoding="utf-8")

    # 分块处理以防超长
    chunks = []
    paragraphs = text.split("\n\n")
    cur = []
    cur_len = 0
    for p in paragraphs:
        if cur_len + len(p) > args.chunk_size and cur:
            chunks.append("\n\n".join(cur))
            cur = [p]
            cur_len = len(p)
        else:
            cur.append(p)
            cur_len += len(p)
    if cur:
        chunks.append("\n\n".join(cur))

    print(f"▶ 启动新文章术语分析 (模型: {args.model}, 全文切为 {len(chunks)} 个批次)...")
    all_candidates = []
    seen = set()

    for idx, chunk in enumerate(chunks, 1):
        if len(chunk.strip()) < 50:
            continue
        print(f"  正在分析第 {idx}/{len(chunks)} 批次 ({len(chunk)} 字符)...")
        for attempt in range(2):
            try:
                resp = call_llm(args.model, system_prompt, chunk)
                terms = parse_terms_json(resp)
                new_count = 0
                for t in terms:
                    k = t["src"].strip().lower()
                    if k and k not in seen:
                        seen.add(k)
                        all_candidates.append(t)
                        new_count += 1
                print(f"    第 {idx} 批次提取到 {len(terms)} 条候选，新增去重候选 {new_count} 条")
                break
            except Exception as e:
                print(f"    第 {attempt+1} 次调用异常: {e}", file=sys.stderr)
                time.sleep(2)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(all_candidates, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✓ 新文章分析完成: 提取共 {len(all_candidates)} 条原始候选 → {args.out}")


if __name__ == "__main__":
    main()
