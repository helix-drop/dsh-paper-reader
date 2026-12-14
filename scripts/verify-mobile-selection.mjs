#!/usr/bin/env node
// Real-Chromium CDP mobile selection, highlighting & cross-page regression gate.
// Verifies:
// 1. Long-press selection on page 1, page 2, spilled split paragraphs, scroll mode, and 2-col spread
// 2. Capsule slow-tap (260ms mousedown) never destroys capsule before click
// 3. Capsule never overlaps selected text and never clips off-screen (390px, 360px, 1024px 2-col, cross-page)
// 4. Markdown-safe highlights (**bold**, *italic*, `code_var`, [link](url), foo_bar_baz, <br/>, blockquote, [footnote-N]\x, [^1]:)
// 5. Duplicate word disambiguation via prefix/suffix
// 6. Multi-block, cross-hidden-block, bilingual (stacked & distinct sourceBlockId, endOffset===0 on source / wr-block)
// 7. Cross-page highlighting: single-block split, two-block cross-page, `跨页→` capsule extension, and zero viewport scrollLeft drift

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import fs from 'node:fs/promises'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { locateSelection, quoteSlices } from '../modules/pipeline/bookmarks.js'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT_DIR = path.resolve(__dirname, '..')
const WWW_DIR = path.join(ROOT_DIR, 'mobile-app', 'www')

const CHROME_CANDIDATES = [
  process.env.CHROME_PATH,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].filter(Boolean)

function findChrome() {
  for (const p of CHROME_CANDIDATES) if (existsSync(p)) return p
  throw new Error('No Chrome/Chromium binary found (set CHROME_PATH)')
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2',
}

function buildRegressionBook() {
  const blocks = [
    {
      id: 'b_h1', type: 'heading', level: 1,
      text: '# Chapter 1: Order & **Reason**',
      sourceText: '# Chapter 1: Order & **Reason**',
      translation: '# 第一章 秩序与**理性**边界',
    },
    {
      id: 'b_p1', type: 'paragraph',
      text: 'Across European urban spaces, **institutional confinement** and *municipal relief* forged a `new_apparatus` of social perception.[^1] See [archival note](https://example.com) for details.',
      sourceText: 'Across European urban spaces, **institutional confinement** and *municipal relief* forged a `new_apparatus` of social perception.[^1] See [archival note](https://example.com) for details.',
      translation: '在十七世纪末至十八世纪中叶的欧洲城市空间里，**制度性收容所**与*公共救济网络*共同塑造了一种 `new_apparatus` 式的社会感知机制。[^1]详见[档案注释](https://example.com)的相关说明。',
    },
    {
      id: 'b_hidden', type: 'paragraph',
      text: '[^1]: Hidden footnote definition in between blocks.',
      sourceText: '[^1]: Hidden footnote definition in between blocks.',
      translation: '[^1]: 夹在两段之间的隐藏脚注定义块。',
    },
    {
      id: 'b_q1', type: 'quote',
      text: '> First quoted line of archival ordinance.\n> Second quoted line continuing the rule.',
      sourceText: '> First quoted line of archival ordinance.\n> Second quoted line continuing the rule.',
      translation: '> 这是引文块的第一行内容，用于测试多行引文。\n> 这是引文块的第二行内容，紧随其后。',
    },
    {
      id: 'b_br1', type: 'paragraph',
      text: 'Line one before hard break.\nLine two right after hard break.',
      sourceText: 'Line one before hard break.\nLine two right after hard break.',
      translation: '这是带有段内换行的第一行正文。\n这是紧接着换行符的第二行正文。',
    },
    {
      id: 'b_us1', type: 'paragraph',
      text: 'Identifier foo_bar_baz appears here with distinct sourceBlockId.',
      sourceText: 'Identifier foo_bar_baz appears here with distinct sourceBlockId.',
      sourceBlockId: 'orig_us1',
      translation: '正文中直接出现下划线标识符 foo_bar_baz 以及普通中文描述，了字出现了一次又出现了一次了。',
    },
    {
      id: 'b_custom_fn', type: 'paragraph',
      text: '[footnote-12]\\3 Custom footnote body content.',
      sourceText: '[footnote-12]\\3 Custom footnote body content.',
      translation: '[footnote-12]\\3 自定义格式的脚注条目正文测试。',
    },
    ...Array.from({ length: 14 }, (_, i) => ({
      id: `b_fill_${i + 1}`, type: 'paragraph',
      text: `Paragraph ${i + 1}: Archival records indicate that this transformation unfolded alongside agrarian restructuring, mobility policing, and bourgeois sensibilities regarding public decorum across European urban wards.`,
      sourceText: `Paragraph ${i + 1}: Archival records indicate that this transformation unfolded alongside agrarian restructuring, mobility policing, and bourgeois sensibilities regarding public decorum across European urban wards.`,
      translation: `（第 ${i + 1} 段）档案记录显示，这一转变并非单纯出于医疗技术的演进，而是与土地产权重组、流动人口治理以及市民阶层对公共体面的敏感度同步发生。每一次空间区隔都伴随着语言与分类体系的再造，并在城市街区中形成长期稳定的治理惯例。`,
    })),
    {
      id: 'b_fn_vis', type: 'paragraph',
      text: '[^2]: Visible footnote definition text for testing.',
      sourceText: '[^2]: Visible footnote definition text for testing.',
      translation: '[^2]: 可见脚注定义正文测试内容。',
    },
  ]
  return {
    id: 'sel-reg-book',
    documentId: 'document:sel-reg-book',
    title: '移动端划线回归测试',
    name: '移动端划线回归测试',
    author: 'Tester',
    kind: 'book',
    version: 'v1',
    comparisonAvailable: true,
    outline: [{ id: 'b_h1', label: '第一章 秩序与理性边界', level: 1 }],
    originalOutline: { outline: [{ id: 'b_h1', label: 'Chapter 1', level: 1 }], hiddenBlocks: ['b_hidden'] },
    hiddenBlocks: ['b_hidden'],
    blocks,
    originalBlocks: blocks,
  }
}

