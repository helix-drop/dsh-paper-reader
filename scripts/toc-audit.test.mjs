import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { inspectDocumentStructure, syncTocBlock } from '../modules/pipeline/toc-audit.js'
import { readerOutline } from '../modules/pipeline/reader.js'
import { bilingualMarkdown } from '../modules/pipeline/publication.js'
import { markdownBlocks, checkMarkdownPair } from '../modules/pipeline/markdown.js'
import { prepareReviewAudit, assembleReviewAudit, applyReviewAudit, buildAgyReviewPrompt } from '../modules/pipeline/review-audit.js'

test('readerOutline matches TOC links containing footnote markers and resolves duplicate headings monotonically', () => {
  const md = [
    '# 测试书',
    '',
    '## 目录',
    '',
    '- [[#第一章 开端]]（pdf 1–10）',
    '- [[#*课程概要*[^c027-p479_*]]]（pdf 11–20）',
    '- [[#结论]]（pdf 21–30）',
    '',
    '## 第一章 开端',
    '',
    '正文。',
    '',
    '### 结论',
    '',
    '第一章小结。',
    '',
    '## *课程概要*[^c027-p479_*]',
    '',
    '概要正文。',
    '',
    '## 结论',
    '',
    '全书结论。',
    '',
    '[^c027-p479_*]: 脚注说明。',
  ].join('\n')

  const blocks = markdownBlocks(md)
  const ro = readerOutline(blocks)
  assert.equal(ro.directoryLinks.length, 3)
  assert.deepEqual(
    ro.outline.map(o => `${o.level}:${o.label}`),
    ['1:第一章 开端', '3:结论', '1:课程概要', '1:结论'],
  )

  // Also ensure a top-level book ## 结论 immediately after a chapter ### 结论 + ### 注释 is never dropped by lastLabel dedup
  const md2 = [
    '# 测试书2',
    '',
    '## 目录',
    '',
    '- [[#第三章]]',
    '- [[#结论]]',
    '',
    '## 第三章',
    '',
    '### 结论',
    '',
    '### 注释',
    '',
    '## 结论',
    '',
    '全书结论。',
  ].join('\n')
  const ro2 = readerOutline(markdownBlocks(md2))
  assert.deepEqual(
    ro2.outline.map(o => `${o.level}:${o.label}`),
    ['1:第三章', '3:结论', '1:结论'],
  )
})

