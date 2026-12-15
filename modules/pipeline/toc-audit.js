import { markdownBlocks } from './markdown.js'
import { headingLabel } from './reader.js'

export const WIKILINK_RE = /\[\[#((?:[^\[\]|]|\[\^[^\]]+\]|\[(?!\^))+?)(?:\|((?:[^\[\]]|\[\^[^\]]+\]|\[(?!\^))+?))?\]\]/g
export const ANY_TOC_LINK_RE = /\[\[#((?:[^\[\]|]|\[\^[^\]]+\]|\[(?!\^))+?)(?:\|((?:[^\[\]]|\[\^[^\]]+\]|\[(?!\^))+?))?\]\]|\[([^\]]+)\]\(#([^)]+)\)/g
const TOC_HEADING_RE = /^(目录|目錄|contents|table of contents|sommaire|inhaltsverzeichnis)$/i
const COMMENT_BLOCK_RE = /^<!--[\s\S]*-->$/

export function normalizeHeadingKey(text) {
  return headingLabel(String(text ?? ''))
    .replace(/^#/, '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\s\p{P}]/gu, '')
}

export function cleanHeadingForLink(text) {
  return String(text ?? '')
    .replace(/^#+\s*/, '')
    .replace(/\s*\[\^[^\]]+\]/g, '')
    .trim()
}

const CN_DIGITS = { 零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10 }
const ROMAN_MAP = { i: 1, v: 5, x: 10, l: 50, c: 100 }

function parseCnNumber(str) {
  const s = String(str ?? '').trim()
  if (/^\d+$/.test(s)) return Number(s)
  if (s === '十') return 10
  if (s.length === 1 && s in CN_DIGITS) return CN_DIGITS[s]
  if (s.includes('十')) {
    const [a, b] = s.split('十')
    const tens = a ? (CN_DIGITS[a] ?? 0) : 1
    const ones = b ? (CN_DIGITS[b] ?? 0) : 0
    return tens * 10 + ones
  }
  return null
}

function parseRoman(str) {
  const s = String(str ?? '').trim().toLowerCase()
  if (!/^[ivxlc]+$/.test(s)) return null
  let total = 0
  for (let i = 0; i < s.length; i++) {
    const cur = ROMAN_MAP[s[i]], next = ROMAN_MAP[s[i + 1]] ?? 0
    total += cur < next ? -cur : cur
  }
  return total || null
}

export function extractUnitKey(text) {
  const label = headingLabel(String(text ?? '')).normalize('NFKC').trim()
  let m
  if ((m = /^(?:第\s*([一二三四五六七八九十\d]+)\s*(?:部分|部|篇|编)|part\s+([ivxlc]+|\d+))/i.exec(label))) {
    const n = m[1] ? parseCnNumber(m[1]) : (parseRoman(m[2]) ?? Number(m[2]))
    if (n) return `part:${n}`
  }
  if ((m = /^(?:第\s*([一二三四五六七八九十\d]+)\s*章|chapter\s+([ivxlc]+|\d+)|chapitre\s+([ivxlc]+|\d+))/i.exec(label))) {
    const n = m[1] ? parseCnNumber(m[1]) : (parseRoman(m[2] ?? m[3]) ?? Number(m[2] ?? m[3]))
    if (n) return `chapter:${n}`
  }
  if ((m = /^(?:附录|appendix|annexe)\s*([a-z]|[一二三四五六七八九十\d]+)/i.exec(label))) {
    const raw = m[1].toLowerCase()
    const n = parseCnNumber(raw)
    return `appendix:${n ?? raw}`
  }
  if ((m = /^(\d{1,2})[.、]\s+\S/.exec(label)) && !/^\d{1,2}\.\d/.test(label)) {
    return `num:${Number(m[1])}`
  }
  if ((m = /^([ivxlc]+)[.、]\s+\S/i.exec(label))) {
    const n = parseRoman(m[1])
    if (n) return `roman:${n}`
  }
  return null
}

export function parseDecimalHeading(text) {
  const label = headingLabel(String(text ?? '')).normalize('NFKC').trim()
  const m = /^(\d{1,2})\.(\d{1,2})(?:\.(\d{1,2}))?(?:\.(\d{1,2}))?(?!\d)(?:\s|[:：—\-]|$)/.exec(label)
  if (!m) return null
  const parts = [m[1], m[2], m[3], m[4]].filter(Boolean).map(Number)
  // Avoid years or page ranges like 19.30? Year is 4 digits so excluded by \d{1,2}
  return { depth: parts.length, parts, prefix: parts.join('.') }
}

function findTocLocation(blocks) {
  const idx = blocks.findIndex(b => b.type === 'heading' && TOC_HEADING_RE.test(headingLabel(b.text)))
  if (idx < 0) return null
  const listIndices = []
  for (let i = idx + 1; i < blocks.length && blocks[i].type !== 'heading'; i++) {
    if (!/\[\[#|\]\(#/.test(blocks[i].text)) break
    listIndices.push(i)
  }
  if (!listIndices.length) return null
  return { headingIdx: idx, listIndices }
}

function matchHeadingForTarget(blocks, target, { startFrom = 0, preferLevel = 2, used = null } = {}) {
  const normTarget = normalizeHeadingKey(target)
  const normNoDash = normTarget.replace(/-/g, '')
  const matches = h => {
    const nh = normalizeHeadingKey(h.text)
    return nh === normTarget || nh.replace(/-/g, '') === normNoDash
  }
  const search = (from, levelFilter, skipUsed) => {
    for (let i = from; i < blocks.length; i++) {
      const b = blocks[i]
      if (b.type !== 'heading') continue
      if (levelFilter && b.level !== levelFilter) continue
      if (skipUsed && used?.has(i)) continue
      if (matches(b)) return i
    }
    return -1
  }
  // Prefer unused H2 in monotonic order, then any heading in monotonic order, then from top
  let hit = search(startFrom, preferLevel, true)
  if (hit >= 0) return hit
  hit = search(startFrom, null, true)
  if (hit >= 0) return hit
  hit = search(0, preferLevel, true)
  if (hit >= 0) return hit
  hit = search(0, null, true)
  if (hit >= 0) return hit
  hit = search(startFrom, preferLevel, false)
  if (hit >= 0) return hit
  return search(0, null, false)
}

function isBareChapterOrPartHeading(text) {
  const label = headingLabel(String(text ?? '')).normalize('NFKC').trim()
  return /^(?:第\s*[一二三四五六七八九十\d]+\s*(?:章|部分|部|篇|编)|chapter\s+(?:[ivxlc]+|\d+)|chapitre\s+(?:[ivxlc]+|\d+)|part\s+(?:[ivxlc]+|\d+)|[一二三四五六七八九十]+|[ivxlc]+|\d{1,2})$/i.test(label)
}

function detectChapterStyle(label) {
  if (/^第\s*[一二三四五六七八九十]+\s*章/.test(label)) return 'cn'
  if (/^第\s+\d+\s+章/.test(label)) return 'spaced-arabic'
  if (/^第\d+章/.test(label)) return 'arabic'
  return null
}

/**
 * Inspect whole-document heading structure and TOC integrity.
 * Used during review preparation, review assembly gating, and TOC rebuilding.
 */
export function inspectDocumentStructure(sourceText, targetText, options = {}) {
  const srcBlocks = markdownBlocks(String(sourceText ?? ''))
  const dstBlocks = markdownBlocks(String(targetText ?? ''))
  const paired = srcBlocks.length === dstBlocks.length
  const tocLoc = findTocLocation(dstBlocks)
  const tocMatchedIndices = new Set()
  const tocEntries = []
  const issues = []

  const addIssue = (issue) => {
    issues.push({ blocking: false, ...issue })
  }

  if (tocLoc) {
    let cursor = tocLoc.listIndices.at(-1) + 1
    for (const li of tocLoc.listIndices) {
      const b = dstBlocks[li]
      const lines = b.text.split('\n')
      for (const line of lines) {
        const trimmed = line.trim()
        if (!trimmed) continue
        const matches = [...trimmed.matchAll(ANY_TOC_LINK_RE)]
        if (!matches.length) continue
        for (const m of matches) {
          let target = m[1] ?? m[4]
          try { target = decodeURIComponent(target) } catch {}
          const alias = m[2] ?? m[3] ?? null
          const hasFootnote = /\[\^[^\]]+\]/.test(target)
          const matchedIdx = matchHeadingForTarget(dstBlocks, target, {
            startFrom: cursor,
            preferLevel: 2,
            used: tocMatchedIndices,
          })
          const broken = matchedIdx < 0 || matchedIdx <= tocLoc.listIndices.at(-1)
          if (!broken) {
            tocMatchedIndices.add(matchedIdx)
            if (matchedIdx >= cursor) cursor = matchedIdx + 1
          }
          const entry = {
            blockId: 'B' + String(li + 1).padStart(4, '0'),
            line: b.line,
            raw: trimmed,
            target,
            alias,
            hasFootnote,
            matchedBlockId: broken ? null : 'B' + String(matchedIdx + 1).padStart(4, '0'),
            matchedLevel: broken ? null : dstBlocks[matchedIdx].level,
            broken,
          }
          tocEntries.push(entry)
          if (broken) {
            addIssue({
              type: 'broken_toc_link',
              blocking: true,
              blockId: entry.blockId,
              line: b.line,
              message: `目录链接失效，找不到对应标题：[[#${target}]]`,
            })
          } else if (hasFootnote) {
            addIssue({
              type: 'toc_link_footnote',
              blocking: false,
              blockId: entry.blockId,
              line: b.line,
              message: `目录链接含脚注标记，应移除目录中的脚注锚点：${target}`,
            })
          }
        }
      }
    }
  }

  const headings = []
  const tocCutoff = tocLoc ? tocLoc.listIndices.at(-1) : -1
  for (let i = 0; i < dstBlocks.length; i++) {
    const b = dstBlocks[i]
    if (b.type !== 'heading') continue
    const blockId = 'B' + String(i + 1).padStart(4, '0')
    const label = headingLabel(b.text)
    const srcText = paired ? srcBlocks[i].text : ''
    headings.push({
      index: i,
      blockId,
      line: b.line,
      level: b.level,
      text: b.text,
      label,
      sourceText: srcText,
      inToc: tocMatchedIndices.has(i),
      isTocHeading: tocLoc?.headingIdx === i,
    })
  }

  // Analyze heading-level & structural anomalies
  const bodyHeadings = headings.filter(h => !h.isTocHeading && h.index > tocCutoff && !(h.index === 0 && h.level === 1))
  const hasChapterH2 = Boolean(tocLoc) || bodyHeadings.some(h => h.level === 2 && /^(?:第\s*[一二三四五六七八九十\d]+\s*(?:章|部分|部)|chapter\s+|part\s+|引言|导论|序言|前言|结论)/i.test(h.label))

  // Track decimal depths and sibling levels
  const decimalDepthLevels = new Map() // depth -> Map(level -> headings[])
  const chapterStyles = new Map() // style -> headings[]
  const seenH2Labels = new Map() // norm -> headings[]

  for (let hi = 0; hi < bodyHeadings.length; hi++) {
    const h = bodyHeadings[hi]
    const rawTitle = h.text.replace(/^#+\s*/, '').trim()

    // 1. Pseudo-headings
    if (/^[*\u2022\u2027·—\-_=~•★☆❖◆]+$/.test(rawTitle)) {
      addIssue({
        type: 'pseudo_heading_ornament',
        blocking: true,
        blockId: h.blockId,
        line: h.line,
        message: `空转节符号不应保留为标题，应降为普通段落：${h.text}`,
      })
      continue
    }
    if (/(?:\.\s*){4,}\d+\s*$|…{2,}\s*\d+\s*$/.test(rawTitle)) {
      addIssue({
        type: 'pseudo_heading_toc_entry',
        blocking: true,
        blockId: h.blockId,
        line: h.line,
        message: `原书印刷目录条目（带页码引导点）不应标为标题，应降为普通段落：${h.text.slice(0, 60)}`,
      })
      continue
    }
    if (/^\d+(?:[–\-]\d+)?(?:n\d+)?(?:,\s*\d+(?:[–\-]\d+)?(?:n\d+)?)+/.test(rawTitle)) {
      addIssue({
        type: 'pseudo_heading_index_entry',
        blocking: true,
        blockId: h.blockId,
        line: h.line,
        message: `索引页码行误标为标题，应降为普通段落：${h.text.slice(0, 60)}`,
      })
      continue
    }
    if (/^[（(]\d+[）)]\s*\S+[。？！.?!]$/.test(h.label)) {
      addIssue({
        type: 'pseudo_heading_numbered_sentence',
        blocking: false,
        blockId: h.blockId,
        line: h.line,
        message: `带句号的编号论点句疑似误标为标题，请核对上下文是否应降为正文段：${h.text.slice(0, 60)}`,
      })
    }

    // 2. Source title truncated when next block was commented out as split heading
    if (paired && h.index + 1 < srcBlocks.length) {
      const nextSrc = srcBlocks[h.index + 1]
      const nextDst = dstBlocks[h.index + 1]
      const unitSrc = extractUnitKey(h.sourceText)
      const unitDst = extractUnitKey(h.text)
      if (
        COMMENT_BLOCK_RE.test(nextSrc.text.trim())
        && !/活页眉|running\s*header/i.test(nextDst.text)
        && isBareChapterOrPartHeading(h.sourceText)
        && !isBareChapterOrPartHeading(h.text)
        && unitSrc
        && unitDst === unitSrc
      ) {
        addIssue({
          type: 'source_title_truncated',
          blocking: true,
          blockId: h.blockId,
          line: h.line,
          message: `译文已合并分拆章题，但原文 ${h.blockId}（${h.sourceText}）仍缺副题（被注释在下一块 ${'B' + String(h.index + 2).padStart(4, '0')}），须在补丁中提供完整 source 字段同步合并原文标题`,
        })
      }
    }

    // 3. Split headings (consecutive bare chapter/part heading + title heading)
    if (hi + 1 < bodyHeadings.length && bodyHeadings[hi + 1].index === h.index + 1) {
      const next = bodyHeadings[hi + 1]
      if (isBareChapterOrPartHeading(h.text)) {
        addIssue({
          type: 'split_heading',
          blocking: false,
          blockId: h.blockId,
          line: h.line,
          message: `疑似多行分拆标题（${h.text} + ${next.text}），建议合并至 ${h.blockId} 并将 ${next.blockId} 转为 HTML 注释占位`,
        })
      }
    }

    // 4. Whole-title wrapping emphasis (*...* or **...**)
    if (/^(?:\*\*[^*]+\*\*|\*[^*]+\*)$/.test(rawTitle) || /^(?:第\s*[一二三四五六七八九十\d]+\s*(?:章|部分)|chapter\s+\S+|part\s+\S+|\d+(?:\.\d+)*)\s+\*[^*]+\*$/i.test(rawTitle)) {
      addIssue({
        type: 'heading_wrapping_emphasis',
        blocking: false,
        blockId: h.blockId,
        line: h.line,
        message: `标题整段包裹斜体/粗体标记，建议去除多余星号以保持目录整洁：${h.text.slice(0, 60)}`,
      })
    }

    // 5. Chapter numbering style tracking
    if (h.level === 2) {
      const style = detectChapterStyle(h.label)
      if (style) {
        if (!chapterStyles.has(style)) chapterStyles.set(style, [])
        chapterStyles.get(style).push(h)
      }
      const norm = normalizeHeadingKey(h.text)
      if (norm) {
        if (!seenH2Labels.has(norm)) seenH2Labels.set(norm, [])
        seenH2Labels.get(norm).push(h)
      }
      if (tocLoc && !h.inToc && !/^目录$/i.test(h.label)) {
        addIssue({
          type: 'unlinked_h2_heading',
          blocking: false,
          blockId: h.blockId,
          line: h.line,
          message: `二级标题（##）未出现在文首目录中；若为章内小节请降级为 ###，若为独立章节请同步纳入目录：${h.text.slice(0, 60)}`,
        })
      }
    }

    // 6. Decimal section hierarchy (X.Y, X.Y.Z)
    const dec = parseDecimalHeading(h.text)
    if (dec) {
      if (!decimalDepthLevels.has(dec.depth)) decimalDepthLevels.set(dec.depth, new Map())
      const byLevel = decimalDepthLevels.get(dec.depth)
      if (!byLevel.has(h.level)) byLevel.set(h.level, [])
      byLevel.get(h.level).push({ ...h, dec })

      if (dec.depth === 2 && h.level === 2 && hasChapterH2 && !h.inToc) {
        addIssue({
          type: 'decimal_section_at_h2',
          blocking: true,
          blockId: h.blockId,
          line: h.line,
          message: `章内分节标题（${dec.prefix}）误标为 ##（与章并列），应降级为 ###：${h.text.slice(0, 60)}`,
        })
      }
      if (dec.depth === 3 && h.level <= 3 && hasChapterH2) {
        // Check if parent X.Y exists at level >= h.level (i.e., X.Y.Z is not strictly deeper than X.Y)
        const parentPrefix = `${dec.parts[0]}.${dec.parts[1]}`
        const parent = bodyHeadings.slice(0, hi).reverse().find(prev => parseDecimalHeading(prev.text)?.prefix === parentPrefix)
        if (parent && h.level <= parent.level) {
          addIssue({
            type: 'decimal_subsection_level_mismatch',
            blocking: true,
            blockId: h.blockId,
            line: h.line,
            message: `三级小节（${dec.prefix}）层级 H${h.level} 未深于所属节 ${parentPrefix}（H${parent.level}），应调整为 ${'#'.repeat(Math.min(6, parent.level + 1))}：${h.text.slice(0, 60)}`,
          })
        }
      }
    }
  }

  // Check mixed levels across same decimal depth (e.g., some X.Y.Z at H4 and others at H3)
  for (const [depth, byLevel] of decimalDepthLevels.entries()) {
    if (byLevel.size > 1 && hasChapterH2) {
      const expectedLevel = depth + 1 // depth 2 (X.Y) -> H3, depth 3 (X.Y.Z) -> H4
      for (const [lvl, items] of byLevel.entries()) {
        if (lvl === expectedLevel) continue
        for (const h of items) {
          if (issues.some(x => x.blockId === h.blockId && (x.type === 'decimal_section_at_h2' || x.type === 'decimal_subsection_level_mismatch'))) continue
          addIssue({
            type: 'decimal_level_inconsistency',
            blocking: true,
            blockId: h.blockId,
            line: h.line,
            message: `${depth} 级编号节（${h.dec.prefix}）层级 H${lvl} 与全书标准层级 H${expectedLevel} 不一致：${h.text.slice(0, 60)}`,
          })
        }
      }
    }
  }

  // Check mixed chapter numbering styles
  if (chapterStyles.size > 1) {
    const sorted = [...chapterStyles.entries()].sort((a, b) => b[1].length - a[1].length)
    const minority = sorted.slice(1).flatMap(([, items]) => items)
    for (const h of minority) {
      addIssue({
        type: 'inconsistent_chapter_numbering',
        blocking: false,
        blockId: h.blockId,
        line: h.line,
        message: `章号格式与全书主流风格不统一（如混用“第一章”/“第2章”/“第 4 章”）：${h.text.slice(0, 60)}`,
      })
    }
  }

  // Check duplicate H2 titles (e.g., per-chapter ## 结论 colliding with book-level ## 结论)
  for (const [, items] of seenH2Labels.entries()) {
    if (items.length > 1) {
      for (const h of items) {
        addIssue({
          type: 'duplicate_h2_heading',
          blocking: false,
          blockId: h.blockId,
          line: h.line,
          message: `存在同名二级标题（共 ${items.length} 处）：${h.text.slice(0, 60)}；若其中部分为章内小节请降为 ###`,
        })
      }
    }
  }

  const blockingIssues = issues.filter(i => i.blocking)
  return {
    hasToc: Boolean(tocLoc),
    tocHeadingBlockId: tocLoc ? 'B' + String(tocLoc.headingIdx + 1).padStart(4, '0') : null,
    tocListBlockIds: tocLoc ? tocLoc.listIndices.map(i => 'B' + String(i + 1).padStart(4, '0')) : [],
    tocEntries,
    headings: headings.map(({ index, ...rest }) => rest),
    issues,
    blockingIssues,
    summary: {
      headingCount: headings.length,
      tocEntryCount: tocEntries.length,
      brokenTocLinks: tocEntries.filter(e => e.broken).length,
      issueCount: issues.length,
      blockingCount: blockingIssues.length,
    },
  }
}

function parseTocLineParts(line) {
  const m = /^(\s*[-+*]\s+)(.*)$/.exec(line)
  if (!m) return null
  const prefix = m[1], body = m[2]
  const lm = /\[\[#((?:[^\[\]|]|\[\^[^\]]+\]|\[(?!\^))+?)(?:\|((?:[^\[\]]|\[\^[^\]]+\]|\[(?!\^))+?))?\]\]/.exec(body)
  if (!lm) return { prefix, body, hasLink: false, target: body.replace(/（pdf[^）]*）|\(pdf[^)]*\)/gi, '').trim(), alias: null, suffix: (body.match(/(?:（pdf[^）]*）|\(pdf[^)]*\))\s*$/i)?.[0] ?? '').trim() }
  const before = body.slice(0, lm.index)
  const after = body.slice(lm.index + lm[0].length)
  return {
    prefix,
    before,
    hasLink: true,
    target: lm[1],
    alias: lm[2] ?? null,
    after,
    suffix: after.trim(),
  }
}

function replaceBlocksInText(text, blocks, replacements) {
  const lines = String(text ?? '').replace(/\r\n/g, '\n').split('\n')
  const sorted = [...replacements.entries()].sort((a, b) => b[0] - a[0])
  for (const [idx, newBlockText] of sorted) {
    const b = blocks[idx]
    lines.splice(b.line - 1, b.text.split('\n').length, ...newBlockText.split('\n'))
  }
  return lines.join('\n')
}

/**
 * Deterministically synchronize (or rebuild from H2) the front `## 目录` list block
 * in both `sourceText` and `targetText`, keeping block counts and footnote multisets aligned.
 */
export function syncTocBlock(sourceText, targetText, options = {}) {
  const { oldSource = null, oldTarget = null, rebuildFromH2 = false } = options
  const srcBlocks = markdownBlocks(String(sourceText ?? ''))
  const dstBlocks = markdownBlocks(String(targetText ?? ''))
  if (srcBlocks.length !== dstBlocks.length) {
    return { source: sourceText, target: targetText, changed: false }
  }
  const dstToc = findTocLocation(dstBlocks)
  const srcToc = findTocLocation(srcBlocks)
  if (!dstToc) {
    return { source: sourceText, target: targetText, changed: false }
  }
  const tocListIdx = dstToc.listIndices[0]
  const tocCutoff = dstToc.listIndices.at(-1)
  const hasPairedSrcToc = srcToc && srcToc.listIndices[0] === tocListIdx

  // Build old-heading -> current-heading index lookup when old snapshots exist
  const oldDstBlocks = oldTarget ? markdownBlocks(oldTarget) : null
  const oldSrcBlocks = oldSource ? markdownBlocks(oldSource) : null
  const oldLabelToCurIdx = new Map()
  if (oldDstBlocks && oldDstBlocks.length === dstBlocks.length) {
    for (let i = tocCutoff + 1; i < dstBlocks.length; i++) {
      if (oldDstBlocks[i].type === 'heading' && dstBlocks[i].type === 'heading') {
        const oldClean = cleanHeadingForLink(oldDstBlocks[i].text)
        const oldNorm = normalizeHeadingKey(oldDstBlocks[i].text)
        if (oldClean && !oldLabelToCurIdx.has(oldClean)) oldLabelToCurIdx.set(oldClean, i)
        if (oldNorm && !oldLabelToCurIdx.has(oldNorm)) oldLabelToCurIdx.set(oldNorm, i)
      }
    }
  }
  if (oldSrcBlocks && oldSrcBlocks.length === srcBlocks.length) {
    for (let i = tocCutoff + 1; i < srcBlocks.length; i++) {
      if (oldSrcBlocks[i].type === 'heading' && dstBlocks[i].type === 'heading') {
        const oldClean = cleanHeadingForLink(oldSrcBlocks[i].text)
        const oldNorm = normalizeHeadingKey(oldSrcBlocks[i].text)
        if (oldClean && !oldLabelToCurIdx.has(oldClean)) oldLabelToCurIdx.set(oldClean, i)
        if (oldNorm && !oldLabelToCurIdx.has(oldNorm)) oldLabelToCurIdx.set(oldNorm, i)
      }
    }
  }

  // Also map current source headings to index for cross-language TOC links
  const curSrcLabelToIdx = new Map()
  for (let i = tocCutoff + 1; i < srcBlocks.length; i++) {
    if (srcBlocks[i].type === 'heading' && dstBlocks[i].type === 'heading') {
      const c = cleanHeadingForLink(srcBlocks[i].text)
      const n = normalizeHeadingKey(srcBlocks[i].text)
      if (c && !curSrcLabelToIdx.has(c)) curSrcLabelToIdx.set(c, i)
      if (n && !curSrcLabelToIdx.has(n)) curSrcLabelToIdx.set(n, i)
    }
  }

  const dstLines = dstBlocks[tocListIdx].text.split('\n')
  const srcLines = hasPairedSrcToc ? srcBlocks[tocListIdx].text.split('\n') : null

  if (rebuildFromH2) {
    // Parse existing lines to retain page suffixes (e.g. （pdf 8–9）)
    const parsedOldDst = dstLines.map(parseTocLineParts).filter(Boolean)
    const parsedOldSrc = srcLines ? srcLines.map(parseTocLineParts).filter(Boolean) : []
    const h2Indices = []
    for (let i = tocCutoff + 1; i < dstBlocks.length; i++) {
      if (dstBlocks[i].type === 'heading' && dstBlocks[i].level === 2) h2Indices.push(i)
    }
    if (!h2Indices.length) return { source: sourceText, target: targetText, changed: false }

    const usedOld = new Set()
    const findSuffixFor = (hIdx) => {
      const dstClean = cleanHeadingForLink(dstBlocks[hIdx].text)
      const dstNorm = normalizeHeadingKey(dstBlocks[hIdx].text)
      const srcNorm = normalizeHeadingKey(srcBlocks[hIdx].text)
      const unitDst = extractUnitKey(dstBlocks[hIdx].text)
      const unitSrc = extractUnitKey(srcBlocks[hIdx].text)
      for (let k = 0; k < parsedOldDst.length; k++) {
        if (usedOld.has(k)) continue
        const p = parsedOldDst[k]
        const ps = parsedOldSrc[k]
        const pNorm = normalizeHeadingKey(p.target)
        const psNorm = ps ? normalizeHeadingKey(ps.target) : ''
        if (p.target === dstClean || pNorm === dstNorm || (psNorm && psNorm === srcNorm) || (pNorm && pNorm === srcNorm)) {
          usedOld.add(k)
          return p.suffix ? p.suffix : ''
        }
      }
      if (unitDst || unitSrc) {
        for (let k = 0; k < parsedOldDst.length; k++) {
          if (usedOld.has(k)) continue
          const p = parsedOldDst[k]
          const ps = parsedOldSrc[k]
          const u1 = extractUnitKey(p.target)
          const u2 = ps ? extractUnitKey(ps.target) : null
          if ((unitDst && (u1 === unitDst || u2 === unitDst)) || (unitSrc && (u1 === unitSrc || u2 === unitSrc))) {
            usedOld.add(k)
            return p.suffix ? p.suffix : ''
          }
        }
      }
      return ''
    }

    const newDstLines = []
    const newSrcLines = []
    for (const hIdx of h2Indices) {
      const suffix = findSuffixFor(hIdx)
      const dstTitle = cleanHeadingForLink(dstBlocks[hIdx].text)
      const srcTitle = cleanHeadingForLink(srcBlocks[hIdx].text)
      newDstLines.push(`- [[#${dstTitle}]]${suffix}`)
      newSrcLines.push(`- [[#${srcTitle}]]${suffix}`)
    }
    const nextDst = replaceBlocksInText(targetText, dstBlocks, new Map([[tocListIdx, newDstLines.join('\n')]]))
    const nextSrc = hasPairedSrcToc
      ? replaceBlocksInText(sourceText, srcBlocks, new Map([[tocListIdx, newSrcLines.join('\n')]]))
      : sourceText
    return {
      source: nextSrc,
      target: nextDst,
      changed: nextSrc !== sourceText || nextDst !== targetText,
    }
  }

  // Incremental repair/sync mode (default for applyReviewAudit):
  // Update every link in all TOC list blocks so renamed/normalized headings never break links.
  const dstReplacements = new Map()
  const srcReplacements = new Map()
  let cursor = tocCutoff + 1
  const usedHeadingIndices = new Set()

  for (const li of dstToc.listIndices) {
    const lines = dstBlocks[li].text.split('\n')
    const sLines = (srcToc && srcToc.listIndices.includes(li)) ? srcBlocks[li].text.split('\n') : null
    const sameLineCount = Boolean(sLines && sLines.length === lines.length)
    const outDst = []
    const outSrc = sLines ? [] : null

    for (let j = 0; j < lines.length; j++) {
      const line = lines[j]
      const sLine = sameLineCount ? sLines[j] : null
      const parsed = parseTocLineParts(line)
      if (!parsed || !parsed.hasLink) {
        outDst.push(line)
        if (outSrc && sLine !== null) outSrc.push(sLine)
        continue
      }
      const sParsed = sLine ? parseTocLineParts(sLine) : null
      let matchedIdx = -1

      // 1. Direct match via current dst headings
      const direct = matchHeadingForTarget(dstBlocks, parsed.target, {
        startFrom: cursor,
        preferLevel: 2,
        used: usedHeadingIndices,
      })
      if (direct > tocCutoff) matchedIdx = direct

      // 2. Match via old snapshot heading (when heading was renamed in this review!)
      if (matchedIdx < 0) {
        const byOld = oldLabelToCurIdx.get(parsed.target) ?? oldLabelToCurIdx.get(normalizeHeadingKey(parsed.target))
        if (byOld !== undefined && byOld > tocCutoff && dstBlocks[byOld].type === 'heading') {
          matchedIdx = byOld
        }
      }

      // 3. Match via paired source TOC link target -> current source heading
      if (matchedIdx < 0 && sParsed?.hasLink) {
        const srcHit = matchHeadingForTarget(srcBlocks, sParsed.target, {
          startFrom: cursor,
          preferLevel: 2,
          used: usedHeadingIndices,
        })
        if (srcHit > tocCutoff && dstBlocks[srcHit].type === 'heading') matchedIdx = srcHit
        if (matchedIdx < 0) {
          const byOldSrc = oldLabelToCurIdx.get(sParsed.target) ?? oldLabelToCurIdx.get(normalizeHeadingKey(sParsed.target))
          if (byOldSrc !== undefined && byOldSrc > tocCutoff && dstBlocks[byOldSrc].type === 'heading') matchedIdx = byOldSrc
        }
      }

      // 4. Match via target text matching current source heading (e.g., untranslated English link in Chinese TOC)
      if (matchedIdx < 0) {
        const bySrc = curSrcLabelToIdx.get(parsed.target) ?? curSrcLabelToIdx.get(normalizeHeadingKey(parsed.target))
        if (bySrc !== undefined && bySrc > tocCutoff && dstBlocks[bySrc].type === 'heading') matchedIdx = bySrc
      }

      // 5. Fallback: match by chapter/part/appendix unit key among unused H2s
      if (matchedIdx < 0) {
        const uKey = extractUnitKey(parsed.target) ?? (sParsed ? extractUnitKey(sParsed.target) : null)
        if (uKey) {
          for (let k = tocCutoff + 1; k < dstBlocks.length; k++) {
            if (usedHeadingIndices.has(k) || dstBlocks[k].type !== 'heading' || dstBlocks[k].level !== 2) continue
            if (extractUnitKey(dstBlocks[k].text) === uKey || extractUnitKey(srcBlocks[k].text) === uKey) {
              matchedIdx = k
              break
            }
          }
        }
      }

      if (matchedIdx > tocCutoff) {
        usedHeadingIndices.add(matchedIdx)
        if (matchedIdx >= cursor) cursor = matchedIdx + 1
        const newDstTarget = cleanHeadingForLink(dstBlocks[matchedIdx].text)
        const aliasPart = parsed.alias ? `|${parsed.alias}` : ''
        outDst.push(`${parsed.prefix}${parsed.before}[[#${newDstTarget}${aliasPart}]]${parsed.after}`)
        if (outSrc && sLine !== null) {
          if (sParsed?.hasLink) {
            const newSrcTarget = cleanHeadingForLink(srcBlocks[matchedIdx].text)
            const sAliasPart = sParsed.alias ? `|${sParsed.alias}` : ''
            outSrc.push(`${sParsed.prefix}${sParsed.before}[[#${newSrcTarget}${sAliasPart}]]${sParsed.after}`)
          } else {
            outSrc.push(sLine)
          }
        }
      } else {
        // Keep line as-is so inspectDocumentStructure flags it if truly broken
        outDst.push(line)
        if (outSrc && sLine !== null) outSrc.push(sLine)
      }
    }

    const joinedDst = outDst.join('\n')
    if (joinedDst !== dstBlocks[li].text) dstReplacements.set(li, joinedDst)
    if (outSrc && sameLineCount) {
      const joinedSrc = outSrc.join('\n')
      if (joinedSrc !== srcBlocks[li].text) srcReplacements.set(li, joinedSrc)
    }
  }

  const nextDst = dstReplacements.size ? replaceBlocksInText(targetText, dstBlocks, dstReplacements) : targetText
  const nextSrc = srcReplacements.size ? replaceBlocksInText(sourceText, srcBlocks, srcReplacements) : sourceText
  return {
    source: nextSrc,
    target: nextDst,
    changed: nextSrc !== sourceText || nextDst !== targetText,
  }
}
