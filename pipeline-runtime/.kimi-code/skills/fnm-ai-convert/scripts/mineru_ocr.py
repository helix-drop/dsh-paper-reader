#!/usr/bin/env python3
"""Submit PDF to MineRU API for OCR, poll until done, download and merge results.

Usage:
    python mineru_ocr.py <pdf_path> --out <output_dir> [--pages N] [--config config.json]

Reads API key from config or MINERU_API_KEY env var.
Splits large PDFs into chunks (default 200 pages per chunk).
Merges chunk results into a single raw_pages.json.
"""

import argparse, json, os, subprocess, sys, time, zipfile
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "..", "config.json")

# MinerU API is in mainland China; bypass any local proxy (Clash/VPN) that would
# route the request abroad and cause auth failures.
SESSION = requests.Session()
SESSION.trust_env = False
NO_PROXY = {"http": None, "https": None}


def load_config(config_path):
    with open(config_path, encoding="utf-8") as f:
        return json.load(f)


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


def _slice_pdf(pdf_path, start, end, out_dir):
    """Write pages [start..end] (1-based inclusive) to a slice PDF.

    Uploading page slices instead of the whole file N times: a 381MB scanned
    book with 2 chunks used to mean 762MB of upload, and any single PUT
    exceeding the socket timeout aborted the batch (observed live). Slices
    keep total upload = file size and each PUT small enough to survive.
    """
    import pypdfium2 as pdfium
    src = pdfium.PdfDocument(pdf_path)
    dst = pdfium.PdfDocument.new()
    dst.import_pages(src, pages=list(range(start - 1, end)))
    out = os.path.join(out_dir, f"_slice_p{start}-{end}.pdf")
    with open(out, "wb") as f:
        dst.save(f)
    dst.close()
    src.close()
    return out


def submit_batch(pdf_path, chunks, ocr_cfg, api_key):
    """Submit PDF to MineRU as locally-sliced page-range chunks."""
    files = []
    base = os.path.splitext(os.path.basename(pdf_path))[0]
    for i, (start, end) in enumerate(chunks):
        # NOTE: no page_ranges — each uploaded file IS the page range;
        # merge_raw_pages offsets by the START encoded in the name.
        files.append({
            "name": f"{base}_chunk{i+1}_p{start}-{end}.pdf",
            "is_ocr": True,
        })

    body = {
        "files": files,
        "model_version": ocr_cfg.get("model_version", "vlm"),
        "enable_formula": ocr_cfg.get("enable_formula", True),
        "enable_table": ocr_cfg.get("enable_table", True),
        "language": ocr_cfg.get("language", "latin"),
    }

    api_base = ocr_cfg.get("api_base", "https://mineru.net")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    print(f"[1/4] Requesting batch upload for {len(files)} chunks...")
    resp = SESSION.post(f"{api_base}/api/v4/file-urls/batch", headers=headers,
                        json=body, timeout=30, proxies=NO_PROXY)
    resp.raise_for_status()
    data = resp.json()

    if data.get("code") != 0:
        sys.exit(f"API error: {data}")

    batch_id = data["data"]["batch_id"]
    file_urls = data["data"]["file_urls"]
    print(f"  batch_id: {batch_id}, {len(file_urls)} upload URLs")

    print(f"[2/4] Uploading PDF slice(s)...")
    import tempfile
    tmp_dir = tempfile.mkdtemp(prefix="mineru_slices_")
    upload_timeout = int(ocr_cfg.get("upload_timeout", 600))
    for i, url in enumerate(file_urls):
        s, e = chunks[i]
        if len(chunks) == 1:
            data_path = pdf_path
        else:
            data_path = _slice_pdf(pdf_path, s, e, tmp_dir)
        size_mb = os.path.getsize(data_path) / 1e6
        print(f"  Chunk {i+1} (pages {s}-{e}, {size_mb:.0f}MB)...",
              end=" ", flush=True)
        with open(data_path, "rb") as f:
            payload = f.read()
        ok = False
        for attempt in range(3):
            try:
                r = SESSION.put(url, data=payload, timeout=upload_timeout,
                                proxies=NO_PROXY)
                if r.status_code in (200, 201):
                    ok = True
                    break
                print(f"HTTP {r.status_code}, retry...", end=" ", flush=True)
            except requests.exceptions.RequestException as exc:
                print(f"{type(exc).__name__}, retry...", end=" ", flush=True)
            time.sleep(5 * (attempt + 1))
        print("OK" if ok else "FAILED")
        if not ok:
            sys.exit(f"ERROR: upload failed for chunk {i+1} after 3 attempts")

    return batch_id, api_base, api_key


