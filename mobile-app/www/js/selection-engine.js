// Modular mobile selection inspection, cross-page selection extension,
// token-safe inline highlight rendering, and multi-block mark slicing.

export const IGNORED_SELECTION_SELECTOR = '.wr-blockTrigger, .wr-fnRef, .wr-fnDefLabel, .wr-noteBubble'

export function findNeedlePositions(plain, needle, prefix = '', suffix = '', normalizeFn = s => String(s ?? '')) {
  if (!plain || !needle) return []
  const all = []
  for (let index = plain.indexOf(needle); index >= 0; index = plain.indexOf(needle, index + Math.max(1, needle.length))) {
    all.push(index)
  }
  if (all.length <= 1) return all
  const pre = normalizeFn(prefix)
  const suf = normalizeFn(suffix)
  if (!pre && !suf) return all

  const candidates = []
  for (let index = plain.indexOf(needle); index >= 0; index = plain.indexOf(needle, index + 1)) {
    candidates.push(index)
  }
  let bestScore = 0
  let best = []
  for (const idx of candidates) {
    const before = plain.slice(0, idx)
    const after = plain.slice(idx + needle.length)
    let score = 0
    if (pre) {
      let k = 0
      const maxK = Math.min(pre.length, before.length)
      while (k < maxK && pre[pre.length - 1 - k] === before[before.length - 1 - k]) k++
      if (k === pre.length) score += pre.length * 3 + 10
      else if (k >= Math.min(4, pre.length)) score += k * 2
    }
    if (suf) {
      let k = 0
      const maxK = Math.min(suf.length, after.length)
      while (k < maxK && suf[k] === after[k]) k++
      if (k === suf.length) score += suf.length * 3 + 10
      else if (k >= Math.min(4, suf.length)) score += k * 2
    }
    if (score > bestScore) {
      bestScore = score
      best = [idx]
    } else if (score === bestScore && score > 0) {
      best.push(idx)
    }
  }
  return bestScore > 0 ? best : all
}

