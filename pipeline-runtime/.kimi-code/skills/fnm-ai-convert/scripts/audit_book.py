#!/usr/bin/env python3
"""Book assembly audit: verifies the presence and integrity of assembled book files."""

import os
import sys
import glob

def main():
    if len(sys.argv) < 2:
        print("Usage: audit_book.py <book_dir>", file=sys.stderr)
        sys.exit(1)

    book_dir = sys.argv[1]
    ai_dir = os.path.join(book_dir, "ai_convert")
    book_out_dir = os.path.join(ai_dir, "book")

    if not os.path.exists(book_out_dir):
        print(f"Error: book output directory not found: {book_out_dir}", file=sys.stderr)
        sys.exit(1)

    full_mds = glob.glob(os.path.join(book_out_dir, "**", "*-full.md"), recursive=True)
    if not full_mds:
        print(f"Error: no *-full.md found under {book_out_dir}", file=sys.stderr)
        sys.exit(1)

    full_md = full_mds[0]
    size = os.path.getsize(full_md)
    if size == 0:
        print(f"Error: full book markdown is empty: {full_md}", file=sys.stderr)
        sys.exit(1)

    print(f"✓ audit_book passed: {full_md} ({size} bytes, {len(full_mds)} full md found)")
    sys.exit(0)

if __name__ == "__main__":
    main()
