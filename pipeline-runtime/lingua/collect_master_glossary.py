#!/usr/bin/env python3
"""Select existing approved terms and extract new candidates via analyze_glossary.py."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('source')
    ap.add_argument('--out', required=True)
    ap.add_argument('--master', default=str(Path(__file__).parent / 'glossaries/master_academic.json'))
    args = ap.parse_args()

    target = Path(args.out)
    text = Path(args.source).read_text(encoding='utf-8')
    entries = json.loads(Path(args.master).read_text(encoding='utf-8')) if Path(args.master).exists() else []
    selected = [
        dict(e) for e in entries
        if isinstance(e, dict) and e.get('src') and e.get('dst') and re.search(r'(?<!\w)' + re.escape(e['src']) + r'(?!\w)', text, re.I)
    ]

    # 默认开启新文章术语分析：生成 new_candidates.json
    new_cands_file = target.parent / 'new_candidates.json'
    if not new_cands_file.exists():
        analyze_script = Path(__file__).parent / 'analyze_glossary.py'
        if analyze_script.exists():
            try:
                subprocess.run(
                    [sys.executable, str(analyze_script), args.source, '--out', str(new_cands_file)],
                    check=False
                )
            except Exception as e:
                print(f"[warn] analyze_glossary execution error: {e}", file=sys.stderr)

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(selected, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'existingApprovedTerms': len(selected), 'newTermsGenerated': new_cands_file.exists()}))


if __name__ == '__main__':
    main()