export function tokenizeInline(raw) {
  const tokens = []
  const re = /!\[([^\]]*)\]\(([^)]+)\)|\[\^([^\]]+)\](?!:)|\[([^\]]+)\]\(([^)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*/g
  let last = 0
  for (const m of raw.matchAll(re)) {
    if (m.index > last) tokens.push({ type: 'text', text: raw.slice(last, m.index) })
    if (m[2] !== undefined) tokens.push({ type: 'img', alt: m[1], ref: m[2] })
    else if (m[3] !== undefined) tokens.push({ type: 'fnRef', fnId: m[3] })
    else if (m[4] !== undefined) tokens.push({ type: 'link', text: m[4] })
    else if (m[6] !== undefined) tokens.push({ type: 'code', text: m[6] })
    else if (m[7] !== undefined) tokens.push({ type: 'strong', text: m[7] })
    else if (m[8] !== undefined) tokens.push({ type: 'em', text: m[8] })
    last = m.index + m[0].length
  }
  if (last < raw.length) tokens.push({ type: 'text', text: raw.slice(last) })
  return tokens
}

function buildTokenNormMap(tokens) {
  const items = []
  let inWs = false
  for (let ti = 0; ti < tokens.length; ti++) {
    const tok = tokens[ti]
    if (tok.type === 'img' || tok.type === 'fnRef') continue
    const str = tok.text || ''
    for (let i = 0; i < str.length; i++) {
      const ch = str[i]
      if (ch === '*' || ch === '`' || ch === '_') continue
      if (/\s/.test(ch)) {
        if (!inWs && items.length > 0) {
          items.push({ ch: ' ', ti, start: i, end: i + 1 })
          inWs = true
        } else if (inWs && items.length > 0 && items[items.length - 1].ti === ti) {
          items[items.length - 1].end = i + 1
        }
      } else {
        items.push({ ch, ti, start: i, end: i + 1 })
        inWs = false
      }
    }
  }
  while (items.length && items[items.length - 1].ch === ' ') items.pop()
  return { items, plain: items.map(x => x.ch).join('') }
}

function renderTokenTextWithMarks(tokText, spans, { escapeHtml, escapeAndHighlight, searchQuery, preserveBreaks, isCode = false }) {
  const renderPiece = str => {
    const html = isCode ? escapeHtml(str) : escapeAndHighlight(str, searchQuery)
    return preserveBreaks ? html.replace(/\n/g, '<br/>') : html
  }
  if (!spans?.length) return renderPiece(tokText)
  spans.sort((a, b) => a.start - b.start || a.end - b.end)
  const merged = []
  for (const s of spans) {
    const last = merged[merged.length - 1]
    if (!last || s.start >= last.end) merged.push({ ...s, ids: [...s.ids] })
    else {
      last.end = Math.max(last.end, s.end)
      if (s.kind === 'bookmark') last.kind = 'bookmark'
      if (s.style && s.style !== 'highlight') last.style = s.style
      if (s.color && s.color !== 'gold') last.color = s.color
      for (const id of s.ids) {
        if (!last.ids.includes(id)) last.ids.push(id)
      }
    }
  }
  let cursor = 0
  let html = ''
  for (const s of merged) {
    if (s.start > cursor) html += renderPiece(tokText.slice(cursor, s.start))
    const baseCls = s.kind === 'bookmark' ? 'wr-markBookmark' : 'wr-markHighlight'
    const extraCls = [
      s.style && s.style !== 'highlight' ? `wr-ms-${escapeHtml(s.style)}` : '',
      s.color && s.color !== 'gold' ? `wr-mc-${escapeHtml(s.color)}` : '',
    ].filter(Boolean).join(' ')
    const cls = extraCls ? `${baseCls} ${extraCls}` : baseCls
    const idAttr = s.ids?.length ? ` data-mark-ids="${escapeHtml(s.ids.join(','))}"` : ''
    html += `<mark class="${cls}"${idAttr}>${renderPiece(tokText.slice(s.start, s.end))}</mark>`
    cursor = s.end
  }
  if (cursor < tokText.length) html += renderPiece(tokText.slice(cursor))
  return html
}

export function renderTokensWithHighlights(raw, marks, opts, { plainText, escapeHtml, escapeAndHighlight, preserveBreaks = false }) {
  const tokens = tokenizeInline(raw)
  const tokenSpans = new Map()

  if (marks?.length && tokens.length) {
    const { items, plain } = buildTokenNormMap(tokens)
    for (const mark of marks) {
      const needle = plainText(mark.quote)
      if (!needle) continue
      const token = mark.id ? `${mark.id}:${mark.kind === 'bookmark' ? 'bookmark' : 'highlight'}` : ''
      const style = mark.style || 'highlight'
      const color = mark.color || 'gold'
      const hits = findNeedlePositions(plain, needle, mark.prefix || '', mark.suffix || '', plainText)
      for (const hitIdx of hits) {
        const first = items[hitIdx]
        const last = items[hitIdx + needle.length - 1]
        if (!first || !last) continue
        for (let ti = first.ti; ti <= last.ti; ti++) {
          const tok = tokens[ti]
          if (tok.type === 'img' || tok.type === 'fnRef') continue
          const s = ti === first.ti ? first.start : 0
          const e = ti === last.ti ? last.end : tok.text.length
          if (e <= s) continue
          if (!tokenSpans.has(ti)) tokenSpans.set(ti, [])
          tokenSpans.get(ti).push({ start: s, end: e, kind: mark.kind, style, color, ids: token ? [token] : [] })
        }
      }
    }
  }

  let out = ''
  const renderOpts = { escapeHtml, escapeAndHighlight, searchQuery: opts.searchQuery, preserveBreaks }
  for (let ti = 0; ti < tokens.length; ti++) {
    const tok = tokens[ti]
    const spans = tokenSpans.get(ti)
    if (tok.type === 'img') {
      out += `<img data-asset-ref="${escapeHtml(tok.ref)}" alt="${escapeHtml(tok.alt)}" loading="lazy" />`
    } else if (tok.type === 'fnRef') {
      const label = opts.noteNumbers?.get(tok.fnId) ?? tok.fnId
      out += `<button type="button" class="wr-fnRef" data-fn-id="${escapeHtml(tok.fnId)}" data-fn-view="${escapeHtml(opts.view)}" data-fn-block="${escapeHtml(opts.blockId)}">${escapeHtml(label)}</button>`
    } else if (tok.type === 'link') {
      out += `<span class="wr-linkText">${renderTokenTextWithMarks(tok.text, spans, renderOpts)}</span>`
    } else if (tok.type === 'code') {
      out += `<code>${renderTokenTextWithMarks(tok.text, spans, { ...renderOpts, isCode: true })}</code>`
    } else if (tok.type === 'strong') {
      out += `<strong>${renderTokenTextWithMarks(tok.text, spans, renderOpts)}</strong>`
    } else if (tok.type === 'em') {
      out += `<em>${renderTokenTextWithMarks(tok.text, spans, renderOpts)}</em>`
    } else {
      out += renderTokenTextWithMarks(tok.text, spans, renderOpts)
    }
  }
  return out
}

export function sliceSelectionMarksWith(plainText, blocks, selection, { id, kind = 'highlight', style = 'highlight', color = 'gold', comment = '', standaloneView = '' } = {}) {
  if (!selection?.exact || !Array.isArray(blocks) || !blocks.length) return []
  const view = selection.view === 'original' ? 'original' : 'translation'
  const matchId = (b, target) => {
    const t = String(target ?? '')
    return Boolean(t) && (String(b.id) === t || (view === 'original' && b.sourceBlockId && String(b.sourceBlockId) === t))
  }
  const blockRaw = b => (
    view === 'original'
      ? (b.sourceText ?? b.text)
      : standaloneView === 'translation'
        ? b.text
        : (b.translation ?? b.text)
  )
  const startIdx = blocks.findIndex(b => matchId(b, selection.startBlockId))
  const endIdx = blocks.findIndex(b => matchId(b, selection.endBlockId || selection.startBlockId))
  const exact = plainText(selection.exact)
  if (!exact) return []

  const fallback = [{
    id, kind, style, color, view,
    blockId: String(selection.startBlockId || ''),
    quote: exact, exact,
    prefix: selection.prefix || '',
    suffix: selection.suffix || '',
    comment,
  }]
  if (startIdx < 0 || endIdx < startIdx) return fallback

  const sliceBlocks = blocks.slice(startIdx, endIdx + 1)
  const texts = sliceBlocks.map(b => plainText(blockRaw(b)))
  const span = texts.join(' ')
  const hits = findNeedlePositions(span, exact, selection.prefix || '', selection.suffix || '', plainText)
  const offset = hits.length ? hits[0] : span.indexOf(exact)
  if (offset < 0) return fallback

  const selStart = offset
  const selEnd = offset + exact.length
  let cursor = 0
  const out = []
  for (let i = 0; i < sliceBlocks.length; i++) {
    const b = sliceBlocks[i]
    const t = texts[i]
    const from = Math.max(selStart, cursor)
    const to = Math.min(selEnd, cursor + t.length)
    if (from < to) {
      const q = t.slice(from - cursor, to - cursor)
      const blockId = String(view === 'original' && b.sourceBlockId ? b.sourceBlockId : b.id)
      out.push({
        id, kind, style, color, view, blockId,
        quote: q, exact,
        prefix: from === selStart ? (selection.prefix || t.slice(Math.max(0, from - cursor - 80), from - cursor)) : '',
        suffix: to === selEnd ? (selection.suffix || t.slice(to - cursor, to - cursor + 80)) : '',
        comment,
      })
    }
    cursor += t.length + 1
  }
  return out
}

export function inspectReaderSelection(ctrl) {
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !sel.rangeCount) {
    if (ctrl.selectionInfo && Date.now() < ctrl.capsuleHoldUntil) return
    if (ctrl.selectionInfo) {
      ctrl.selectionInfo = null
      ctrl.lastSelectionDismissAt = Date.now()
      ctrl.renderCapsule()
    }
    return
  }
  const clearStale = () => {
    if (ctrl.selectionInfo) {
      ctrl.selectionInfo = null
      ctrl.renderCapsule()
    }
  }
  if (!ctrl.columnsEl) { clearStale(); return }

  const range = sel.getRangeAt(0)
  const elOf = n => (n?.nodeType === 1 ? n : n?.parentElement)
  const walkIntersectingTexts = (root, filterView = null) => {
    const nodes = []
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: n => {
        if (!n.nodeValue || !n.nodeValue.trim()) return NodeFilter.FILTER_SKIP
        const p = n.parentElement
        if (!p || p.closest(IGNORED_SELECTION_SELECTOR)) return NodeFilter.FILTER_SKIP
        const blk = p.closest('[data-bookmark-block]')
        if (!blk || !ctrl.columnsEl.contains(blk)) return NodeFilter.FILTER_SKIP
        if (filterView && (blk.dataset.bookmarkView === 'original' ? 'original' : 'translation') !== filterView) {
          return NodeFilter.FILTER_SKIP
        }
        try {
          return range.intersectsNode(n) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP
        } catch {
          return NodeFilter.FILTER_SKIP
        }
      },
    })
    let cur
    while ((cur = w.nextNode())) nodes.push(cur)
    return nodes
  }

  let startEl = elOf(range.startContainer)?.closest?.('[data-bookmark-block]')
  let endEl = elOf(range.endContainer)?.closest?.('[data-bookmark-block]')
  if (startEl && !ctrl.columnsEl.contains(startEl)) startEl = null
  if (endEl && !ctrl.columnsEl.contains(endEl)) endEl = null

  if (range.endOffset === 0 && range.startContainer !== range.endContainer) {
    const root = ctrl.columnsEl.contains(elOf(range.commonAncestorContainer)) ? elOf(range.commonAncestorContainer) : ctrl.columnsEl
    const texts = walkIntersectingTexts(root)
    let prevText = null
    for (const t of texts) {
      if (t === range.endContainer) break
      const cmp = range.endContainer.compareDocumentPosition?.(t) ?? 0
      if (cmp & Node.DOCUMENT_POSITION_PRECEDING) prevText = t
    }
    if (prevText) endEl = prevText.parentElement?.closest?.('[data-bookmark-block]') || endEl
  }

  if (!startEl || !endEl) {
    const texts = walkIntersectingTexts(ctrl.columnsEl)
    if (!texts.length) { clearStale(); return }
    if (!startEl) startEl = texts[0].parentElement?.closest?.('[data-bookmark-block]')
    if (!endEl) endEl = texts[texts.length - 1].parentElement?.closest?.('[data-bookmark-block]')
  }
  if (!startEl || !endEl || !ctrl.columnsEl.contains(startEl) || !ctrl.columnsEl.contains(endEl)) {
    clearStale()
    return
  }

  const view = startEl.dataset.bookmarkView === 'original' ? 'original' : 'translation'
  if (view !== (endEl.dataset.bookmarkView === 'original' ? 'original' : 'translation')) {
    const sameViewTexts = walkIntersectingTexts(ctrl.columnsEl, view)
    if (!sameViewTexts.length) { clearStale(); return }
    endEl = sameViewTexts[sameViewTexts.length - 1].parentElement?.closest?.('[data-bookmark-block]')
    if (!endEl || !ctrl.columnsEl.contains(endEl)) { clearStale(); return }
  }

  const clean = r => {
    const box = document.createElement('div')
    box.append(r.cloneContents())
    box.querySelectorAll(IGNORED_SELECTION_SELECTOR).forEach(n => n.remove())
    box.querySelectorAll(view === 'original' ? '.wr-bilingualPrimary' : '.wr-bilingualSource').forEach(n => n.remove())
    box.querySelectorAll('br').forEach(n => n.replaceWith(document.createTextNode(' ')))
    box.querySelectorAll('p,h1,h2,h3,h4,h5,h6,blockquote,li,[data-bookmark-block]').forEach(n => n.append(document.createTextNode(' ')))
    return box.textContent.replace(/\s+/g, ' ').trim()
  }
  const exact = clean(range)
  if (!exact || exact.length > 20000) { clearStale(); return }

  const prefixRange = range.cloneRange()
  prefixRange.selectNodeContents(startEl)
  if (startEl.contains(range.startContainer)) {
    try { prefixRange.setEnd(range.startContainer, range.startOffset) } catch { prefixRange.collapse(true) }
  } else {
    prefixRange.collapse(true)
  }
  const suffixRange = range.cloneRange()
  suffixRange.selectNodeContents(endEl)
  if (endEl.contains(range.endContainer)) {
    try { suffixRange.setStart(range.endContainer, range.endOffset) } catch { suffixRange.collapse(false) }
  } else {
    suffixRange.collapse(false)
  }

  const vpRect = ctrl.viewportEl?.getBoundingClientRect() || { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight, width: window.innerWidth, height: window.innerHeight }
  const allRects = [...range.getClientRects()].filter(r => r.width > 0.5 && r.height > 0.5)
  const visRects = allRects.filter(r => r.right > vpRect.left + 1 && r.left < vpRect.right - 1 && r.bottom > vpRect.top + 1 && r.top < vpRect.bottom - 1)
  let anchorRect
  if (visRects.length) {
    let chosen = visRects
    if (ctrl.layoutInfo?.colsPerSpread === 2) {
      const midX = vpRect.left + vpRect.width / 2
      const leftCol = visRects.filter(r => (r.left + r.right) / 2 < midX)
      const rightCol = visRects.filter(r => (r.left + r.right) / 2 >= midX)
      if (leftCol.length && rightCol.length) chosen = rightCol
    }
    anchorRect = {
      left: Math.min(...chosen.map(r => r.left)),
      right: Math.max(...chosen.map(r => r.right)),
      top: Math.min(...chosen.map(r => r.top)),
      bottom: Math.max(...chosen.map(r => r.bottom)),
    }
  } else {
    const br = range.getBoundingClientRect()
    anchorRect = {
      left: Math.max(vpRect.left, Math.min(vpRect.right - 20, br.left)),
      right: Math.max(vpRect.left + 20, Math.min(vpRect.right, br.right)),
      top: Math.max(vpRect.top, Math.min(vpRect.bottom - 20, br.top)),
      bottom: Math.max(vpRect.top + 20, Math.min(vpRect.bottom, br.bottom)),
    }
  }

  const isPaginated = ctrl.settings.pageMode === 'paginated'
  ctrl.selectionInfo = {
    exact,
    prefix: clean(prefixRange).slice(-80),
    suffix: clean(suffixRange).slice(0, 80),
    startBlockId: startEl.dataset.bookmarkBlock,
    endBlockId: endEl.dataset.bookmarkBlock,
    view,
    anchorRect,
    canExtendPrevPage: isPaginated && ctrl.currentPage > 0 && anchorRect.top <= vpRect.top + 140,
    canExtendNextPage: isPaginated && ctrl.currentPage < ctrl.totalPages - 1 && anchorRect.bottom >= vpRect.bottom - 140,
    left: Math.max(8, Math.min(anchorRect.left, window.innerWidth - 290)),
    top: anchorRect.top > 90 ? anchorRect.top - 84 : Math.min(window.innerHeight - 84, anchorRect.bottom + 12),
  }
  ctrl.renderCapsule()
}

