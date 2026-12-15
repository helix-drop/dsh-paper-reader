#!/usr/bin/env python3
"""Submit PDF to PaddleOCR API (paddleocr-vl-1.6), poll, convert JSONL to raw_pages.json.

Usage:
    python3 paddle_ocr.py <pdf_or_url> --out <output_dir> [--model paddleocr-vl-1.6] [--config config.json]

Reads token from PADDLEOCR_TOKEN env var or config.ocr.paddle.api_key.
Splits large local PDFs by file size (default 10 MB per chunk), then merges results.
Output: raw_pages.json compatible with the skill's read_chapter_pages.py.
"""

import argparse, json, os, re, subprocess, sys, tempfile, time
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "..", "config.json")

DEFAULT_JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
DEFAULT_MAX_CHUNK_BYTES = 10 * 1024 * 1024  # 10 MB


def load_config(config_path):
    if os.path.exists(config_path):
        with open(config_path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def resolve_token(config_path=DEFAULT_CONFIG):
    token = os.environ.get("PADDLEOCR_TOKEN", "")
    if token:
        return token
    cfg = load_config(config_path)
    return cfg.get("ocr", {}).get("paddle", {}).get("api_key", "")


def resolve_default_model(config_path=DEFAULT_CONFIG):
    cfg = load_config(config_path)
    return cfg.get("ocr", {}).get("paddle", {}).get("default_model", "paddleocr-vl-1.6")


def pdf_page_count(pdf_path):
    try:
        out = subprocess.check_output(["pdfinfo", pdf_path], stderr=subprocess.DEVNULL)
        for line in out.decode().split("\n"):
            if line.startswith("Pages:"):
                return int(line.split(":")[1].strip())
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(pdf_path)
        return len(pdf)
    except Exception:
        pass
    return 0


def split_pdf_by_size(pdf_path, max_bytes=DEFAULT_MAX_CHUNK_BYTES):
    """Split PDF into chunks where each chunk is <= max_bytes. Returns list of (start, end, temp_path)."""
    file_size = os.path.getsize(pdf_path)
    total_pages = pdf_page_count(pdf_path)
    if total_pages == 0:
        sys.exit("Cannot determine page count for PDF splitting.")

    avg_bytes_per_page = file_size / total_pages
    pages_per_chunk = max(1, int(max_bytes / avg_bytes_per_page))

    chunks = []
    for start in range(1, total_pages + 1, pages_per_chunk):
        end = min(start + pages_per_chunk - 1, total_pages)
        chunks.append((start, end))

    if len(chunks) == 1:
        return [(1, total_pages, pdf_path)]

    base = os.path.splitext(os.path.basename(pdf_path))[0]
    temp_dir = tempfile.mkdtemp(prefix="paddleocr_split_")
    result = []

    # Prefer pdftk if available, otherwise fall back to pypdf
    use_pdftk = subprocess.run(["which", "pdftk"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not use_pdftk:
        try:
            from pypdf import PdfReader, PdfWriter
        except Exception:
            try:
                from PyPDF2 import PdfReader, PdfWriter
            except Exception:
                sys.exit("ERROR: PDF splitting requires pdftk or pypdf/PyPDF2. Install one of them.")
        reader = PdfReader(pdf_path)

    for i, (start, end) in enumerate(chunks):
        out_path = os.path.join(temp_dir, f"{base}_chunk{i+1}_p{start}-{end}.pdf")
        if use_pdftk:
            subprocess.run(
                ["pdftk", pdf_path, "cat", f"{start}-{end}", "output", out_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            writer = PdfWriter()
            for idx in range(start - 1, end):
                writer.add_page(reader.pages[idx])
            with open(out_path, "wb") as f:
                writer.write(f)
        result.append((start, end, out_path))
    return result


def submit_job(job_url, token, input_path, model, options=None):
    """Submit PDF to PaddleOCR. input_path can be URL or local file."""
    optional_payload = json.dumps(options or {})

    if input_path.startswith("http://") or input_path.startswith("https://"):
        resp = requests.post(
            job_url,
            headers={"Authorization": f"Bearer {token}"},
            json={
                "fileUrl": input_path,
                "model": model,
                "optionalPayload": json.loads(optional_payload),
            },
            timeout=60,
        )
    else:
        with open(input_path, "rb") as f:
            resp = requests.post(
                job_url,
                headers={"Authorization": f"Bearer {token}"},
                files={"file": f},
                data={
                    "model": model,
                    "optionalPayload": optional_payload,
                },
                timeout=120,
            )

    if not resp.ok:
        sys.exit(f"Submit failed: HTTP {resp.status_code}: {resp.text[:500]}")

    data = resp.json()
    job_id = data.get("data", {}).get("jobId")
    if not job_id:
        sys.exit(f"No jobId in response: {data}")

    return job_id


def poll_job(job_url, token, job_id, poll_secs=15, timeout_secs=3600):
    """Poll until job done. Returns result URL dict with jsonUrl."""
    print(f"  Polling job {job_id}...")
    start = time.time()

    while time.time() - start < timeout_secs:
        try:
            resp = requests.get(
                f"{job_url}/{job_id}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
            data = resp.json()
        except (requests.exceptions.RequestException, ValueError) as exc:
            # Transient network hiccups must not kill a 40-chunk batch
            # (observed live: one ReadTimeout aborted the whole run).
            print(f"    poll error ({type(exc).__name__}), retrying in {poll_secs}s...",
                  flush=True)
            time.sleep(poll_secs)
            continue
        status = data.get("data", {}).get("status") or data.get("data", {}).get("state", "unknown")
        elapsed = int(time.time() - start)
        print(f"    [{elapsed}s] {status}", flush=True)

        # NOTE: API returns lowercase statuses ("failed"); case-sensitive
        # matching once left a failed job polling forever (observed live).
        status_l = str(status).lower()
        if status_l in ("success", "done"):
            result_url = data["data"].get("resultUrl", "")
            if isinstance(result_url, dict):
                result_url = result_url.get("jsonUrl", "")
            if result_url:
                return result_url
            sys.exit(f"Job succeeded but no resultUrl: {data}")

        if status_l in ("failed", "cancelled"):
            # Let the caller decide (resubmit the chunk) instead of dying.
            print(f"    job {job_id} ended server-side as {status}", flush=True)
            return None

        time.sleep(poll_secs)

    sys.exit("TIMEOUT waiting for PaddleOCR job")


def download_jsonl(url, out_path):
    """Download JSONL result (with transient-error retries)."""
    last_exc = None
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=300)
            resp.raise_for_status()
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(resp.text)
            return resp.text
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            print(f"  download error ({type(exc).__name__}), retry {attempt+1}/3...",
                  flush=True)
            time.sleep(10 * (attempt + 1))
    sys.exit(f"Download failed after 3 attempts: {last_exc}")


def extract_blocks(page):
    """Extract parsing_res_list from a PaddleOCR-vl-1.6 page object."""
    # New format: result.layoutParsingResults is a list of pages
    layout = page.get("result", {}).get("layoutParsingResults", [])
    if layout:
        # Each element in layout is itself a page; concatenate their parsing_res_list
        blocks = []
        for lp in layout:
            blocks.extend(lp.get("prunedResult", {}).get("parsing_res_list", []))
        return blocks
    # Legacy PP-OCRv6 format
    blocks = page.get("parsing_res_list", [])
    if not blocks:
        blocks = page.get("result", {}).get("parsing_res_list", [])
    return blocks


def extract_markdown(page):
    """Extract markdown text from a PaddleOCR-vl-1.6 page object."""
    layout = page.get("result", {}).get("layoutParsingResults", [])
    if layout:
        parts = []
        for lp in layout:
            md = lp.get("markdown", {}).get("text", "")
            if md:
                parts.append(md)
        return "\n\n".join(parts)
    return page.get("markdown", "")


def jsonl_to_raw_pages(jsonl_text, model):
    """Convert PaddleOCR JSONL to raw_pages.json format.

    paddleocr-vl-1.6 returns one JSON line per batch, where result.layoutParsingResults
    contains multiple pages. Legacy format has one page per line.
    """
    pages = []
    page_index = 0

    for line in jsonl_text.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            batch = json.loads(line)
        except json.JSONDecodeError:
            continue

        layout = batch.get("result", {}).get("layoutParsingResults", [])
        if layout:
            for lp in layout:
                book_page = page_index + 1
                blocks = lp.get("prunedResult", {}).get("parsing_res_list", [])
                markdown = lp.get("markdown", {}).get("text", "")

                body_parts = []
                fn_blocks = []
                footnotes_text = []
                all_blocks = []

                for blk in blocks:
                    label = blk.get("block_label", "")
                    content = blk.get("block_content", "")
                    if not content:
                        continue

                    all_blocks.append({
                        "block_label": label,
                        "block_content": content,
                    })

                    if label in ("reference_content", "footnote"):
                        fn_match = re.match(r"^(\d+)[.\s]+(.+)", content.strip())
                        if fn_match:
                            fn_blocks.append({
                                "label": fn_match.group(1),
                                "text": fn_match.group(2).strip(),
                                "source_label": label,
                            })
                        footnotes_text.append(content)
                    elif label not in ("page_number", "header", "footer"):
                        body_parts.append(content)

                if not markdown and body_parts:
                    markdown = "\n\n".join(body_parts)
                footnotes_str = "\n".join(footnotes_text)

                pages.append({
                    "bookPage": book_page,
                    "page_index": page_index,
                    "markdown": markdown,
                    "footnotes": footnotes_str,
                    "fnBlocks": fn_blocks,
                    "prunedResult": {
                        "parsing_res_list": all_blocks,
                    },
                    "_provider": "paddleocr",
                    "_model": model,
                })
                page_index += 1
        else:
            # Legacy single-page-per-line fallback
            book_page = page_index + 1
            blocks = batch.get("parsing_res_list", [])
            if not blocks:
                blocks = batch.get("result", {}).get("parsing_res_list", [])
            markdown = batch.get("markdown", "")

            body_parts = []
            fn_blocks = []
            footnotes_text = []
            all_blocks = []

            for blk in blocks:
                label = blk.get("block_label", "")
                content = blk.get("block_content", "")
                if not content:
                    continue
                all_blocks.append({"block_label": label, "block_content": content})
                if label in ("reference_content", "footnote"):
                    fn_match = re.match(r"^(\d+)[.\s]+(.+)", content.strip())
                    if fn_match:
                        fn_blocks.append({"label": fn_match.group(1), "text": fn_match.group(2).strip(), "source_label": label})
                    footnotes_text.append(content)
                elif label not in ("page_number", "header", "footer"):
                    body_parts.append(content)

            if not markdown and body_parts:
                markdown = "\n\n".join(body_parts)

            pages.append({
                "bookPage": book_page,
                "page_index": page_index,
                "markdown": markdown,
                "footnotes": "\n".join(footnotes_text),
                "fnBlocks": fn_blocks,
                "prunedResult": {"parsing_res_list": all_blocks},
                "_provider": "paddleocr",
                "_model": model,
            })
            page_index += 1

    return pages


def merge_chunk_pages(chunk_results):
    """Merge raw_pages from multiple chunks, adjusting page indices sequentially.

    Chunks are already in order; do NOT sort by bookPage because each chunk
    starts its own page numbering from 1. Sorting would interleave pages.
    """
    all_pages = []
    for pages in chunk_results:
        all_pages.extend(pages)

    for i, p in enumerate(all_pages, start=1):
        p["bookPage"] = i
        p["page_index"] = i - 1
    return all_pages


def main():
    ap = argparse.ArgumentParser(description="PaddleOCR: submit, poll, convert to raw_pages")
    ap.add_argument("input", nargs="?", default="", help="PDF file path or URL")
    ap.add_argument("--out", required=True, help="Output directory for raw_pages.json (top level)")
    ap.add_argument("--out-dir", help="Output directory for OCR raw outputs (defaults to --out)")
    ap.add_argument("--model", default=resolve_default_model(), help="PaddleOCR model (default: paddleocr-vl-1.6)")
    ap.add_argument("--job-url", default=DEFAULT_JOB_URL, help="PaddleOCR API URL")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="Config file path")
    ap.add_argument("--job-id", help="Resume polling an existing job (skip submit)")
    ap.add_argument("--resume-meta",
                    help="Resume a submitted batch from paddle_meta.json (skip submit)")
    ap.add_argument("--jsonl", help="Skip API call, use local JSONL file")
    ap.add_argument("--suffix", default="", help="Output file suffix, e.g. 'paddle' → raw_pages_paddle.json")
    ap.add_argument("--max-chunk-mb", type=int, default=10, help="Max MB per PDF chunk (0 = no split)")
    args = ap.parse_args()

    out_dir = args.out_dir or args.out
    os.makedirs(out_dir, exist_ok=True)

    token = resolve_token(args.config)
    if not token and not args.jsonl:
        sys.exit("ERROR: Set PADDLEOCR_TOKEN environment variable or add api_key to config")

    jsonl_path = os.path.join(out_dir, "paddle_result.jsonl")

    if args.jsonl:
        print(f"Using local JSONL: {args.jsonl}")
        with open(args.jsonl, encoding="utf-8") as f:
            jsonl_text = f.read()
        suffix = f"_{args.suffix}" if args.suffix else ""
        pages = jsonl_to_raw_pages(jsonl_text, args.model)
        raw_pages_path = os.path.join(args.out, f"raw_pages{suffix}.json")
        with open(raw_pages_path, "w", encoding="utf-8") as f:
            json.dump({"pages": pages}, f, ensure_ascii=False)
        print(f"Done: {len(pages)} pages → {raw_pages_path}")
        return

    if args.job_id:
        result_url = poll_job(args.job_url, token, args.job_id)
        print("[3/3] Downloading JSONL...")
        jsonl_text = download_jsonl(result_url, jsonl_path)
        suffix = f"_{args.suffix}" if args.suffix else ""
        pages = jsonl_to_raw_pages(jsonl_text, args.model)
        raw_pages_path = os.path.join(args.out, f"raw_pages{suffix}.json")
        with open(raw_pages_path, "w", encoding="utf-8") as f:
            json.dump({"pages": pages}, f, ensure_ascii=False)
        print(f"Done: {len(pages)} pages → {raw_pages_path}")
        return

    input_is_url = args.input.startswith("http://") or args.input.startswith("https://")
    chunks = []
    if not input_is_url and args.max_chunk_mb > 0:
        max_bytes = args.max_chunk_mb * 1024 * 1024
        if os.path.getsize(args.input) > max_bytes:
            chunks = split_pdf_by_size(args.input, max_bytes)
        else:
            total = pdf_page_count(args.input) or 1
            chunks = [(1, total, args.input)]
    else:
        chunks = [(None, None, args.input)]

    if args.resume_meta:
        # Resume a submitted batch: jobs live server-side; re-polling is free.
        with open(args.resume_meta, encoding="utf-8") as f:
            meta = json.load(f)
        job_ids = meta["job_ids"]
        chunks = [tuple(c) for c in meta["chunks"]]
        print(f"[1/4] Resuming batch from {args.resume_meta}: "
              f"{len(job_ids)} job(s), model {meta.get('model')}")
    else:
        print(f"[1/4] Submitting {len(chunks)} chunk(s) with model {args.model}...")
        job_ids = []
        for start, end, path in chunks:
            label = f" (pages {start}-{end})" if start else ""
            print(f"  Chunk {len(job_ids)+1}{label}...", end=" ", flush=True)
            job_id = submit_job(args.job_url, token, path, args.model)
            job_ids.append(job_id)
            print(f"job_id: {job_id}")

        meta = {"job_ids": job_ids, "model": args.model, "input": args.input, "chunks": chunks}
        with open(os.path.join(out_dir, "paddle_meta.json"), "w") as f:
            json.dump(meta, f, indent=2)

    print("[2/4] Polling all chunks...")
    chunk_pages = []
    for i, job_id in enumerate(job_ids):
        result_url = poll_job(args.job_url, token, job_id)
        # Server-side job failure → resubmit that chunk (slice files persist)
        resubmits = 0
        while result_url is None and resubmits < 2:
            resubmits += 1
            path = (chunks[i][2] if len(chunks[i]) > 2 and chunks[i][2]
                    else args.input)
            if not os.path.exists(path):
                sys.exit(f"Chunk {i+1} job failed and slice file is gone: {path} "
                         f"— rerun without --resume-meta to resubmit all")
            print(f"  Chunk {i+1} failed server-side; resubmitting "
                  f"({resubmits}/2)...", flush=True)
            job_id = submit_job(args.job_url, token, path, args.model)
            job_ids[i] = job_id
            with open(os.path.join(out_dir, "paddle_meta.json"), "w") as f:
                json.dump({"job_ids": job_ids, "model": args.model,
                           "input": args.input, "chunks": chunks}, f, indent=2)
            result_url = poll_job(args.job_url, token, job_id)
        if result_url is None:
            sys.exit(f"Chunk {i+1} failed after {resubmits} resubmission(s)")
        chunk_jsonl_path = jsonl_path if i == 0 else jsonl_path.replace(".jsonl", f"_chunk{i+1}.jsonl")
        print(f"[3/4] Downloading chunk {i+1} result...")
        jsonl_text = download_jsonl(result_url, chunk_jsonl_path)
        pages = jsonl_to_raw_pages(jsonl_text, args.model)
        chunk_pages.append(pages)

    # 完整性校验：每个 chunk 返回页数应 = 预期（end-start+1）。
    # PaddleOCR 合并按顺序连续重编号，chunk 少页会让后续所有 bookPage 静默错位，
    # 破坏与 MineRU / PDF 的对齐。不匹配时显式 WARNING（不静默重编号）。
    integrity_issues = []
    for i, pages in enumerate(chunk_pages):
        start, end = (chunks[i][0], chunks[i][1]) if i < len(chunks) and chunks[i][0] else (None, None)
        if start and end:
            expected = end - start + 1
            actual = len(pages)
            if actual != expected:
                integrity_issues.append(
                    f"  ⚠ chunk {i+1} (pages {start}-{end}): expected {expected} pages, got {actual}"
                )
    if integrity_issues:
        print("\n[!] PaddleOCR chunk 完整性 WARNING — 后续 bookPage 可能错位，"
              "将导致与 MineRU/PDF 对齐失败：")
        for msg in integrity_issues:
            print(msg)
        print("    建议：检查 chunk JSONL，或重跑缺失 chunk；gate_check phase 0 会三方比对页数。\n")

    print("[4/4] Merging chunk results...")
    all_pages = merge_chunk_pages(chunk_pages)

    suffix = f"_{args.suffix}" if args.suffix else ""
    raw_pages_path = os.path.join(args.out, f"raw_pages{suffix}.json")
    with open(raw_pages_path, "w", encoding="utf-8") as f:
        json.dump({"pages": all_pages}, f, ensure_ascii=False)

    print(f"Done: {len(all_pages)} pages → {raw_pages_path}")



if __name__ == "__main__":
    main()
