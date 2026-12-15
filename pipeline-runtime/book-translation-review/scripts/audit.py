#!/usr/bin/env python3
"""Prepare immutable review packets and assemble explicit review patches. No live writes."""
import argparse
import collections
import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys


def read(path):
    return path.read_text(encoding='utf-8').rstrip('\n').splitlines()


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def kind(text):
    s = text.strip()
    if re.match(r'^#{1,6}\s', s):
        return 'heading'
    if re.match(r'^\[footnote-\d+\]\\|^\[\^[^\]]+\]:|^\^[^\]]+\]:', s):
        return 'note'
    if s.startswith(('- [[', '![')) or s == '---':
        return 'navigation' if s.startswith('- [[') else 'other'
    return 'body'


def notes(text):
    return collections.Counter(re.findall(r'\[\^[^\]]+\]|\[footnote-\d+\]', text))


def prepare(args):
    book = args.project.resolve() / 'Book' / args.book
    t = book / 'translation'
    full = list((t / '_src').glob('*-full.md'))
    if len(full) != 1:
        raise ValueError('Require exactly one source full.md; resolve file ambiguity first')
    src, zh = full[0], t / 'ZH' / full[0].name
    sl, zl = read(src), read(zh)
    if len(sl) != len(zl):
        raise ValueError(f'Non-trailing line mismatch: {len(sl)} / {len(zl)}')
    rev_path = t / 'review' / 'revisions.json'
    revisions = json.loads(rev_path.read_text()) if rev_path.exists() else {}
    if not isinstance(revisions, dict):
        raise ValueError('Old revisions must be a line-to-text object')
    for k, v in revisions.items():
        if not k.isdigit() or not 1 <= int(k) <= len(sl) or not isinstance(v, str) or '\n' in v:
            raise ValueError(f'Invalid old revision key/value: {k}')
    audit = args.audit_dir.resolve()
    if audit.exists():
        raise ValueError('Audit directory already exists; reuse snapshots or choose a fresh directory')
    audit.mkdir(parents=True)
    (audit / 'packets').mkdir()
    (audit / 'results').mkdir()
    shutil.copy2(src, audit / 'source.md')
    shutil.copy2(zh, audit / 'translation.md')
    dump(audit / 'old-revisions.json', revisions)
    rows = []
    for n, (s, z) in enumerate(zip(sl, zl), 1):
        if not s.strip() and not z.strip():
            continue
        row = dict(line=n, source=s, translation=z, classify=kind(s))
        if str(n) in revisions:
            row['candidate'] = revisions[str(n)]
        rows.append(row)
    # Blank source/translation pairs cannot contain meaningful old candidates.
    covered = {r['line'] for r in rows}
    if any(int(k) not in covered for k in revisions):
        raise ValueError('Old candidate targets an empty row; inspect before preparing')
    packets, current, size, body = [], [], 0, 0
    for row in rows:
        length = sum(len(row.get(k, '')) for k in ('source', 'translation', 'candidate'))
        boundary = row['classify'] == 'heading' and body >= 15
        if current and (boundary or body >= args.max_body or size + length > args.max_chars):
            packets.append(current)
            current, size, body = [], 0, 0
        current.append(row)
        size += length
        body += row['classify'] == 'body'
    if current:
        packets.append(current)
    manifest = []
    for i, packet in enumerate(packets, 1):
        pid = f'{i:03}'
        dump(audit / 'packets' / (pid + '.json'), packet)
        manifest.append(dict(id=pid, start=packet[0]['line'], end=packet[-1]['line'],
                             count=len(packet), body_count=sum(r['classify'] == 'body' for r in packet)))
    dump(audit / 'manifest.json', manifest)
    dump(audit / 'snapshots.json', dict(project=str(args.project.resolve()), book=args.book,
         created=datetime.datetime.now(datetime.timezone.utc).isoformat(), source=str(src),
         translation=str(zh), source_sha256=digest(audit / 'source.md'),
         translation_sha256=digest(audit / 'translation.md'),
         revisions_sha256=digest(audit / 'old-revisions.json'), manifest_sha256=digest(audit / 'manifest.json'),
         packet_sha256={m['id']: digest(audit / 'packets' / (m['id'] + '.json')) for m in manifest}))
    print(json.dumps(dict(packets=len(packets), nonempty_lines=len(rows),
                         body_count=sum(r['classify'] == 'body' for r in rows), audit_dir=str(audit)), ensure_ascii=False))