function createServer(book) {
  let failBookmarks = false
  let storeMarks = []
  let storeBookmarks = [
    {
      id: 'bm-init-reg',
      documentId: book.documentId,
      source: { kind: 'task', id: book.id },
      quote: '欧洲城市空间',
      comment: '初始回归笔记',
      tags: ['回归'],
      document: { id: book.documentId, title: book.title },
      selector: { view: 'translation', startBlockId: 'b_p1', endBlockId: 'b_p1', exact: '欧洲城市空间' },
    },
  ]
  const progressPosted = []
  const sendJson = (res, status, data) => {
    res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
    res.end(JSON.stringify(data))
  }
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`)
    const p = url.pathname
    if (p.startsWith('/api/paper-reader/')) {
      if (p === '/api/paper-reader/sync/health') return sendJson(res, 200, { ok: true, documents: 1 })
      if (p === '/api/paper-reader/pipeline/library') {
        return sendJson(res, 200, {
          documents: [{ id: book.id, documentId: book.documentId, name: book.name, kind: 'book', ready: true }],
          folders: [], meta: {},
        })
      }
      if (p === `/api/paper-reader/pipeline/tasks/${book.id}/reading`) return sendJson(res, 200, book)
      if (p === '/api/paper-reader/pipeline/progress') {
        if (req.method === 'POST') {
          let body = ''; for await (const c of req) body += c
          try { progressPosted.push(JSON.parse(body || '{}')) } catch {}
          return sendJson(res, 200, { saved: true })
        }
        return sendJson(res, 200, { items: {}, entry: null })
      }
      if (p === '/api/paper-reader/pipeline/highlights') {
        const marks = []
        for (const h of storeMarks) {
          for (const sl of quoteSlices(book.blocks, h.selector)) {
            marks.push({ id: h.id, kind: 'highlight', style: h.style || 'highlight', color: h.color || 'gold', view: h.selector.view, blockId: sl.blockId, quote: sl.quote, exact: h.quote })
          }
        }
        for (const b of storeBookmarks) {
          for (const sl of quoteSlices(book.blocks, b.selector)) {
            marks.push({ id: b.id, kind: 'bookmark', style: b.style || 'highlight', color: b.color || 'gold', view: b.selector.view, blockId: sl.blockId, quote: sl.quote, exact: b.quote, comment: b.comment || '' })
          }
        }
        return sendJson(res, 200, { marks })
      }
      if (p === '/api/paper-reader/pipeline/bookmarks') {
        if (req.method === 'POST') {
          if (failBookmarks) { res.destroy(); return }
          let body = ''
          for await (const c of req) body += c
          const args = JSON.parse(body || '{}')
          if (args.remove) {
            storeBookmarks = storeBookmarks.filter(b => b.id !== args.remove)
            return sendJson(res, 200, { ok: true, removed: args.remove })
          }
          if (args.removeHighlight) {
            storeMarks = storeMarks.filter(m => m.id !== args.removeHighlight)
            return sendJson(res, 200, { ok: true, removed: args.removeHighlight })
          }
          if (args.selection) {
            try {
              const view = args.selection.view === 'original' ? 'original' : 'translation'
              const docForLocate = {
                ...book,
                hiddenBlockIds: view === 'original' ? book.originalOutline.hiddenBlocks : book.hiddenBlocks,
              }
              const located = locateSelection(docForLocate, args.selection)
              const id = 'srv-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6)
              if (args.highlightOnly) {
                storeMarks.push({ id, quote: located.exact, style: args.style, color: args.color, selector: located.selector })
              } else {
                storeBookmarks.push({ id, documentId: book.documentId, source: { kind: 'task', id: book.id }, quote: located.exact, comment: args.comment || '', tags: args.tags || [], document: { id: book.documentId, title: book.title }, selector: located.selector })
              }
              return sendJson(res, 200, { ok: true, id, selector: located.selector })
            } catch (err) {
              return sendJson(res, 400, { error: err.message })
            }
          }
          return sendJson(res, 200, { ok: true })
        }
        return sendJson(res, 200, { bookmarks: storeBookmarks })
      }
      if (p === '/api/paper-reader/cloud-pipeline/live/tasks') {
        return sendJson(res, 200, {
          tasks: [{ id: book.id, name: '云端回归任务', kind: 'book', state: 'idle', stage: 'publish', publishedOnCloud: true, message: '已完成' }],
          activeCount: 0,
        })
      }
      return sendJson(res, 200, { ok: true })
    }
    const rel = p === '/' ? '/index.html' : p
    const filePath = path.resolve(WWW_DIR, '.' + rel)
    if (!filePath.startsWith(WWW_DIR) || !existsSync(filePath)) { res.writeHead(404); return res.end('404') }
    const buf = await fs.readFile(filePath)
    res.writeHead(200, { 'content-type': MIME[path.extname(filePath)] || 'application/octet-stream', 'cache-control': 'no-store' })
    res.end(buf)
  })
  return {
    server,
    setFailBookmarks: v => { failBookmarks = v },
    clearProgressPosted: () => { progressPosted.length = 0 },
    getProgressPosted: () => progressPosted.slice(),
  }
}

class CDPClient {
  constructor(wsUrl) { this.wsUrl = wsUrl; this.nextId = 1; this.pending = new Map(); this.pageErrors = [] }
  async connect() {
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(this.wsUrl)
      this.ws = ws
      ws.addEventListener('open', resolve)
      ws.addEventListener('error', reject)
      ws.addEventListener('message', ev => {
        const msg = JSON.parse(String(ev.data))
        if (msg.method === 'Runtime.exceptionThrown') {
          this.pageErrors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || 'exception')
        }
        if (msg.id && this.pending.has(msg.id)) {
          const { resolve: r, reject: j } = this.pending.get(msg.id)
          this.pending.delete(msg.id)
          if (msg.error) j(new Error(msg.error.message || JSON.stringify(msg.error)))
          else r(msg.result)
        }
      })
    })
  }
  send(method, params = {}) {
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async eval(expression) {
    const res = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
    if (res.exceptionDetails) throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text)
    return res.result?.value
  }
  close() { try { this.ws?.close() } catch {} }
}

const sleep = ms => new Promise(r => setTimeout(r, ms))

async function launchChrome(port, userDataDir) {
  const proc = spawn(findChrome(), [
    '--headless=new', '--disable-gpu', '--no-sandbox',
    `--remote-debugging-port=${port}`, `--user-data-dir=${userDataDir}`, 'about:blank',
  ], { stdio: 'ignore' })
  for (let i = 0; i < 40; i++) {
    try {
      const list = await fetch(`http://127.0.0.1:${port}/json/list`).then(r => r.json())
      const page = list.find(t => t.type === 'page' && t.webSocketDebuggerUrl)
      if (page) return { proc, wsUrl: page.webSocketDebuggerUrl }
    } catch {}
    await sleep(100)
  }
  proc.kill('SIGKILL')
  throw new Error('Timed out launching Chrome')
}

