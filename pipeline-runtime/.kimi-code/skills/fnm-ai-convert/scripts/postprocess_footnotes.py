#!/usr/bin/env python3
"""Footnote Post-Processing Assistant (v2).

Runs after vision transcription to fix common model failures:
1. 🩹 Fixes bare Unicode superscripts not converted to [^N]
2. 📤 Extracts footnote definitions that model left in body paragraph text
3. ✅ Validates definition quality (no placeholders, has content keywords)
4. 🗄️ Moves extracted definitions into notes/chapter_NNN.json

Usage:
  python postprocess_footnotes.py <book_dir> --chapter 002 [--dry-run]
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from page_json_schema import BARE_SUPERSCRIPT_CHARS, EDITION_YEAR_SUPERSCRIPT_RE

# Multilingual hallucination patterns (same as verify_page_json.py)
HALLUCINATED_DEF_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"^The footnote marker is (?:a )?superscript",
        r"^superscript footnote marker",
        r"^The (?:this )?footnote marker (?:appears as a|\(?\d+\)? is)",
        r"^The (?:following )?footnote marker (?:\S+ )?is in the original text",
        r"^This is a footnote marker",
        r"^Footnote marker \d+ (?:is|in the) original",
        r"^This (?:note )?marker appears as",
        r"^The (?:footnote|marker) (?:is|was|appears)",
        r"^Superscript (?:note|marker|footnote)",
        r"^Ceci est une note de bas de page",
        r"^L'appel de note",
        r"^Indique une note",
        r"^Marqueur de note",
        r"^Dies ist eine Fußnote",
        r"^Fussnote markiert",
        r"^Markiert eine Fussnote",
    ]
]

def looks_like_footnote_def(text: str) -> bool:
    """Heuristically detect if text looks like a footnote definition.
    
    Common patterns the model outputs:
    1. "17. Author Name, Title, Publisher, p. 345"
    2. "17 Author Name: Title..."
    3. "[^17]. Author Name, Title..."
    4. "K. AUTHOR, « Title », Publisher, year, p. N"
    """
    stripped = text.strip()
    if len(stripped) < 20:
        return False
    
    # Starts with number + punctuation/square bracket pattern
    number_start = bool(re.match(r'^\s*(\d+)\s*[.\]\) ]', stripped))
    bracket_start = bool(re.match(r'^\s*\[\^(\d+)\]', stripped))
    
    # Has academic citation keywords
    has_citation = any(kw in text.lower() for kw in [
        " p. ", " pp. ", " ibid", " op. ", " cit.",
        " éd.", " vol. ", " tome ", " par ", " trad.",
        " press ", " university ", " eds.", " published",
        " paris ", " 19", " 20", " op. cit", " cf.", " see "
    ])
    
    # Has classic French footnote structure (author, quotes)
    has_quote_author = bool(re.search(r'[A-ZÀÂÄÈÉÊËÌÎÏÒÓÔÖÙÛÜ][A-Za-zÀ-ÿ\s]+,\s*[«"„]', text))
    
    return (number_start or bracket_start or has_quote_author) and has_citation


def extract_footnotes_from_body(body_json: dict) -> tuple[list[dict], list[str]]:
    """Extract footnote definitions that model mistakenly left in body paragraphs.
    
    Returns (list_of_extracted_definitions, list_of_warnings)
    """
    extracted = []
    warnings = []
    modified = False
    
    for para in body_json.get("paragraphs", []):
        text = para.get("text", "")
        markers = para.get("markers", [])
        
        # Check if paragraph contains what looks like footnote definitions
        # Pattern: model appends "17. K. Author, p. 123" directly at end of body
        lines = text.split("\n")
        if len(lines) <= 1:
            continue  # Single line body, no footnote
        
        # Last line(s) look like footnote definition
        for i in range(len(lines) - 1, max(0, len(lines) - 5), -1):
            line = lines[i].strip()
            if not line:
                continue
            
            # Numbered footnote at paragraph end
            m = re.match(r'^(\d+)\.\s+(.+)$', line)
            if m and looks_like_footnote_def(line):
                fn_num = m.group(1)
                fn_text = m.group(2).strip()
                
                # Check for hallucination placeholder
                is_hallucination = any(pat.match(fn_text) for pat in HALLUCINATED_DEF_PATTERNS)
                if is_hallucination:
                    warnings.append(f"⚠️ Footnote {fn_num}: detected placeholder hallucination, skipped")
                    continue
                
                extracted.append({
                    "anchor": f"[^{fn_num}]",
                    "kind": "endnote_num",
                    "displayed_number": fn_num,
                    "text": fn_text,
                    "source_page": body_json.get("book_page", 0),
                    "anchor_page": body_json.get("book_page", 0),
                    "_extracted": True,
                })
                warnings.append(f"📤 Extracted footnote {fn_num} from body text ({len(fn_text)} chars)")
                
                # Remove from body paragraph
                lines.pop(i)
                modified = True
        
        if modified:
            para["text"] = "\n".join(lines).rstrip()
            para["_footnote_extraction_note"] = "Footnote definitions moved to notes JSON"
    
    return extracted, warnings


def fix_bare_superscripts(body_json: dict) -> list[str]:
    """Convert any remaining bare Unicode superscripts (⁰¹²³⁴⁵⁶⁷⁸⁹) to [^N].
    
    Returns list of fixes applied.
    """
    fixes = []
    book_page = body_json.get("book_page", "?")
    
    for para in body_json.get("paragraphs", []):
        text = para.get("text", "")
        markers = para.get("markers", [])
        
        # Find all bare superscripts (excluding academic edition superscripts prefixing 4-digit years like ²1928)
        scan_text = EDITION_YEAR_SUPERSCRIPT_RE.sub("", text)
        bare = re.findall(f"[{re.escape(BARE_SUPERSCRIPT_CHARS)}]+", scan_text)
        if not bare:
            continue

        # Map Unicode superscript to digit
        trans_map = str.maketrans(BARE_SUPERSCRIPT_CHARS, "0123456789")
        edition_spans = [(m.start(), m.end()) for m in EDITION_YEAR_SUPERSCRIPT_RE.finditer(text)]

        # Replace each non-edition occurrence
        old = text
        added_anchors = []
        def _sub_sup(m):
            if any(s <= m.start() < e for s, e in edition_spans):
                return m.group(0)
            digit = m.group(0).translate(trans_map)
            anc = f"[^{digit}]"
            added_anchors.append((anc, m.group(0)))
            return anc
        text = re.sub(f"[{re.escape(BARE_SUPERSCRIPT_CHARS)}]+", _sub_sup, text)
        if old != text:
            for anchor, raw_g in added_anchors:
                exists = any(m.get("anchor") == anchor for m in markers)
                if not exists:
                    markers.append({
                        "anchor": anchor,
                        "kind": "endnote_num",
                        "raw_glyph": raw_g,
                        "_auto_fixed": True,
                    })
                    fixes.append(f"✅ p{book_page}_{para.get('pid', '?')}: '{raw_g}' → {anchor}")
            para["text"] = text
            para["markers"] = markers

    return fixes


def main():
    ap = argparse.ArgumentParser(description="Footnote Post-Processing Assistant")
    ap.add_argument("book_dir", help="Path to book directory")
    ap.add_argument("--chapter", required=True, help="Chapter ID (e.g. '002')")
    ap.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    args = ap.parse_args()
    
    body_dir = os.path.join(args.book_dir, "ai_convert", "edits", "body")
    notes_path = os.path.join(args.book_dir, "ai_convert", "edits", "notes", f"chapter_{args.chapter}.json")
    
    if not os.path.exists(body_dir):
        sys.exit(f"ERROR: Body dir not found: {body_dir}")
    
    print(f"📖 Footnote Post-Processing: Chapter {args.chapter}")
    print(f"{'='*60}")
    
    # Load chapters.json to get page range
    chapters_path = os.path.join(args.book_dir, "ai_convert", "chapters.json")
    if os.path.exists(chapters_path):
        with open(chapters_path) as f:
            chapters = json.load(f)
        chapter = next((c for c in chapters if c.get("id") == args.chapter), None)
        if chapter:
            start_page, end_page = chapter["start_page"], chapter["end_page"]
            page_range = range(start_page, end_page + 1)
            print(f"📄 Processing pages {start_page}-{end_page} ({end_page-start_page+1} pages)")
    else:
        page_range = [int(p.replace("page_", "").replace(".json", "")) 
                      for p in os.listdir(body_dir) if p.startswith("page_")]
        print(f"📄 Processing {len(page_range)} pages (autodiscovered)")
    
    total_fixes = 0
    total_extracted = 0
    all_warnings = []
    
    # Load existing notes
    if os.path.exists(notes_path):
        with open(notes_path) as f:
            notes_json = json.load(f)
        existing_anchors = {d["anchor"] for d in notes_json.get("definitions", [])}
    else:
        notes_json = {"schema_version": 2, "chapter_id": args.chapter, "definitions": []}
        existing_anchors = set()
    
    for page_num in sorted(page_range):
        body_path = os.path.join(body_dir, f"page_{page_num:03d}.json")
        if not os.path.exists(body_path):
            continue
        
        print(f"\n📄 Page {page_num}:")
        
        with open(body_path) as f:
            body = json.load(f)
        
        # Fix 1: Bare superscript conversion
        fixes = fix_bare_superscripts(body)
        for fx in fixes:
            print(f"  {fx}")
        total_fixes += len(fixes)
        
        # Fix 2: Extract footnotes left in body
        extracted, warnings = extract_footnotes_from_body(body)
        for w in warnings:
            print(f"  {w}")
        all_warnings.extend(warnings)
        
        # Merge extracted into notes JSON (avoid duplicates)
        new_count = 0
        for fn in extracted:
            if fn["anchor"] not in existing_anchors:
                notes_json["definitions"].append(fn)
                existing_anchors.add(fn["anchor"])
                new_count += 1
            else:
                print(f"  ⚠️ Skipped {fn['anchor']} - already exists in notes")
        total_extracted += new_count
        
        if not args.dry_run:
            with open(body_path, "w") as f:
                json.dump(body, f, ensure_ascii=False, indent=2)
    
    # Write updated notes
    if total_extracted > 0 and not args.dry_run:
        os.makedirs(os.path.dirname(notes_path), exist_ok=True)
        with open(notes_path, "w") as f:
            json.dump(notes_json, f, ensure_ascii=False, indent=2)
    
    print(f"\n{'='*60}")
    print(f"📊 SUMMARY:")
    print(f"  ✅ Bare superscript fixes: {total_fixes}")
    print(f"  📤 Footnote definitions extracted from body: {total_extracted}")
    if all_warnings:
        print(f"  ⚠️ Warnings ({len(all_warnings)} items):")
        for w in all_warnings[:10]:
            print(f"     {w}")
        if len(all_warnings) > 10:
            print(f"     ... and {len(all_warnings)-10} more")
    print(f"\nNotes file: {notes_path}")
    print(f"Mode: {'DRY RUN (no changes written)' if args.dry_run else 'CHANGES APPLIED'}")

if __name__ == "__main__":
    main()