def structural_flags(line, old, new):
    out = []
    def flag(tag, sample=''):
        out.append(dict(line=line, type=tag, sample=sample))
    if len(old) > 120 and len(new) < len(old) / 2:
        flag('short')
    if len(old) and len(new) > 1.5 * len(old):
        flag('expansion')
    if old and old in new and len(new) > len(old) + 20:
        flag('contains_original')
    for i in range(len(new) - 29):
        word = new[i:i+30]
        if new.find(word, i+30) >= 0 and old.count(word) < 2:
            flag('repeat30', word)
            break
    for label, pattern in (
        ('adjacent_repeat', r'(.{6,29})\1'),
        ('annotation', r'建议改为|无需修改|请补充|不构成不一致|（无）|（原文斜体）|（建议统一|（或统一|```'),
        ('seam', r'。[,，；;]'),
        ('nested_td', r'<td[^>]*>\s*<td'),
        ('quote_seam', r'。”\[\^[^\]]+\]”|"[^"\n]+"”')):
        match = re.search(pattern, new)
        if match and not re.search(pattern, old):
            flag(label, match[0][:80])
    for op, cl in [('“', '”'), ('「', '」')]:
        if old.count(op) == old.count(cl) and new.count(op) != new.count(cl):
            flag('quote_balance', op + cl)
    prefix = re.match(r'^(\[\^[^\]]+\]:|\[footnote-\d+\]\\\S+)', old)
    if prefix and not new.startswith(prefix[0]):
        flag('note_prefix', prefix[0])
    return out