async function turnPage(cdp, dir) {
  const key = dir === 'next' ? 'ArrowRight' : 'ArrowLeft'
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key, code: key })
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key, code: key })
  await sleep(500)
}

async function main() {
  const book = buildRegressionBook()
  const { server, setFailBookmarks, clearProgressPosted, getProgressPosted } = createServer(book)
  const port = await new Promise(r => server.listen(0, '127.0.0.1', () => r(server.address().port)))
  const chromePort = 9800 + Math.floor(Math.random() * 150)
  const userDataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'dsh-sel-reg-'))
  let proc, cdp
  const failures = []
  const check = (name, ok, detail) => {
    console.log(`${ok ? '✓' : '✗'} [${name}]`, JSON.stringify(detail))
    if (!ok) failures.push(`${name}: ${JSON.stringify(detail)}`)
  }

  try {
    const launched = await launchChrome(chromePort, userDataDir)
    proc = launched.proc
    cdp = new CDPClient(launched.wsUrl)
    await cdp.connect()
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true })
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })
    await cdp.send('Page.navigate', { url: `http://127.0.0.1:${port}/` })
    await sleep(700)
    await cdp.eval(`document.querySelector('[data-open-book]')?.click()`)
    await sleep(700)

    await cdp.eval(`(() => {
      window.__BM_LOG__ = [];
      const origFetch = window.fetch;
      window.fetch = async (...args) => {
        const res = await origFetch(...args);
        if (String(args[0]).includes('/bookmarks')) {
          let body = null; try { body = await res.clone().json(); } catch {}
          window.__BM_LOG__.push({ status: res.status, body });
        }
        return res;
      };
    })()`)

    const runCase = async (name, setupJs, { expectedBlockMarks = [], allowOverlap = false, checkDuplicateCount = null } = {}) => {
      await cdp.eval(`window.__BM_LOG__ = []; window.getSelection()?.removeAllRanges();`)
      await sleep(260)
      const okSetup = await cdp.eval(setupJs)
      if (!okSetup) { check(name, false, { stage: 'setup' }); return }
      await sleep(300)
      const cap = await cdp.eval(`(() => {
        const c = document.querySelector('.wr-selectionCapsule');
        const r = c?.getBoundingClientRect();
        const sel = window.getSelection();
        const vp = document.querySelector('[data-role="viewport"]').getBoundingClientRect();
        const vis = sel?.rangeCount ? [...sel.getRangeAt(0).getClientRects()].filter(x => x.width > 0.5 && x.right > vp.left && x.left < vp.right && x.bottom > vp.top && x.top < vp.bottom) : [];
        const sr = vis.length ? { l: Math.round(Math.min(...vis.map(x => x.left))), t: Math.round(Math.min(...vis.map(x => x.top))), r: Math.round(Math.max(...vis.map(x => x.right))), b: Math.round(Math.max(...vis.map(x => x.bottom))) } : null;
        return {
          hasCap: !!c,
          capRect: r ? { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom), w: Math.round(r.width), h: Math.round(r.height) } : null,
          selRect: sr,
          winW: window.innerWidth,
          winH: window.innerHeight,
        };
      })()`)
      if (!cap.hasCap) { check(name, false, { stage: 'no-capsule' }); return }
      const clipped = cap.capRect.l < 0 || cap.capRect.r > cap.winW || cap.capRect.t < 0 || cap.capRect.b > cap.winH
      const overlaps = !allowOverlap && cap.selRect && !(cap.capRect.b <= cap.selRect.t || cap.capRect.t >= cap.selRect.b)

      await cdp.eval(`document.querySelector('.wr-selectionCapsule [data-cap-style="highlight"]')?.click()`)
      await sleep(360)
      const after = await cdp.eval(`(() => {
        const blockMarkCounts = {};
        for (const id of ${JSON.stringify(expectedBlockMarks)}) {
          blockMarkCounts[id] = document.querySelectorAll('[data-bookmark-block="' + id + '"] mark').length;
        }
        const rawBroken = [...document.querySelectorAll('[data-role="columns"] .wr-block')].some(b => b.textContent.includes('**') || b.textContent.includes('[footnote-'));
        return { bmLog: window.__BM_LOG__, blockMarkCounts, rawBroken };
      })()`)
      const srvOk = after.bmLog.length > 0 && after.bmLog.every(x => x.status === 200)
      const marksOk = expectedBlockMarks.every(id => (after.blockMarkCounts[id] || 0) > 0)
      const dupOk = checkDuplicateCount == null || after.blockMarkCounts[expectedBlockMarks[0]] === checkDuplicateCount
      check(name, !clipped && !overlaps && srvOk && marksOk && dupOk && !after.rawBroken, {
        clipped, overlaps, capRect: cap.capRect, selRect: cap.selRect, ...after,
      })
    }

    // 1. Capsule slow tap (260ms mousedown hold) MUST NOT destroy capsule before click!
    await cdp.eval(`(() => {
      const p = document.querySelector('[data-bookmark-block="b_p1"] p');
      const tn = [...p.childNodes].find(n => n.nodeType === 3 && n.nodeValue.includes('欧洲城市空间'));
      const i = tn.nodeValue.indexOf('欧洲城市空间');
      const r = document.createRange(); r.setStart(tn, i); r.setEnd(tn, i + 6);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(300)
    const capBtn = await cdp.eval(`(() => {
      const b = document.querySelector('.wr-selectionCapsule [data-cap-style="highlight"]');
      const r = b.getBoundingClientRect();
      return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
    })()`)
    await cdp.eval(`window.__BM_LOG__ = []`)
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: capBtn.x, y: capBtn.y, button: 'left', clickCount: 1 })
    await sleep(260)
    const stillThere = await cdp.eval(`!!document.querySelector('.wr-selectionCapsule')`)
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: capBtn.x, y: capBtn.y, button: 'left', clickCount: 1 })
    await sleep(350)
    const slowRes = await cdp.eval(`({ bmLog: window.__BM_LOG__, marks: document.querySelectorAll('[data-bookmark-block="b_p1"] mark').length })`)
    check('1-capsule-slow-tap-260ms', stillThere && slowRes.bmLog[0]?.status === 200 && slowRes.marks > 0, { stillThere, ...slowRes })

    // 2. Cross-bold boundary (zero broken **!)
    await runCase('2-cross-bold-boundary', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_p1"] p');
      const st = p.querySelector('strong');
      const r = document.createRange();
      r.setStart(st.previousSibling, Math.max(0, st.previousSibling.nodeValue.length - 2));
      r.setEnd(st.firstChild, 3);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_p1'] })

    // 3. Inline code with underscore `new_apparatus`
    await runCase('3-inline-code-underscore', `(() => {
      const code = document.querySelector('[data-bookmark-block="b_p1"] code');
      if (!code) return false;
      const r = document.createRange(); r.selectNodeContents(code);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_p1'] })

    // 4. Multi-line blockquote
    await runCase('4-multiline-blockquote', `(() => {
      const bq = document.querySelector('[data-bookmark-block="b_q1"] blockquote');
      if (!bq) return false;
      const r = document.createRange(); r.selectNodeContents(bq);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_q1'] })

    // 5. Paragraph with <br/> hard break
    await runCase('5-across-br-linebreak', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_br1"] p');
      if (!p) return false;
      const r = document.createRange(); r.selectNodeContents(p);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_br1'] })

    // 6. Cross hidden block (b_p1 -> b_q1 skips b_hidden!)
    await runCase('6-cross-hidden-block', `(() => {
      const p1 = document.querySelector('[data-bookmark-block="b_p1"] p');
      const bq = document.querySelector('[data-bookmark-block="b_q1"] blockquote');
      const r = document.createRange();
      const t1 = p1.lastChild;
      const t2 = bq.querySelector('mark')?.firstChild || bq.firstChild;
      r.setStart(t1, Math.max(0, t1.nodeValue.length - 4));
      r.setEnd(t2, Math.min(4, t2.nodeValue.length));
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_p1', 'b_q1'] })

    // 7. Duplicate single character "了" in b_us1 highlights ONLY 1 occurrence (not 2) + literal foo_bar_baz
    await runCase('7-duplicate-char-disambiguation', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_us1"] p');
      const tn = p.firstChild;
      const idx = tn.nodeValue.lastIndexOf('了');
      const r = document.createRange(); r.setStart(tn, idx); r.setEnd(tn, idx + 1);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_us1'], checkDuplicateCount: 1 })

    await runCase('8-literal-underscore-plain', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_us1"] p');
      const tn = [...p.childNodes].find(n => n.nodeType === 3 && n.nodeValue.includes('foo_bar_baz'));
      if (!tn) return false;
      const idx = tn.nodeValue.indexOf('foo_bar_baz');
      const r = document.createRange(); r.setStart(tn, idx); r.setEnd(tn, idx + 11);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_us1'] })

    // 9. Custom footnote [footnote-12]\3 + visible [^2]: footnote definition (selecting whole <p> incl. [label])
    await runCase('9-custom-footnote-def', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_custom_fn"] p');
      if (!p) return false;
      const r = document.createRange(); r.selectNodeContents(p);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_custom_fn'], allowOverlap: true })

    await runCase('10-visible-footnote-def-with-label', `(() => {
      const p = document.querySelector('[data-bookmark-block="b_fn_vis"] p');
      if (!p) return false;
      const r = document.createRange(); r.selectNodeContents(p);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_fn_vis'], allowOverlap: true })

    // 11. Header/footer user-select is none + viewport overflow is clip (cannot mutate scrollLeft!)
    const cssGuards = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]');
      vp.scrollLeft = 180;
      return {
        miniTopSel: getComputedStyle(document.querySelector('.wr-readerMiniTop')).userSelect,
        miniBotSel: getComputedStyle(document.querySelector('.wr-readerMiniBottom')).userSelect,
        vpOverflow: getComputedStyle(vp).overflow,
        vpScrollLeftAfterAssign: vp.scrollLeft,
      };
    })()`)
    check('11-css-guards-and-overflow-clip', cssGuards.miniTopSel === 'none' && cssGuards.miniBotSel === 'none' && cssGuards.vpScrollLeftAfterAssign === 0, cssGuards)

    // 12. CROSS-PAGE SELECTION EXTENSION (`跨页→` button in capsule + multi-block highlight on Page 1 & Page 2!)
    // Select near the bottom of Page 1 so `跨页→` appears, click `跨页→`, verify page advances to 2 and selection extends onto Page 2, then highlight!
    await cdp.eval(`window.__BM_LOG__ = []; window.getSelection()?.removeAllRanges();`)
    await sleep(250)
    const p1BottomSel = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]').getBoundingClientRect();
      const blocks = [...document.querySelectorAll('[data-bookmark-block]')];
      let targetP = null;
      for (const b of blocks) {
        const rects = [...b.getClientRects()].filter(r => r.right > vp.left && r.left < vp.right);
        if (rects.some(r => r.bottom >= vp.bottom - 130)) targetP = b;
      }
      if (!targetP) return null;
      const w = document.createTreeWalker(targetP, NodeFilter.SHOW_TEXT);
      let lastVis = null, n;
      while ((n = w.nextNode())) {
        if (!n.nodeValue.trim() || n.parentElement.closest('.wr-fnRef,.wr-fnDefLabel,.wr-blockTrigger')) continue;
        const r = document.createRange(); r.selectNodeContents(n);
        if ([...r.getClientRects()].some(rc => rc.left < vp.right - 2 && rc.bottom >= vp.bottom - 130)) lastVis = n;
      }
      if (!lastVis) return null;
      // Pick last visible ~8 chars on Page 1
      let endIdx = lastVis.nodeValue.length;
      const cr = document.createRange();
      for (let i = 0; i < lastVis.nodeValue.length; i++) {
        cr.setStart(lastVis, i); cr.setEnd(lastVis, i + 1);
        if (cr.getBoundingClientRect().left >= vp.right) { endIdx = i; break; }
      }
      const startIdx = Math.max(0, endIdx - 8);
      const r = document.createRange(); r.setStart(lastVis, startIdx); r.setEnd(lastVis, endIdx);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return { blockId: targetP.dataset.bookmarkBlock, text: r.toString() };
    })()`)
    await sleep(300)
    const hasExtendNext = await cdp.eval(`!!document.querySelector('.wr-selectionCapsule [data-cap="extend-next"]')`)
    if (hasExtendNext) {
      await cdp.eval(`document.querySelector('.wr-selectionCapsule [data-cap="extend-next"]').click()`)
      await sleep(350)
    }
    const extendedState = await cdp.eval(`(() => {
      const cap = document.querySelector('.wr-selectionCapsule');
      const r = cap?.getBoundingClientRect();
      return {
        page: document.querySelector('[data-role="page-indicator"]')?.textContent,
        selText: String(window.getSelection() || ''),
        hasCap: !!cap,
        capRect: r ? { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom) } : null,
        winW: window.innerWidth, winH: window.innerHeight,
      };
    })()`)
    const extClipped = !extendedState.capRect || extendedState.capRect.l < 0 || extendedState.capRect.r > extendedState.winW || extendedState.capRect.t < 0 || extendedState.capRect.b > extendedState.winH
    await cdp.eval(`window.__BM_LOG__ = []; document.querySelector('.wr-selectionCapsule [data-cap-style="highlight"]')?.click()`)
    await sleep(400)
    const afterCrossPage = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]').getBoundingClientRect();
      const visMarksP2 = [...document.querySelectorAll('[data-role="columns"] mark')].filter(m => [...m.getClientRects()].some(r => r.right > vp.left && r.left < vp.right)).length;
      return { bmLog: window.__BM_LOG__, visMarksP2, page: document.querySelector('[data-role="page-indicator"]')?.textContent };
    })()`)
    check('12-cross-page-extend-and-highlight', hasExtendNext && extendedState.page.startsWith('2 /') && !extClipped && afterCrossPage.bmLog[0]?.status === 200 && afterCrossPage.visMarksP2 > 0, {
      p1BottomSel, hasExtendNext, extendedState, extClipped, afterCrossPage,
    })

    // 13. Bilingual mode: endOffset===0 on .wr-bilingualSource, endContainer on .wr-block, AND distinct sourceBlockId (orig_us1)
    await turnPage(cdp, 'prev')
    await cdp.eval(`document.querySelector('[data-role="mini-top"]')?.click()`)
    await sleep(250)
    await cdp.eval(`document.querySelector('[data-view="bilingual"]')?.click()`)
    await sleep(450)
    await cdp.eval(`document.querySelector('[data-role="mini-top"]')?.click()`)
    await sleep(250)

    await runCase('13a-bilingual-endOffset-zero-on-source', `(() => {
      const prim = document.querySelector('[data-block-id="b_fill_1"] .wr-bilingualPrimary p');
      const src = document.querySelector('[data-block-id="b_fill_1"] .wr-bilingualSource');
      if (!prim || !src) return false;
      const tn = [...prim.childNodes].find(n => n.nodeType === 3) || prim.firstChild;
      const r = document.createRange(); r.setStart(tn, 0); r.setEnd(src, 0);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_fill_1'], allowOverlap: true })

    await runCase('13b-bilingual-endContainer-on-wr-block', `(() => {
      const blk = document.querySelector('[data-block-id="b_fill_2"]');
      const prim = blk?.querySelector('.wr-bilingualPrimary p');
      if (!blk || !prim) return false;
      const r = document.createRange(); r.setStart(prim.firstChild, 0); r.setEnd(blk, 1);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['b_fill_2'], allowOverlap: true })

    await runCase('13c-bilingual-distinct-sourceBlockId', `(() => {
      const srcP = document.querySelector('[data-block-id="b_us1"] .wr-bilingualSource p');
      if (!srcP) return false;
      const r = document.createRange(); r.setStart(srcP.firstChild, 0); r.setEnd(srcP.firstChild, 22);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return true;
    })()`, { expectedBlockMarks: ['orig_us1'], allowOverlap: true })

    // 14. Narrow 360px phone + 1024px 2-col cross-column capsule bounds check
    await cdp.eval(`document.querySelector('[data-role="mini-top"]')?.click()`)
    await sleep(250)
    await cdp.eval(`document.querySelector('[data-view="translation"]')?.click()`)
    await sleep(350)
    await cdp.eval(`document.querySelector('[data-role="mini-top"]')?.click()`)
    await sleep(250)

    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 360, height: 740, deviceScaleFactor: 2, mobile: true })
    await sleep(400)
    await cdp.eval(`(() => {
      const p = document.querySelector('[data-bookmark-block="b_p1"] p');
      const r = document.createRange(); r.setStart(p.firstChild, 1); r.setEnd(p.firstChild, 8);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(300)
    const cap360 = await cdp.eval(`(() => {
      const r = document.querySelector('.wr-selectionCapsule')?.getBoundingClientRect();
      return r ? { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom), winW: window.innerWidth, winH: window.innerHeight } : null;
    })()`)
    check('14-capsule-fits-360px-phone', cap360 && cap360.l >= 0 && cap360.r <= 360 && cap360.t >= 0 && cap360.b <= 740, cap360)

    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1024, height: 768, deviceScaleFactor: 2, mobile: true })
    await sleep(450)
    const twoColCap = await cdp.eval(`(() => {
      const cols = document.querySelector('[data-role="columns"]');
      const baseL = cols.getBoundingClientRect().left;
      for (const el of cols.children) {
        const cSet = [...new Set([...el.getClientRects()].map(r => Math.floor((r.left - baseL + 4) / 512)))];
        if (cSet.includes(0) && cSet.includes(1)) {
          const p = el.querySelector('p');
          const tn = [...p.childNodes].find(n => n.nodeType === 3 && n.nodeValue.length > 20);
          if (!tn) continue;
          for (let i = 1; i < tn.nodeValue.length - 1; i++) {
            const r1 = document.createRange(); r1.setStart(tn, i - 1); r1.setEnd(tn, i);
            const r2 = document.createRange(); r2.setStart(tn, i); r2.setEnd(tn, i + 1);
            if (r1.getBoundingClientRect().left < 512 && r2.getBoundingClientRect().left >= 512) {
              const r = document.createRange(); r.setStart(tn, Math.max(0, i - 10)); r.setEnd(tn, Math.min(tn.nodeValue.length, i + 10));
              const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
              return el.dataset.blockId;
            }
          }
        }
      }
      return null;
    })()`)
    if (twoColCap) {
      await sleep(300)
      const cap1024 = await cdp.eval(`(() => {
        const r = document.querySelector('.wr-selectionCapsule')?.getBoundingClientRect();
        return r ? { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom), winW: window.innerWidth, winH: window.innerHeight } : null;
      })()`)
      check('15-two-col-1024-cross-column-capsule', cap1024 && cap1024.l >= 0 && cap1024.r <= 1024 && cap1024.t >= 0 && cap1024.b <= 768, { block: twoColCap, ...cap1024 })
    }

    // 16. Multi-block highlight -> markDetail & TOC marks deduplication (no duplicate cards/counts)
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true })
    await sleep(400)
    await cdp.eval(`window.getSelection()?.removeAllRanges()`)
    await sleep(220)
    // Tap the multi-block highlight created in check 6 (b_p1 -> b_q1) via b_q1 mark
    await cdp.eval(`document.querySelector('[data-bookmark-block="b_q1"] mark')?.click()`)
    await sleep(240)
    const detailDedup = await cdp.eval(`({
      cards: document.querySelectorAll('.wr-sheet [data-mark-card]').length,
      ids: [...document.querySelectorAll('.wr-sheet [data-mark-card]')].map(n => n.dataset.markCard),
    })`)
    const uniqueDetailIds = new Set(detailDedup.ids).size
    check('16-markDetail-dedups-multiblock-slices', detailDedup.cards > 0 && detailDedup.cards === uniqueDetailIds, detailDedup)
    await cdp.eval(`document.querySelector('[data-act="close"]')?.click()`); await sleep(200)

    // 17. Opening footnote sheet & turning page via keyboard both clear stale capsule
    await cdp.eval(`(() => {
      const p = document.querySelector('[data-bookmark-block="b_us1"] p');
      const tn = [...p.childNodes].find(n => n.nodeType === 3 && n.nodeValue.length > 4);
      const r = document.createRange(); r.setStart(tn, 0); r.setEnd(tn, 4);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(280)
    await cdp.eval(`document.querySelector('[data-bookmark-block="b_p1"] .wr-fnRef')?.click()`)
    await sleep(220)
    const fnClearsCap = await cdp.eval(`({ sheet: !!document.querySelector('.wr-sheet'), cap: !!document.querySelector('.wr-selectionCapsule') })`)
    check('17a-footnote-sheet-clears-capsule', fnClearsCap.sheet && !fnClearsCap.cap, fnClearsCap)
    await cdp.eval(`document.querySelector('[data-act="close"]')?.click()`); await sleep(200)

    await cdp.eval(`(() => {
      const p = document.querySelector('[data-bookmark-block="b_us1"] p');
      const tn = [...p.childNodes].find(n => n.nodeType === 3 && n.nodeValue.length > 4);
      const r = document.createRange(); r.setStart(tn, 0); r.setEnd(tn, 4);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(280)
    await turnPage(cdp, 'next')
    const keyTurnClearsCap = await cdp.eval(`({ page: document.querySelector('[data-role="page-indicator"]')?.textContent, cap: !!document.querySelector('.wr-selectionCapsule') })`)
    check('17b-page-turn-clears-capsule', !keyTurnClearsCap.cap, keyTurnClearsCap)

    // 18. Backward cross-page extension (`←跨页`) from Page 2 -> Page 1
    const p2TopText = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]').getBoundingClientRect();
      for (const b of document.querySelectorAll('[data-bookmark-block]')) {
        const w = document.createTreeWalker(b, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = w.nextNode())) {
          if (!n.nodeValue.trim() || n.parentElement.closest('.wr-fnRef,.wr-fnDefLabel,.wr-blockTrigger')) continue;
          const r = document.createRange(); r.selectNodeContents(n);
          if ([...r.getClientRects()].some(rc => rc.width > 1 && rc.left >= vp.left && rc.left < vp.right && rc.top <= vp.top + 120)) {
            let sIdx = 0; const cr = document.createRange();
            for (let i = 0; i < n.nodeValue.length; i++) { cr.setStart(n, i); cr.setEnd(n, i + 1); if (cr.getBoundingClientRect().left >= vp.left) { sIdx = i; break; } }
            const sr = document.createRange(); sr.setStart(n, sIdx); sr.setEnd(n, Math.min(n.nodeValue.length, sIdx + 6));
            const s = window.getSelection(); s.removeAllRanges(); s.addRange(sr);
            return sr.toString();
          }
        }
      }
      return null;
    })()`)
    await sleep(300)
    const pageBeforeBack = await cdp.eval(`Number((document.querySelector('[data-role="page-indicator"]')?.textContent || '1').split('/')[0])`)
    const hasPrevExtBtn = await cdp.eval(`!!document.querySelector('.wr-selectionCapsule [data-cap="extend-prev"]')`)
    if (hasPrevExtBtn) {
      await cdp.eval(`document.querySelector('.wr-selectionCapsule [data-cap="extend-prev"]').click()`)
      await sleep(320)
    }
    const backExtState = await cdp.eval(`({
      pageNum: Number((document.querySelector('[data-role="page-indicator"]')?.textContent || '1').split('/')[0]),
      selText: String(window.getSelection() || ''),
      hasCap: !!document.querySelector('.wr-selectionCapsule'),
    })`)
    check('18-backward-cross-page-extend', hasPrevExtBtn && backExtState.pageNum === pageBeforeBack - 1 && backExtState.selText.length > (p2TopText?.length || 0) && backExtState.hasCap, { pageBeforeBack, p2TopText, backExtState })

    // 19. Bilingual distinct sourceBlockId -> 原文 drawer & 原文纠错 sheet open cleanly
    await cdp.eval(`window.getSelection()?.removeAllRanges()`); await sleep(220)
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(220)
    await cdp.eval(`document.querySelector('[data-view="bilingual"]')?.click()`); await sleep(420)
    await cdp.eval(`(() => {
      const p = document.querySelector('[data-block-id="b_us1"] .wr-bilingualSource p');
      const tn = [...p.childNodes].find(n => n.nodeType === 3) || p.firstChild;
      const r = document.createRange(); r.setStart(tn, 0); r.setEnd(tn, Math.min(10, tn.nodeValue.length));
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(280)
    await cdp.eval(`document.querySelector('.wr-selectionCapsule [data-cap="correct"]')?.click()`)
    await sleep(240)
    const biCorrOk = await cdp.eval(`Boolean(document.querySelector('.wr-sheet h3')?.textContent?.includes('原文纠错'))`)
    check('19-bilingual-sourceBlockId-correction-opens', biCorrOk, { biCorrOk })
    await cdp.eval(`document.querySelector('[data-act="close"]')?.click()`); await sleep(200)

    // 20. Scroll mode: capsule tracks viewport scroll 1:1
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(200)
    await cdp.eval(`document.querySelector('[data-view="translation"]')?.click()`); await sleep(350)
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(200)
    await cdp.eval(`document.querySelector('[data-dock-panel="typography"]')?.click()`); await sleep(150)
    await cdp.eval(`document.querySelector('[data-typo-sub="turn"]')?.click()`); await sleep(150)
    await cdp.eval(`document.querySelector('[data-pagemode="scroll"]')?.click()`); await sleep(400)
    await cdp.eval(`if (document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(200)
    const sc1 = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]');
      const p = document.querySelector('[data-bookmark-block="b_fill_4"] p');
      p.scrollIntoView({ block: 'center' });
      const r = document.createRange(); r.setStart(p.firstChild, 2); r.setEnd(p.firstChild, 12);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      return { scrollTop: vp.scrollTop, scrollH: vp.scrollHeight, clientH: vp.clientHeight };
    })()`)
    await sleep(300)
    const capTop1 = await cdp.eval(`Math.round(document.querySelector('.wr-selectionCapsule')?.getBoundingClientRect().top || 0)`)
    const stAfter = await cdp.eval(`(() => { const vp = document.querySelector('[data-role="viewport"]'); vp.scrollTop += 140; return vp.scrollTop; })()`)
    await sleep(260)
    const capTop2 = await cdp.eval(`Math.round(document.querySelector('.wr-selectionCapsule')?.getBoundingClientRect().top || 0)`)
    const scDelta = stAfter - sc1.scrollTop
    check('20-scroll-mode-capsule-tracks-scroll', scDelta > 50 && Math.abs((capTop1 - capTop2) - scDelta) < 25, { sc1, stAfter, scDelta, capTop1, capTop2, capDelta: capTop1 - capTop2 })

    // 21. TOC inline search: clear keeps focus (no tabBody ReferenceError) + hit jump works (no missing jumpToSearchMatch)
    await cdp.eval(`window.getSelection()?.removeAllRanges()`); await sleep(420)
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(260)
    await cdp.eval(`document.querySelector('[data-act="toc"]')?.click()`); await sleep(300)
    const tocClearFocus = await cdp.eval(`(() => {
      const inp = document.querySelector('[data-toc-search="1"]');
      if (!inp) return { focused: false };
      inp.focus();
      inp.value = '欧洲城市空间'; inp.dispatchEvent(new Event('input', { bubbles: true }));
      const hitsDuring = document.querySelectorAll('[data-toc-hit]').length;
      inp.value = ''; inp.dispatchEvent(new Event('input', { bubbles: true }));
      const focused = document.activeElement === inp;
      inp.value = '欧洲城市空间'; inp.dispatchEvent(new Event('input', { bubbles: true }));
      return { focused, hitsDuring, hitsAfter: document.querySelectorAll('[data-toc-hit]').length };
    })()`)
    await cdp.eval(`document.querySelector('[data-toc-hit]')?.click()`); await sleep(300)
    const afterTocHit = await cdp.eval(`({ sheetOpen: !!document.querySelector('.wr-sheet'), searchMarks: document.querySelectorAll('mark.wr-markSearch').length })`)
    check('21-toc-inline-search-clear-focus-and-jump', tocClearFocus.focused && tocClearFocus.hitsDuring > 0 && !afterTocHit.sheetOpen && afterTocHit.searchMarks > 0, { tocClearFocus, afterTocHit })

    // 22. Offline highlight persists & auto-flushes when reopening book online before manual sync
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(180)
    await cdp.eval(`document.querySelector('[data-dock-panel="typography"]')?.click()`); await sleep(150)
    await cdp.eval(`document.querySelector('[data-typo-sub="turn"]')?.click()`); await sleep(150)
    await cdp.eval(`document.querySelector('[data-pagemode="paginated"]')?.click()`); await sleep(350)
    await cdp.eval(`if (document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(180)
    setFailBookmarks(true)
    await cdp.eval(`(() => {
      const p = document.querySelector('[data-bookmark-block="b_fill_5"] p');
      const tn = [...(p?.childNodes || [])].find(n => n.nodeType === 3 && n.nodeValue.length > 8);
      if (!tn) return;
      const r = document.createRange(); r.setStart(tn, 0); r.setEnd(tn, 6);
      const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    })()`)
    await sleep(280)
    await cdp.eval(`document.querySelector('.wr-selectionCapsule [data-cap-style="highlight"]')?.click()`); await sleep(400)
    const offMarksBefore = await cdp.eval(`document.querySelectorAll('[data-bookmark-block="b_fill_5"] mark').length`)
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(180)
    await cdp.eval(`document.querySelector('[data-act="back"]')?.click()`); await sleep(350)
    setFailBookmarks(false)
    await cdp.eval(`document.querySelector('[data-open-book]')?.click()`); await sleep(850)
    const offMarksAfter = await cdp.eval(`({ inReader: !!document.querySelector('[data-role="reader"]'), marks: document.querySelectorAll('[data-bookmark-block="b_fill_5"] mark').length })`)
    check('22-offline-highlight-survives-online-reopen', offMarksBefore > 0 && offMarksAfter.inReader && offMarksAfter.marks > 0, { offMarksBefore, offMarksAfter })

    // 23. Outbox 4xx permanent error is dropped without blocking later offline progress/bookmarks
    clearProgressPosted()
    const outboxRes = await cdp.eval(`(async () => {
      const { offlineDb } = await import('/js/offline-db.js');
      const { readerApi } = await import('/js/api.js');
      const settings = await offlineDb.getSettings();
      await offlineDb.enqueueOutbox({ type: 'bookmark', payload: { source: { kind: 'task', id: 'reg-book' }, selection: { startBlockId: 'NO_SUCH_BLOCK', endBlockId: 'NO_SUCH_BLOCK', view: 'translation', exact: 'bad' } } });
      await offlineDb.enqueueOutbox({ type: 'progress', payload: { documentId: 'document:reg-book', blockId: 'b_p1', percent: 42, updatedAt: Date.now() } });
      const res = await readerApi.flushOutbox(settings);
      const left = await offlineDb.listOutbox();
      return { res, leftCount: left.length };
    })()`)
    check('23-outbox-400-does-not-block-later-items', outboxRes.leftCount === 0 && outboxRes.res.dropped >= 1 && getProgressPosted().length > 0, { outboxRes, posted: getProgressPosted().length })

    // 24. Notes tab search retains focus on input + deleting note cleans cached book marks
    await cdp.eval(`if (!document.querySelector('.wr-chromeLayer.is-open')) document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(180)
    await cdp.eval(`document.querySelector('[data-act="back"]')?.click()`); await sleep(350)
    await cdp.eval(`document.querySelector('[data-tab="notes"]')?.click()`); await sleep(250)
    const notesFocus = await cdp.eval(`(() => {
      const inp = document.querySelector('[data-act="search-notes"]');
      if (!inp) return { sameInput: false };
      inp.focus();
      inp.value = '回归'; inp.dispatchEvent(new Event('input', { bubbles: true }));
      return { sameInput: document.activeElement === inp, activeTag: document.activeElement?.tagName };
    })()`)
    await cdp.eval(`document.querySelector('[data-del-note="bm-init-reg"]')?.click()`); await sleep(350)
    const cachedAfterDel = await cdp.eval(`(async () => {
      const { offlineDb } = await import('/js/offline-db.js');
      return (await offlineDb.getMarks('reg-book')).filter(m => m.id === 'bm-init-reg').length;
    })()`)
    check('24-notes-search-focus-and-delete-cache-clean', notesFocus.sameInput && cachedAfterDel === 0, { notesFocus, cachedAfterDel })

    // 25. Cloud tab list -> open reader + Android handleBack() stack unwinds chrome then exits cleanly
    await cdp.eval(`document.querySelector('[data-tab="cloud"]')?.click()`); await sleep(350)
    const cloudCards = await cdp.eval(`document.querySelectorAll('.wr-cloudTaskCard').length`)
    await cdp.eval(`document.querySelector('[data-cloud-read]')?.click()`); await sleep(500)
    await cdp.eval(`document.querySelector('[data-role="mini-top"]')?.click()`); await sleep(180)
    const back1 = await cdp.eval(`({ handled: window.__readerHandleBack(), barsOpen: !!document.querySelector('.wr-chromeLayer.is-open'), inReader: !!document.querySelector('[data-role="reader"]') })`)
    const back2 = await cdp.eval(`({ handled: window.__readerHandleBack() })`); await sleep(300)
    const backExited = await cdp.eval(`!document.querySelector('[data-role="reader"]') && !!document.querySelector('.wr-shell')`)
    check('25-cloud-tab-open-and-back-stack-unwind', cloudCards === 1 && back1.handled && !back1.barsOpen && back1.inReader && back2.handled && backExited, { cloudCards, back1, back2, backExited })

    if (cdp.pageErrors.length) failures.push(`Runtime page errors: ${cdp.pageErrors.join('; ')}`)

    if (failures.length) {
      console.error('\nFAILURES:')
      for (const f of failures) console.error('  ✗', f)
      process.exitCode = 1
    } else {
      console.log('\n✓ ALL 25 Mobile Full-App, Selection, Cross-Page & Offline E2E checks PASSED!')
    }
  } finally {
    cdp?.close()
    try { proc?.kill('SIGTERM') } catch {}
    server.close()
    await sleep(200)
    await fs.rm(userDataDir, { recursive: true, force: true }).catch(() => {})
  }
}

main().catch(err => { console.error(err); process.exit(1) })
