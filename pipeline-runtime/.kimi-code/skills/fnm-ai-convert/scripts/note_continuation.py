"""Apply an explicitly source-reviewed cross-page note join with durable provenance."""
import copy,hashlib,json
from pathlib import Path

def sha(text):return hashlib.sha256(text.encode()).hexdigest()

def remove_consumed(data, review, book):
    anchor = review.get('consumed_anchor')
    if not anchor: return
    matches = [d for d in data['definitions'] if d.get('anchor') == anchor]
    if len(matches) != 1 or anchor == review['anchor']: raise ValueError('ambiguous_continuation')
    d = matches[0]
    if (d.get('displayed_number') != '' or d.get('source_page') != review['continued_on_page']
            or not d.get('text') or d['text'] != review['continuation']): raise ValueError('continuation_mismatch')
    chapter = next(c for c in json.loads((Path(book)/'ai_convert/chapters.json').read_text()) if str(c['id']) == str(review['chapter']))
    for page in range(chapter['start_page'], chapter['end_page'] + 1):
        body = json.loads((Path(book)/f'ai_convert/edits/body/page_{page:03d}.json').read_text())
        if any(anchor in p.get('text', '') or any(m.get('anchor') == anchor for m in p.get('markers', [])) for p in body['paragraphs']):
            raise ValueError('continuation_is_referenced')
    data['definitions'].remove(d)

def body_after_move(body, review):
    moved=body['paragraphs'][-len(review['body_pids']):]
    if not moved or [p['pid'] for p in moved]!=review['body_pids'] or any(p.get('markers') for p in moved):
        raise ValueError('body_continuation_mismatch')
    if review['continuation']!='\n\n'.join(p['text'] for p in moved):
        raise ValueError('body_continuation_text_mismatch')
    result=copy.deepcopy(body);result['paragraphs']=result['paragraphs'][:-len(moved)]
    paragraphs=result['paragraphs']
    if paragraphs and isinstance(review.get('remaining_continues_to_next'), bool):
        paragraphs[-1]['continues_to_next']=review['remaining_continues_to_next']
    incoming=bool(paragraphs and paragraphs[0].get('continues_from_prev'))
    outgoing=bool(paragraphs and paragraphs[-1].get('continues_to_next'))
    complete=len(paragraphs)-int(incoming)-int(outgoing) if paragraphs else 0
    if len(paragraphs)==1 and incoming and outgoing:complete=0
    result['paragraph_summary']={'continues_from_prev':incoming,'continues_to_next':outgoing,
        'complete_paragraph_count':complete}
    if not paragraphs and isinstance(result.get('regions'),list):
        result['regions']=[region for region in result['regions'] if region!='body']
    metadata=result.setdefault('metadata',{});issues=metadata.setdefault('issues',[])
    detail=f"source_checked_note_continuation: {', '.join(review['body_pids'])} moved to {review['anchor']}"
    if not paragraphs:detail+='; no body paragraphs remain'
    if detail not in issues:issues.insert(0,detail)
    return result

def valid_receipt(row, previous, book):
    try:
        before=row['notes_before_json'];after=row['notes_after_json'];review=row['source_review']
        if sha(before)!=previous or sha(after)!=row['notes_sha256']:return False
        if review.get('status')!='source_checked_not_yet_applied' or not review.get('basis'):return False
        for page,h in row['image_hashes'].items():
            p=Path(book)/f'ai_convert/page_images/page_{int(page):03d}.png'
            if hashlib.sha256(p.read_bytes()).hexdigest()!=h:return False
        data=json.loads(before);expected=copy.deepcopy(data)
        matches=[d for d in expected['definitions'] if d.get('anchor')==review['anchor']]
        if len(matches)!=1:return False
        d=matches[0]
        if d.get('source_page')!=review['source_page'] or review['continued_on_page']!=review['source_page']+1:return False
        if review.get('consumed_anchor') and not {str(review['source_page']), str(review['continued_on_page'])} <= row['image_hashes'].keys():return False
        remove_consumed(expected, review, book)
        if row.get('body_hashes'):
            body=json.loads(row['normalization_before_json']); name=f"page_{review['continued_on_page']:03d}.json"
            if sha(row['normalization_before_json'])!=row['parent_body_sha256'] or body['book_page']!=review['continued_on_page']:return False
            expected_body=body_after_move(body,review)
            if json.loads(row['normalization_after_json'])!=expected_body:return False
            if row['body_hashes']!={name:sha(row['normalization_after_json'])}:return False
            if not {str(review['source_page']),str(review['continued_on_page'])}<=row['image_hashes'].keys():return False
        tail=review['continuation']
        d['text']=(d['text'][:-1] if d['text'].endswith('-') else d['text']+' ')+tail
        d['continued_on_page']=review['continued_on_page']
        from note_adoption import without_issues
        return without_issues(json.loads(after))==without_issues(expected) if review.get('consumed_anchor') else json.loads(after)==expected
    except (KeyError,TypeError,ValueError,OSError,StopIteration):return False

def apply(book, review):
    book=Path(book);p=book/f"ai_convert/edits/notes/chapter_{review['chapter']}.json";before=p.read_text();data=json.loads(before)
    matches=[d for d in data['definitions'] if d.get('anchor')==review['anchor']]
    if len(matches)!=1:raise ValueError('ambiguous_anchor')
    d=matches[0];d['text']=(d['text'][:-1] if d['text'].endswith('-') else d['text']+' ')+review['continuation'];d['continued_on_page']=review['continued_on_page']
    original=before
    if review.get('consumed_anchor'):
        from gate_check import accepted_hashes
        from note_adoption import matches_verified_notes
        from provenance_bytes import text_for_sha
        previous=accepted_hashes(str(book))[1].get(str(review['chapter']))
        if not previous or not matches_verified_notes(book, review['chapter'], previous):raise ValueError('unaccepted_notes')
        before=text_for_sha(book, p.name, previous, notes=True, audit_keys=('notes_before_json','notes_after_json'))
        remove_consumed(data, review, book)
    after=json.dumps(data,ensure_ascii=False,indent=2)+'\n'
    row={'task':'source_checked_note_continuation','status':'repaired','chapter':review['chapter'],
        'notes_before_json':before,'notes_after_json':after,'notes_sha256':sha(after),'source_review':review,
        'image_hashes':{str(page):hashlib.sha256((book/f'ai_convert/page_images/page_{page:03d}.png').read_bytes()).hexdigest() for page in [review['source_page'],review['continued_on_page']]}}
    if review.get('body_pids'):
        from gate_check import accepted_hashes
        bp=book/f"ai_convert/edits/body/page_{review['continued_on_page']:03d}.json"; raw=bp.read_text(); body=json.loads(raw)
        assert accepted_hashes(book)[0].get(bp.name)==sha(raw)
        body_after=json.dumps(body_after_move(body,review),ensure_ascii=False,indent=2)+'\n'
        row.update(normalization_before_json=raw,normalization_after_json=body_after,parent_body_sha256=sha(raw),body_hashes={bp.name:sha(body_after)})
    assert valid_receipt(row,sha(before),book)
    from bounded_convert import atomic_text
    p.with_suffix('.json.before-source-checked-join').write_text(original);atomic_text(p,after)
    if review.get('body_pids'):atomic_text(bp,body_after)
    with (book/'ai_convert/worker_audit.jsonl').open('a') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
    return row