def poll_batch(batch_id, api_base, api_key, timeout=3600):
    """Poll until all chunks done. Returns list of result dicts."""
    print(f"[3/4] Polling batch {batch_id}...")
    start = time.time()
    interval = 20

    while time.time() - start < timeout:
        try:
            resp = SESSION.get(
                f"{api_base}/api/v4/extract-results/batch/{batch_id}",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=30,
                proxies=NO_PROXY,
            )
            data = resp.json()
        except (requests.exceptions.RequestException, ValueError) as exc:
            # Transient poll errors must not kill the batch (same failure
            # class observed live on the Paddle side).
            print(f"  poll error ({type(exc).__name__}), retrying in {interval}s...",
                  flush=True)
            time.sleep(interval)
            continue
        if data.get("code") != 0:
            time.sleep(interval)
            continue

        results = data["data"]["extract_result"]
        states = {}
        for r in results:
            s = r["state"]
            states[s] = states.get(s, 0) + 1

        elapsed = int(time.time() - start)
        print(f"  [{elapsed}s] {states}", flush=True)

        if all(r["state"] in ("done", "failed") for r in results):
            return results

        time.sleep(interval)

    print("  TIMEOUT")
    return None


def download_and_extract(results, output_dir):
    """Download result ZIPs and extract."""
    os.makedirs(output_dir, exist_ok=True)
    extracted_dirs = []

    print(f"[4/4] Downloading results...")
    for r in results:
        name = r.get("file_name", "unknown")
        if r["state"] == "done":
            url = r["full_zip_url"]
            zip_path = os.path.join(output_dir, f"{name}.zip")
            resp = SESSION.get(url, timeout=120, proxies=NO_PROXY)
            with open(zip_path, "wb") as f:
                f.write(resp.content)
            extract_dir = os.path.join(output_dir, name.replace(".pdf", ""))
            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extract_dir)
            extracted_dirs.append(extract_dir)
            print(f"  {name}: OK ({len(resp.content) // 1024} KB)")
        else:
            print(f"  {name}: FAILED — {r.get('err_msg', '')}")

    return extracted_dirs


def _convert_mineru_chunk(chunk_dir):
    """Convert one MineRU chunk output dir to raw_pages list.

    MineRU returns content_list.json (flat list of blocks with page_idx) and
    layout.json (per-page pdf_info). Build raw_pages entries from content_list.
    """
    content_list_path = None
    layout_path = None
    for fname in os.listdir(chunk_dir):
        if fname.endswith("_content_list.json") and not fname.endswith("_v2.json"):
            content_list_path = os.path.join(chunk_dir, fname)
        elif fname == "layout.json":
            layout_path = os.path.join(chunk_dir, fname)

    if not content_list_path:
        return []

    with open(content_list_path, encoding="utf-8") as f:
        items = json.load(f)

    # Group items by page_idx
    by_page = {}
    for it in items:
        pidx = it.get("page_idx", 0)
        by_page.setdefault(pidx, []).append(it)

    # Also load layout.json for page-level metadata (footnote blocks etc.)
    page_meta = {}
    if layout_path and os.path.exists(layout_path):
        with open(layout_path, encoding="utf-8") as f:
            layout = json.load(f)
        for pi in layout.get("pdf_info", []):
            pidx = pi.get("page_idx", 0)
            page_meta[pidx] = pi

    pages = []
    for pidx in sorted(by_page.keys()):
        items_p = by_page[pidx]
        body_parts = []
        fn_blocks = []
        footnotes_text = []
        all_blocks = []

        for it in items_p:
            itype = it.get("type", "text")
            text = it.get("text", "")
            if not text:
                continue

            all_blocks.append({
                "block_label": itype,
                "block_content": text,
            })

            if itype == "page_footnote":
                # Parse footnote entries: "1. text" or just text
                import re as _re
                fn_match = _re.match(r"^(\d+)[.\s]+(.+)", text.strip())
                if fn_match:
                    fn_blocks.append({
                        "label": fn_match.group(1),
                        "text": fn_match.group(2).strip(),
                        "source_label": "page_footnote",
                    })
                footnotes_text.append(text)
            elif itype in ("header", "footer", "page_number"):
                # These are removed during edit processing; keep in all_blocks
                pass
            else:
                body_parts.append(text)

        markdown = "\n\n".join(body_parts)
        footnotes_str = "\n".join(footnotes_text)

        pages.append({
            "bookPage": pidx + 1,
            "page_index": pidx,
            "markdown": markdown,
            "footnotes": footnotes_str,
            "fnBlocks": fn_blocks,
            "prunedResult": {
                "parsing_res_list": all_blocks,
            },
            "_provider": "mineru",
        })

    return pages