export function extendReaderSelectionToPage(ctrl, delta) {
  if (ctrl.settings.pageMode !== 'paginated' || !ctrl.columnsEl || !ctrl.viewportEl) return false
  const targetPage = ctrl.currentPage + (delta > 0 ? 1 : -1)
  if (targetPage < 0 || targetPage >= ctrl.totalPages) return false
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !sel.rangeCount) return false

  const origRange = sel.getRangeAt(0).cloneRange()
  const view = ctrl.selectionInfo?.view || (ctrl.viewMode === 'original' ? 'original' : 'translation')
  const spreadW = ctrl.layoutInfo?.spreadWidth || Math.max(240, ctrl.viewportEl.clientWidth)

  ctrl.turnEngine.finishPending()
  ctrl.currentPage = targetPage
  ctrl.turnEngine.setTrackImmediate(-targetPage * spreadW)
  ctrl.viewportEl.scrollLeft = 0
  ctrl.viewportEl.scrollTop = 0
  ctrl.updatePageIndicator()
  ctrl.scheduleSaveProgress()

  const vpRect = ctrl.viewportEl.getBoundingClientRect()
  const w = document.createTreeWalker(ctrl.columnsEl, NodeFilter.SHOW_TEXT, {
    acceptNode: n => {
      if (!n.nodeValue || !n.nodeValue.trim()) return NodeFilter.FILTER_SKIP
      const p = n.parentElement
      if (!p || p.closest(IGNORED_SELECTION_SELECTOR)) return NodeFilter.FILTER_SKIP
      const blk = p.closest('[data-bookmark-block]')
      if (!blk || !ctrl.columnsEl.contains(blk)) return NodeFilter.FILTER_SKIP
      const bv = blk.dataset.bookmarkView === 'original' ? 'original' : 'translation'
      return bv === view ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP
    },
  })

  const visibleNodes = []
  let node
  while ((node = w.nextNode())) {
    const r = document.createRange()
    r.selectNodeContents(node)
    if ([...r.getClientRects()].some(rc => rc.width > 0.5 && rc.right > vpRect.left + 2 && rc.left < vpRect.right - 2 && rc.bottom > vpRect.top + 1 && rc.top < vpRect.bottom - 1)) {
      visibleNodes.push(node)
    }
  }
  if (!visibleNodes.length) {
    ctrl.inspectSelection()
    return false
  }

  const nextRange = origRange.cloneRange()
  try {
    if (delta > 0) {
      const target = visibleNodes[0]
      const len = target.nodeValue.length
      let firstVis = 0
      const charR = document.createRange()
      for (let i = 0; i < len; i++) {
        charR.setStart(target, i)
        charR.setEnd(target, i + 1)
        const rc = charR.getBoundingClientRect()
        if (rc.width > 0 && rc.left >= vpRect.left - 1 && rc.left < vpRect.right) { firstVis = i; break }
      }
      const wantOff = Math.max(firstVis + 1, Math.min(len, firstVis + 16))
      const cmp = origRange.endContainer.compareDocumentPosition?.(target) ?? 0
      if (target === origRange.endContainer) {
        if (wantOff > origRange.endOffset) nextRange.setEnd(target, wantOff)
      } else if (cmp & Node.DOCUMENT_POSITION_FOLLOWING) {
        nextRange.setEnd(target, wantOff)
      }
    } else {
      const target = visibleNodes[visibleNodes.length - 1]
      const len = target.nodeValue.length
      let lastVis = len
      const charR = document.createRange()
      for (let i = len - 1; i >= 0; i--) {
        charR.setStart(target, i)
        charR.setEnd(target, i + 1)
        const rc = charR.getBoundingClientRect()
        if (rc.width > 0 && rc.left >= vpRect.left - 1 && rc.left < vpRect.right) { lastVis = i + 1; break }
      }
      const wantOff = Math.max(0, lastVis - 16)
      const cmp = origRange.startContainer.compareDocumentPosition?.(target) ?? 0
      if (target === origRange.startContainer) {
        if (wantOff < origRange.startOffset) nextRange.setStart(target, wantOff)
      } else if (cmp & Node.DOCUMENT_POSITION_PRECEDING) {
        nextRange.setStart(target, wantOff)
      }
    }
    sel.removeAllRanges()
    sel.addRange(nextRange)
  } catch {}
  ctrl.capsuleHoldUntil = 0
  ctrl.inspectSelection()
  ctrl.onToast(delta > 0 ? '已延续至下一页，可拖动选区终点微调' : '已延续至上一页，可拖动选区起点微调')
  return true
}