test('bilingualMarkdown rewrites TOC links that contain footnote markers cleanly', () => {
  const src = '## 目录\n\n- [[#*Course Summary*[^c1-*]]]\n\n## *Course Summary*[^c1-*]\n\nText.\n\n[^c1-*]: Note.\n'
  const dst = '## 目录\n\n- [[#*课程概要*[^c1-*]]]\n\n## *课程概要*[^c1-*]\n\n正文。\n\n[^c1-*]: 注释。\n'
  const out = bilingualMarkdown(src, dst)
  assert.match(out, /\[\[#\*课程概要\* \\\| \*Course Summary\*\]\]/)
})

test('inspectDocumentStructure detects broken TOC links, decimal level inversions, pseudo headings, and source title truncation', () => {
  const src = [
    '# Book',
    '',
    '## 目录',
    '',
    '- [[#CHAPTER 1 What Is X?]]（pdf 1–20）',
    '- [[#CHAPTER 2 Y]]（pdf 21–40）',
    '',
    '## CHAPTER I',
    '',
    '<!-- What Is X? -->',
    '',
    '### 1.1 Intro',
    '',
    '## 1.2 Second Section',
    '',
    '#### 1.2.1 Sub A',
    '',
    '### 1.2.2 Sub B',
    '',
    '## *',
    '',
    '### Lecture 1 . . . . . . . . 64',
    '',
    '## 51–53, 235n183 EEG, x, 50,',
    '',
    '## CHAPTER 2 *Y*',
  ].join('\n')
  const dst = [
    '# 书名',
    '',
    '## 目录',
    '',
    '- [[#第1章 什么是X？]]（pdf 1–20）',
    '- [[#第2章 错链Y]]（pdf 21–40）',
    '',
    '## 第一章 什么是X？',
    '',
    '<!-- ## 什么是X？ -->',
    '',
    '### 1.1 引言',
    '',
    '## 1.2 第二节',
    '',
    '#### 1.2.1 小节A',
    '',
    '### 1.2.2 小节B',
    '',
    '## *',
    '',
    '### 第一讲 . . . . . . . . 64',
    '',
    '## 51–53, 235n183 脑电图, x, 50,',
    '',
    '## 第2章 *Y*',
  ].join('\n')

  const audit = inspectDocumentStructure(src, dst)
  const types = new Set(audit.blockingIssues.map(i => i.type))
  assert.ok(types.has('broken_toc_link'), 'should flag broken TOC links')
  assert.ok(types.has('source_title_truncated'), 'should flag truncated source heading after comment merge')
  assert.ok(types.has('decimal_section_at_h2'), 'should flag X.Y at H2')
  assert.ok(types.has('decimal_level_inconsistency'), 'should flag mixed X.Y.Z levels')
  assert.ok(types.has('pseudo_heading_ornament'), 'should flag bare asterisk heading')
  assert.ok(types.has('pseudo_heading_toc_entry'), 'should flag dot-leader printed TOC heading')
  assert.ok(types.has('pseudo_heading_index_entry'), 'should flag index page-list heading')
})

test('syncTocBlock rebuilds both source and target TOCs from H2 while preserving page ranges and stripping footnotes', () => {
  const src = [
    '# Book',
    '',
    '## 目录',
    '',
    '- [[#CHAPTER 1 Old]]（pdf 1–20）',
    '- [[#*Summary*[^c2-*]]]（pdf 21–30）',
    '',
    '## CHAPTER 1 New Title',
    '',
    '### 1.1 Sub',
    '',
    '## Summary[^c2-*]',
    '',
    '## Conclusion',
    '',
    '[^c2-*]: Note.',
  ].join('\n')
  const dst = [
    '# 书名',
    '',
    '## 目录',
    '',
    '- [[#第1章 旧题]]（pdf 1–20）',
    '- [[#*概要*[^c2-*]]]（pdf 21–30）',
    '',
    '## 第1章 新标题',
    '',
    '### 1.1 小节',
    '',
    '## 概要[^c2-*]',
    '',
    '## 结论',
    '',
    '[^c2-*]: 注释。',
  ].join('\n')

  const rebuilt = syncTocBlock(src, dst, { rebuildFromH2: true })
  assert.equal(rebuilt.changed, true)
  assert.ok(rebuilt.target.includes('- [[#第1章 新标题]]（pdf 1–20）'))
  assert.ok(rebuilt.target.includes('- [[#概要]]（pdf 21–30）'))
  assert.ok(rebuilt.target.includes('- [[#结论]]'))
  assert.ok(rebuilt.source.includes('- [[#CHAPTER 1 New Title]]（pdf 1–20）'))
  assert.ok(rebuilt.source.includes('- [[#Summary]]（pdf 21–30）'))
  assert.ok(rebuilt.source.includes('- [[#Conclusion]]'))
  assert.equal(checkMarkdownPair(rebuilt.source, rebuilt.target).passed, true)
  const postAudit = inspectDocumentStructure(rebuilt.source, rebuilt.target)
  assert.equal(postAudit.summary.brokenTocLinks, 0)
  assert.equal(postAudit.summary.blockingCount, 0)
})

test('review pipeline writes toc-audit.json, injects heading hints, blocks decimal inversions, and syncs TOC on apply', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'toc-audit-review-'))
  try {
    const srcFile = path.join(root, 'source.md')
    const dstFile = path.join(root, 'translation.md')
    const src = [
      '# Book',
      '',
      '## 目录',
      '',
      '- [[#Chapter 1 First]]（pdf 1–10）',
      '',
      '## Chapter 1 First',
      '',
      '### 1.1 Alpha',
      '',
      'Body A.',
      '',
      '## 1.2 Beta',
      '',
      'Body B.',
    ].join('\n')
    const dst = [
      '# 书名',
      '',
      '## 目录',
      '',
      '- [[#第1章 旧标题]]（pdf 1–10）',
      '',
      '## 第1章 第一章',
      '',
      '### 1.1 甲',
      '',
      '正文甲。',
      '',
      '## 1.2 乙',
      '',
      '正文乙。',
    ].join('\n')
    await fs.writeFile(srcFile, src)
    await fs.writeFile(dstFile, dst)
    const manager = {
      root,
      dir: () => root,
      original: async t => (t.sourceRevision ? t.sourceRevision.path : srcFile),
    }
    const task = { id: 'toc-test', name: '测试书', translationPath: dstFile }
    const prep = await prepareReviewAudit(manager, task)

    // 1. toc-audit.json created and packet row receives heading_structure hint
    const savedAudit = JSON.parse(await fs.readFile(path.join(prep.auditDir, 'toc-audit.json'), 'utf8'))
    assert.ok(savedAudit.blockingIssues.some(i => i.type === 'decimal_section_at_h2'))
    const p1 = JSON.parse(await fs.readFile(path.join(prep.auditDir, 'packets/001.json'), 'utf8'))
    const row12 = p1.find(r => r.translation === '## 1.2 乙')
    assert.ok(row12.hints?.some(h => h.type === 'heading_structure' && h.code === 'decimal_section_at_h2'))

    // 2. Prompt directs orchestrator to toc-audit.json
    const prompt = buildAgyReviewPrompt(manager, task, prep)
    assert.ok(prompt.includes('toc-audit.json'))

    // 3. Passing packet without fixing ## 1.2 fails structural gate in assembleReviewAudit
    await fs.writeFile(path.join(prep.auditDir, 'results/001.json'), JSON.stringify({
      packet: '001',
      status: 'pass',
      patches: [],
    }))
    const blocked = await assembleReviewAudit(manager, task)
    assert.equal(blocked.complete, false)
    assert.ok(blocked.errors.some(e => e.error.includes('decimal_section_at_h2')))

    // 4. Fixing ## 1.2 -> ### 1.2 passes gate and applyReviewAudit repairs TOC link automatically
    await fs.writeFile(path.join(prep.auditDir, 'results/001.json'), JSON.stringify({
      packet: '001',
      status: 'pass',
      patches: [
        { blockId: row12.blockId, edits: [{ old: '## 1.2 乙', new: '### 1.2 乙' }], reason: '章内分节降为三级标题' },
      ],
    }))
    const okVal = await assembleReviewAudit(manager, task)
    assert.equal(okVal.complete, true)
    assert.equal(okVal.tocAudit.brokenTocLinks, 0)
    assert.equal(okVal.tocAudit.blockingCount, 0)

    await applyReviewAudit(manager, task)
    const finalDst = await fs.readFile(task.translationPath, 'utf8')
    const finalSrc = await fs.readFile(await manager.original(task), 'utf8')
    assert.ok(finalDst.includes('- [[#第1章 第一章]]（pdf 1–10）'))
    assert.ok(finalDst.includes('### 1.2 乙'))
    assert.ok(finalSrc.includes('### 1.2 Beta'))
    assert.equal(checkMarkdownPair(finalSrc, finalDst).passed, true)
  } finally {
    await fs.rm(root, { recursive: true, force: true })
  }
})