def merge_raw_pages(extracted_dirs, output_path):
    """Merge MineRU chunk outputs into one combined raw_pages.json.

    Each chunk dir name encodes its page range, e.g. '..._chunk2_p201-400'.
    We parse the start page to offset page_index within each chunk.
    """
    import re as _re
    all_pages = []

    for d in sorted(extracted_dirs):
        if not os.path.isdir(d):
            continue
        # Parse start page from dir name: "..._chunkN_pSTART-END"
        m = _re.search(r"_chunk\d+_p(\d+)-\d+", os.path.basename(d))
        if not m:
            print(f"  ⚠ 无法从目录名解析 chunk 起始页: {os.path.basename(d)} — "
                  f"退化为顺序合并，可能造成 bookPage 错位（gate_check phase 0 会三方比对）")
            start_page = 1
        else:
            start_page = int(m.group(1))
        page_offset = start_page - 1  # 0-based offset to add to chunk page_idx

        pages = _convert_mineru_chunk(d)
        for p in pages:
            p["page_index"] = p["page_index"] + page_offset
            p["bookPage"] = p["page_index"] + 1
        all_pages.extend(pages)

    # Sort by page_index
    all_pages.sort(key=lambda p: p.get("page_index", 0))

    # Fill gaps: MineRU may skip empty pages. Insert blank pages for missing indices.
    if all_pages:
        max_idx = max(p["page_index"] for p in all_pages)
        existing = {p["page_index"] for p in all_pages}
        for idx in range(max_idx + 1):
            if idx not in existing:
                all_pages.append({
                    "bookPage": idx + 1,
                    "page_index": idx,
                    "markdown": "",
                    "footnotes": "",
                    "fnBlocks": [],
                    "prunedResult": {"parsing_res_list": []},
                    "_provider": "mineru",
                    "_empty": True,
                })
        all_pages.sort(key=lambda p: p["page_index"])

    merged = {"pages": all_pages}
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False)

    print(f"\nMerged: {len(all_pages)} pages → {output_path}")
    return len(all_pages)


def main():
    ap = argparse.ArgumentParser(description="MineRU OCR: submit, poll, download, merge")
    ap.add_argument("pdf", help="Path to PDF file")
    ap.add_argument("--out", required=True, help="Output directory for raw_pages.json (top level)")
    ap.add_argument("--out-dir", help="Output directory for OCR raw outputs (defaults to --out/mineru_ocr)")
    ap.add_argument("--pages", type=int, help="Total page count (auto-detected if omitted)")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="Path to config.json")
    ap.add_argument("--batch-id", help="Resume polling an existing batch (skip submit)")
    ap.add_argument("--suffix", default="", help="Output file suffix, e.g. 'mineru' → raw_pages_mineru.json")
    args = ap.parse_args()

    out_dir = args.out_dir or os.path.join(args.out, "mineru_ocr")
    os.makedirs(out_dir, exist_ok=True)

    cfg = load_config(args.config)
    ocr_cfg = cfg.get("ocr", {}).get("mineru", cfg.get("ocr", {}))
    api_key = os.environ.get(ocr_cfg.get("api_key_env", "MINERU_API_KEY"), "")
    if not api_key:
        api_key = os.environ.get("MINERU_API_KEY", "")
    if not api_key:
        api_key = ocr_cfg.get("api_key", "")
    if not api_key:
        sys.exit("ERROR: Set MINERU_API_KEY environment variable or add api_key to config")

    api_base = ocr_cfg.get("api_base", "https://mineru.net")

    if args.batch_id:
        results = poll_batch(args.batch_id, api_base, api_key)
    else:
        total = args.pages or pdf_page_count(args.pdf)
        if total == 0:
            sys.exit("Cannot determine page count. Use --pages N.")
        print(f"PDF: {args.pdf} ({total} pages)")

        chunk_size = ocr_cfg.get("chunk_size", 200)
        chunks = []
        for start in range(1, total + 1, chunk_size):
            end = min(start + chunk_size - 1, total)
            chunks.append((start, end))
        print(f"Chunks: {len(chunks)} × ~{chunk_size} pages\n")

        batch_id, api_base, api_key = submit_batch(args.pdf, chunks, ocr_cfg, api_key)

        # Save batch metadata for resume
        meta = {"batch_id": batch_id, "chunks": chunks, "pdf": args.pdf}
        with open(os.path.join(out_dir, "batch_meta.json"), "w") as f:
            json.dump(meta, f, indent=2)

        results = poll_batch(batch_id, api_base, api_key)

    if not results:
        sys.exit("Failed to get results")

    extracted_dirs = download_and_extract(results, out_dir)
    suffix = f"_{args.suffix}" if args.suffix else ""
    raw_pages_path = os.path.join(args.out, f"raw_pages{suffix}.json")
    merge_raw_pages(extracted_dirs, raw_pages_path)


if __name__ == "__main__":
    main()