def assemble(args):
    audit = args.audit_dir.resolve()
    snap = json.loads((audit / 'snapshots.json').read_text())
    for filename, key in [('source.md', 'source_sha256'), ('translation.md', 'translation_sha256'),
                          ('old-revisions.json', 'revisions_sha256'), ('manifest.json', 'manifest_sha256')]:
        if digest(audit / filename) != snap[key]:
            raise ValueError('Immutable snapshot changed: ' + filename)
    source, original = read(audit / 'source.md'), read(audit / 'translation.md')
    result = original.copy()
    errors, flags, changes, completed, unresolved = [], [], [], [], []
    manifest = json.loads((audit / 'manifest.json').read_text())
    if not manifest:
        raise ValueError('Empty manifest cannot establish completion')
    packed = []
    revisions = json.loads((audit / 'old-revisions.json').read_text())
    expected_rows = []
    for n, (s, z) in enumerate(zip(source, original), 1):
        if not s.strip() and not z.strip():
            continue
        r = dict(line=n, source=s, translation=z, classify=kind(s))
        if str(n) in revisions:r['candidate'] = revisions[str(n)]
        expected_rows.append(r)
    for info in manifest:
        pid = info['id']
        file = audit / 'packets' / (pid + '.json')
        if digest(file) != snap['packet_sha256'].get(pid):
            raise ValueError('Immutable packet changed: ' + pid)
        rows = json.loads(file.read_text())
        if (not rows or info['count'] != len(rows) or info['start'] != rows[0]['line']
            or info['end'] != rows[-1]['line']
            or info['body_count'] != sum(r['classify'] == 'body' for r in rows)):
            raise ValueError('Manifest/packet metadata mismatch: ' + pid)
        packed.extend(rows)
    if packed != expected_rows:
        raise ValueError('Packets do not cover the immutable snapshots exactly')
    for info in manifest:
        pid = info['id']
        file = audit / 'results' / (pid + '.json')
        if not file.exists():
            continue
        completed.append(pid)
        try:
            packet = json.loads((audit / 'packets' / (pid + '.json')).read_text())
            lut = {r['line']: r for r in packet}
            review = json.loads(file.read_text())
            if review.get('packet') != pid:
                raise ValueError('packet identity mismatch')
            lines = review['checked_lines']
            if len(lines) != len(lut) or set(lines) != set(lut):
                raise ValueError('checked_lines coverage mismatch')
            if review.get('body_count') != info['body_count']:
                raise ValueError('body_count mismatch')
            decisions = review['candidate_decisions']
            if len({d['line'] for d in decisions}) != len(decisions):
                raise ValueError('duplicate candidate decision')
            if {d['line'] for d in decisions} != {r['line'] for r in packet if 'candidate' in r}:
                raise ValueError('candidate decision coverage mismatch')
            dlut = {d['line']: d for d in decisions}
            for d in decisions:
                if d['decision'] not in ('accept', 'reject', 'revise') or not d.get('reason', '').strip():
                    raise ValueError('invalid candidate decision/reason')
            patches = review['patches']
            if len({p['line'] for p in patches}) != len(patches):
                raise ValueError('duplicate patch line')
            patched = {}
            for p in patches:
                n, base = p['line'], p['base']
                if n not in lut or base not in ('translation', 'candidate') or base not in lut[n]:
                    raise ValueError('invalid patch line/base')
                if base == 'candidate' and dlut[n]['decision'] == 'reject':
                    raise ValueError('patch uses rejected candidate')
                if not p.get('reason', '').strip():
                    raise ValueError('patch reason missing')
                text = lut[n][base]
                for edit in p['edits']:
                    old, new = edit['old'], edit['new']
                    if not isinstance(old, str) or not old or not isinstance(new, str):
                        raise ValueError('empty/nonstring edit')
                    if text.count(old) != 1:
                        raise ValueError(f'L{n}: nonunique patch fragment')
                    text = text.replace(old, new, 1)
                if '\n' in text or '\r' in text:
                    raise ValueError(f'L{n}: embedded line break')
                if notes(source[n-1]) != notes(text):
                    raise ValueError(f'L{n}: footnote multiset mismatch; source repair belongs in separate evidence ledger')
                patched[n] = text
            for n, d in dlut.items():
                final = patched.get(n, original[n-1])
                if d['decision'] == 'accept' and final != lut[n]['candidate']:
                    raise ValueError(f'L{n}: accepted candidate has no explicit matching patch')
                if d['decision'] == 'revise' and n not in patched:
                    raise ValueError(f'L{n}: revise has no patch')
            for p in patches:
                n, text = p['line'], patched[p['line']]
                result[n-1] = text
                if text != original[n-1]:
                    changes.append(dict(line=n, source=source[n-1], original=original[n-1],
                                        revised=text, reason=p['reason']))
                    flags.extend(structural_flags(n, original[n-1], text))
            unresolved.extend(dict(packet=pid, issue=x) for x in review.get('unresolved', []))
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            errors.append(dict(packet=pid, error=str(exc)))
    expected = {x['id'] for x in manifest}
    unknown = sorted(p.stem for p in (audit / 'results').glob('*.json') if p.stem not in expected)
    if unknown:
        errors.append(dict(error='unknown result files', files=unknown))
    # Validate untouched rows too; a review must not silently approve existing mark mismatches.
    for n, (src, final) in enumerate(zip(source, result), 1):
        if notes(src) != notes(final):
            errors.append(dict(line=n, error='final full-text footnote multiset mismatch'))
    report = dict(complete=len(completed) == len(manifest), completed=len(completed),
                  total=len(manifest), changed_lines=len(changes), errors=errors, flags=flags,
                  unresolved=unresolved, missing=sorted(expected - set(completed)))
    dump(audit / 'validation.json', report)
    dump(audit / 'changes.json', changes)
    (audit / 'reviewed-preview.md').write_text('\n'.join(result) + '\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('complete', 'completed', 'total', 'changed_lines', 'errors', 'flags')}, ensure_ascii=False))
    return 0 if report['complete'] and not errors else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[2])
    p.add_argument('--book', required=True)
    p.add_argument('--audit-dir', type=Path, required=True)
    p.add_argument('--max-body', type=int, default=24)
    p.add_argument('--max-chars', type=int, default=48000)
    a = sub.add_parser('assemble')
    a.add_argument('--audit-dir', type=Path, required=True)
    args = ap.parse_args()
    if args.command == 'prepare':
        if not 15 <= args.max_body <= 40 or args.max_chars < 1000:
            ap.error('max-body must be 15–40, max-chars must be >=1000')
        prepare(args)
        return 0
    return assemble(args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
