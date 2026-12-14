#!/usr/bin/env node
// Local real-device & browser test lab for mobile-app/www.
// Usage:
//   npm run mobile:lab
//   PORT=4175 node scripts/mobile-dev-lab.mjs
// Open on Mac:    http://127.0.0.1:4175/lab   (desktop phone/e-ink frame + telemetry)
// Open on Phone:  http://<LAN_IP>:4175/?debug=1  (real touch testing over Wi-Fi, no APK build needed)

import http from 'node:http'
import fs from 'node:fs/promises'
import { existsSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT_DIR = path.resolve(__dirname, '..')
const WWW_DIR = path.join(ROOT_DIR, 'mobile-app', 'www')

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
}

function getLanIp() {
  const ifaces = os.networkInterfaces()
  for (const list of Object.values(ifaces)) {
    for (const info of list || []) {
      if (info.family === 'IPv4' && !info.internal) return info.address
    }
  }
  return '127.0.0.1'
}

export function buildSampleBook() {
  const blocks = []
  const outline = []
  const chapters = [
    { id: 'c1', title: '第一章 秩序、空间与理性边界', en: 'Chapter 1: Order, Space, and the Boundaries of Reason' },
    { id: 'c2', title: '第二章 制度、规训与近代市民社会', en: 'Chapter 2: Institutions, Discipline, and Bourgeois Society' },
    { id: 'c3', title: '第三章 临床目光与文本考据', en: 'Chapter 3: The Clinical Gaze and Textual Criticism' },
  ]
  const zhParas = [
    '在十七世纪末至十八世纪中叶的欧洲城市空间里，制度性收容所与公共救济网络共同塑造了一种新的社会感知机制。原本分散于行会、教区与家庭内部的照护义务，逐渐被收编进一套可度量、可归档的行政秩序之中。[^1]',
    '档案记录显示，这一转变并非单纯出于医疗技术的演进，而是与土地产权重组、流动人口治理以及市民阶层对公共体面的敏感度同步发生。每一次空间区隔都伴随着语言与分类体系的再造。',
    '当研究者回溯十八世纪的医疗手记与议会辩论时，会发现“秩序”一词既指涉街区的物理安宁，也指涉思想表达的可预期性。正是这种双重含义，使规范性话语具备了跨越阶层的穿透力。[^2]',
    '在双语精读的语境下，细察关键术语在源语与译语之间的张力尤为重要。注释与段落对照应当在不打断阅读心流的前提下，提供即时、准确且低干扰的学术核验通道。',
  ]
  const enParas = [
    'Across European urban spaces from the late seventeenth to the mid-eighteenth century, institutional confinement and municipal relief networks forged a new apparatus of social perception. Care obligations once dispersed among guilds, parishes, and households were absorbed into a measurable administrative order.[^1]',
    'Archival records indicate that this transformation did not stem solely from medical innovation; rather, it unfolded alongside agrarian restructuring, mobility policing, and bourgeois sensibilities regarding public decorum.',
    'Returning to eighteenth-century clinical notebooks and parliamentary debates reveals that "order" signified both physical calm in the streets and predictability in discourse—giving normative language its cross-class reach.[^2]',
    'In bilingual close reading, tracking conceptual tension between source and target terminology is essential. Footnotes and paragraph comparisons should remain immediate, accurate, and unobtrusive.',
  ]

  let idx = 0
  for (let c = 0; c < chapters.length; c++) {
    const ch = chapters[c]
    const hId = `b_${++idx}`
    outline.push({ id: hId, label: ch.title, level: 1 })
    blocks.push({
      id: hId,
      type: 'heading',
      level: 1,
      text: `# ${ch.en}`,
      sourceText: `# ${ch.en}`,
      translation: `# ${ch.title}`,
      pdfPage: c * 12 + 1,
    })
    for (let r = 0; r < 6; r++) {
      const pIdx = (c + r) % zhParas.length
      const bId = `b_${++idx}`
      blocks.push({
        id: bId,
        type: 'paragraph',
        text: enParas[pIdx],
        sourceText: enParas[pIdx],
        translation: `（第 ${c + 1}.${r + 1} 节）${zhParas[pIdx]}`,
        pdfPage: c * 12 + 2 + r,
      })
    }
  }
  blocks.push({
    id: `b_${++idx}`,
    type: 'paragraph',
    text: '[^1]: See archival municipal ordinances of 1698–1742, folio 14r.',
    sourceText: '[^1]: See archival municipal ordinances of 1698–1742, folio 14r.',
    translation: '[^1]: 参见 1698—1742 年市政档案法令汇编，第 14 页正面。',
    pdfPage: 41,
  })
  blocks.push({
    id: `b_${++idx}`,
    type: 'paragraph',
    text: '[^2]: Compare parliamentary committee minutes on poor-law reform, vol. III.',
    sourceText: '[^2]: Compare parliamentary committee minutes on poor-law reform, vol. III.',
    translation: '[^2]: 参照议会济贫法改革委员会会议录第三卷。',
    pdfPage: 42,
  })

  return {
    id: 'lab-demo-book',
    documentId: 'document:lab-demo-book',
    title: '疯人与资产阶级：近代空间秩序考（实机测试样本）',
    name: '疯人与资产阶级：近代空间秩序考',
    author: 'Klaus Doerner',
    titleSource: 'Madmen and the Bourgeoisie',
    kind: 'book',
    version: 'lab-v1',
    comparisonAvailable: true,
    pdfAvailable: false,
    pdfLocationAvailable: false,
    outline,
    originalOutline: { outline: outline.map((o, i) => ({ ...o, label: chapters[i].en })), hiddenBlocks: [] },
    hiddenBlocks: [],
    blocks,
    originalBlocks: blocks,
  }
}

const DEBUG_INJECT_SCRIPT = `
<script>
(function(){
  const params = new URLSearchParams(location.search);
  const slow = Number(params.get('slow') || 1);
  if (slow > 1) {
    const st = document.createElement('style');
    st.textContent = '* { animation-duration: ' + slow + 'x; }';
    document.head.appendChild(st);
  }
  window.__LAB_TELEMETRY__ = {
    events: [],
    anomalies: [],
    samples: [],
    recording: false,
    reset() { this.events = []; this.anomalies = []; this.samples = []; },
    recordFrameWindow(label, durationMs = 750) {
      const start = performance.now();
      const rec = { label, start, frames: [] };
      this.samples.push(rec);
      const step = () => {
        const now = performance.now() - start;
        const track = document.querySelector('[data-role="track"]');
        const coverLayer = document.querySelector('[data-role="cover-layer"]');
        const coverSheet = document.querySelector('[data-role="cover-sheet"]');
        const curlLayer = document.querySelector('[data-role="curl-layer"]');
        const curlFlap = document.querySelector('[data-role="curl-flap-mask"]');
        const trackX = track ? new DOMMatrixReadOnly(getComputedStyle(track).transform).m41 : null;
        const sheetX = coverSheet ? new DOMMatrixReadOnly(getComputedStyle(coverSheet).transform).m41 : null;
        const coverActive = Boolean((coverLayer && coverLayer.classList.contains('active')) || (curlLayer && curlLayer.classList.contains('active')));
        const curlFlapW = curlFlap ? Math.round(parseFloat(curlFlap.style.width || '0') * 10) / 10 : 0;
        const trackTrans = track ? getComputedStyle(track).transitionDuration : '';
        rec.frames.push({ t: Math.round(now), trackX: trackX == null ? null : Math.round(trackX * 10) / 10, sheetX: sheetX == null ? null : Math.round(sheetX * 10) / 10, coverActive, curlFlapW, trackTrans });
        if (now < durationMs) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
      return rec;
    }
  };

  if (params.get('debug') === '1') {
    window.addEventListener('DOMContentLoaded', () => {
      const hud = document.createElement('div');
      hud.id = 'wr-lab-hud';
      hud.style.cssText = 'position:fixed;top:4px;left:50%;transform:translateX(-50%);z-index:99999;background:rgba(15,23,42,.84);color:#f8fafc;font:11px/1.35 ui-monospace,monospace;padding:4px 8px;border-radius:999px;pointer-events:none;white-space:nowrap;';
      hud.textContent = 'LAB HUD';
      document.body.appendChild(hud);
      let lastTrackX = null, moveBurst = 0, lastMoveAt = 0;
      const tick = () => {
        const track = document.querySelector('[data-role="track"]');
        const cover = document.querySelector('[data-role="cover-layer"]');
        const sheet = document.querySelector('[data-role="cover-sheet"]');
        if (track) {
          const tx = Math.round(new DOMMatrixReadOnly(getComputedStyle(track).transform).m41);
          const sx = sheet ? Math.round(new DOMMatrixReadOnly(getComputedStyle(sheet).transform).m41) : 0;
          const act = cover?.classList.contains('active') ? 'COVER' : 'IDLE';
          if (lastTrackX !== null && Math.abs(tx - lastTrackX) > 2) {
            const now = performance.now();
            if (now - lastMoveAt > 60) moveBurst++;
            lastMoveAt = now;
          }
          lastTrackX = tx;
          hud.textContent = act + ' | track:' + tx + ' | sheet:' + sx + ' | bursts:' + moveBurst;
        }
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }
})();
</script>
`

function renderLabWrapperHtml(lanUrl) {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>DSH Mobile Lab</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; background: #0f172a; color: #e2e8f0; font-family: -apple-system, BlinkMacSystemFont, sans-serif; display: flex; flex-direction: column; height: 100vh; }
  .bar { display: flex; align-items: center; gap: 10px; padding: 10px 16px; background: #1e293b; border-bottom: 1px solid #334155; flex-wrap: wrap; }
  .bar button { border: 1px solid #475569; background: #0f172a; color: #e2e8f0; border-radius: 8px; padding: 6px 12px; font-size: 12.5px; cursor: pointer; }
  .bar button.active { background: #2563eb; border-color: #3b82f6; color: #fff; }
  .lan { margin-left: auto; font: 12px ui-monospace, monospace; color: #93c5fd; }
  .stage { flex: 1; display: flex; align-items: center; justify-content: center; overflow: auto; padding: 16px; }
  .frame { background: #000; border-radius: 28px; padding: 10px; box-shadow: 0 24px 64px rgba(0,0,0,.55); border: 2px solid #334155; }
  iframe { display: block; border: none; border-radius: 18px; background: #f6f1e7; }
</style>
</head>
<body>
  <div class="bar">
    <strong>DSH Mobile Lab</strong>
    <button data-preset="390x844" class="active">手机 390×844</button>
    <button data-preset="421x560">汉王 Clear 7 (421×560)</button>
    <button data-preset="632x840">Clear 7 大字 (632×840)</button>
    <button data-preset="768x1024">墨水屏 768×1024</button>
    <button data-preset="1024x768">双栏 1024×768</button>
    <button id="toggle-hud">HUD 开关</button>
    <button id="reload-btn">刷新</button>
    <span class="lan">局域网真机访问：${lanUrl}</span>
  </div>
  <div class="stage">
    <div class="frame"><iframe id="app-frame" width="390" height="844" src="/?debug=1"></iframe></div>
  </div>
  <script>
    const iframe = document.getElementById('app-frame');
    let hudOn = true;
    const setSrc = () => { iframe.src = hudOn ? '/?debug=1' : '/'; };
    document.querySelectorAll('[data-preset]').forEach(btn => {
      btn.onclick = () => {
        document.querySelectorAll('[data-preset]').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const [w, h] = btn.dataset.preset.split('x');
        iframe.width = w; iframe.height = h;
      };
    });
    document.getElementById('toggle-hud').onclick = () => { hudOn = !hudOn; setSrc(); };
    document.getElementById('reload-btn').onclick = () => { iframe.contentWindow.location.reload(); };
  </script>
</body>
</html>`
}

export function buildHeavySampleBook() {
  const blocks = []
  const outline = []
  const zhSample = '在十七世纪末至十八世纪中叶的欧洲城市空间里，制度性收容所与公共救济网络共同塑造了一种新的社会感知机制。原本分散于行会、教区与家庭内部的照护义务，逐渐被收编进一套可度量、可归档的行政秩序之中。档案记录显示，这一转变并非单纯出于医疗技术的演进，而是与土地产权重组、流动人口治理以及市民阶层对公共体面的敏感度同步发生。'
  const enSample = 'Across European urban spaces from the late seventeenth to the mid-eighteenth century, institutional confinement and municipal relief networks forged a new apparatus of social perception. Care obligations once dispersed among guilds, parishes, and households were absorbed into a measurable administrative order.'
  let idx = 0
  for (let c = 1; c <= 12; c++) {
    const hId = `hb_${++idx}`
    outline.push({ id: hId, label: `第 ${c} 章 近代社会与疯癫史考`, level: 1 })
    blocks.push({ id: hId, type: 'heading', level: 1, text: `# Chapter ${c}`, sourceText: `# Chapter ${c}`, translation: `# 第 ${c} 章 近代社会与疯癫史考`, pdfPage: c * 20 })
    for (let p = 1; p <= 95; p++) {
      const bId = `hb_${++idx}`
      blocks.push({
        id: bId,
        type: 'paragraph',
        text: enSample,
        sourceText: enSample,
        translation: `（${c}.${p}）${zhSample}`,
        pdfPage: c * 20 + Math.floor(p / 5),
      })
    }
  }
  return {
    id: 'lab-heavy-book',
    documentId: 'document:lab-heavy-book',
    title: '重型整书压测（500+ 页）',
    name: '重型整书压测（500+ 页）',
    author: 'Klaus Doerner',
    titleSource: 'Heavy Book Stress Test',
    kind: 'book',
    version: 'lab-heavy-v1',
    comparisonAvailable: true,
    pdfAvailable: false,
    pdfLocationAvailable: false,
    outline,
    originalOutline: { outline, hiddenBlocks: [] },
    hiddenBlocks: [],
    blocks,
    originalBlocks: blocks,
  }
}

export function createMobileLabServer() {
  const sample = buildSampleBook()
  const heavy = buildHeavySampleBook()
  const books = { [sample.id]: sample, [heavy.id]: heavy }
  const progressStore = {}
  const marksStore = []

  const sendJson = (res, status, data) => {
    res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
    res.end(JSON.stringify(data))
  }

  return http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`)
    const pathname = url.pathname

    if (pathname === '/lab') {
      const lanUrl = `http://${getLanIp()}:${url.port || 4175}/?debug=1`
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' })
      return res.end(renderLabWrapperHtml(lanUrl))
    }

    // Mock PaperReader Sync API so mobile-app/www works standalone out of the box
    if (pathname.startsWith('/api/paper-reader/')) {
      if (pathname === '/api/paper-reader/sync/health') {
        return sendJson(res, 200, { ok: true, documents: 2, vaultName: 'Lab-Mock', role: 'device' })
      }
      if (pathname === '/api/paper-reader/pipeline/library') {
        return sendJson(res, 200, {
          documents: [sample, heavy].map(b => ({
            id: b.id,
            documentId: b.documentId,
            name: b.name,
            author: b.author,
            titleSource: b.titleSource,
            kind: b.kind,
            ready: true,
            hasCover: false,
            hasPdf: false,
            updatedAt: new Date().toISOString(),
          })),
          folders: [{ id: 'f-demo', name: '测试书库' }],
          meta: { [sample.id]: { folderId: 'f-demo' }, [heavy.id]: { folderId: 'f-demo' } },
        })
      }
      const readingMatch = pathname.match(/^\/api\/paper-reader\/pipeline\/tasks\/([^/]+)\/reading$/)
      if (readingMatch && books[readingMatch[1]]) {
        return sendJson(res, 200, books[readingMatch[1]])
      }
      if (pathname === '/api/paper-reader/pipeline/progress' || pathname === '/api/paper-reader/progress') {
        if (req.method === 'POST') {
          let body = ''
          for await (const chunk of req) body += chunk
          try {
            const parsed = JSON.parse(body || '{}')
            if (parsed.documentId) progressStore[parsed.documentId] = parsed
          } catch {}
          return sendJson(res, 200, { ok: true })
        }
        const docId = url.searchParams.get('documentId')
        return sendJson(res, 200, docId ? { entry: progressStore[docId] || null, progress: progressStore[docId] || null } : { items: progressStore, progress: progressStore })
      }
      if (pathname === '/api/paper-reader/pipeline/highlights') {
        const id = url.searchParams.get('id') || ''
        const marks = marksStore
          .filter(m => !id || m.source?.id === id)
          .map(m => ({
            id: m.id,
            kind: m.kind || 'highlight',
            view: m.selector?.view || 'translation',
            blockId: m.selector?.startBlockId || '',
            quote: m.quote || m.selector?.exact || '',
            prefix: m.selector?.prefix || '',
            suffix: m.selector?.suffix || '',
            style: m.style || 'highlight',
            color: m.color || 'gold',
            comment: m.comment || '',
            tags: m.tags || [],
          }))
        return sendJson(res, 200, { marks })
      }
      if (pathname === '/api/paper-reader/pipeline/bookmarks' || pathname === '/api/paper-reader/bookmarks') {
        if (req.method === 'POST') {
          let body = ''
          for await (const chunk of req) body += chunk
          let parsed = {}
          try { parsed = JSON.parse(body || '{}') } catch {}
          if (parsed.remove) {
            const idx = marksStore.findIndex(m => m.id === parsed.remove)
            if (idx >= 0) marksStore.splice(idx, 1)
            return sendJson(res, 200, { ok: true, removed: parsed.remove })
          }
          if (parsed.update) {
            const cur = marksStore.find(m => m.id === parsed.update)
            if (cur) Object.assign(cur, { comment: parsed.comment ?? cur.comment, style: parsed.style ?? cur.style, color: parsed.color ?? cur.color })
            return sendJson(res, 200, { ok: true, id: parsed.update })
          }
          const created = {
            id: 'lab-mark-' + Date.now() + '-' + marksStore.length,
            kind: parsed.kind || 'highlight',
            source: parsed.source || { kind: 'task', id: sample.id },
            documentId: books[parsed.source?.id]?.documentId || sample.documentId,
            document: { title: books[parsed.source?.id]?.title || sample.title },
            quote: parsed.selection?.exact || parsed.quote || '',
            comment: parsed.comment || '',
            style: parsed.style || 'highlight',
            color: parsed.color || 'gold',
            tags: parsed.tags || [],
            selector: parsed.selection || {},
          }
          marksStore.push(created)
          return sendJson(res, 200, { ok: true, id: created.id, bookmark: created })
        }
        return sendJson(res, 200, { bookmarks: marksStore })
      }
      if (pathname === '/api/paper-reader/pipeline/notices') {
        return sendJson(res, 200, { notices: [] })
      }
      if (pathname === '/api/paper-reader/cloud-pipeline/live/tasks' || pathname === '/api/paper-reader/cloud/live/tasks') {
        return sendJson(res, 200, { tasks: [], activeCount: 0 })
      }
      return sendJson(res, 200, { ok: true })
    }

    const rel = pathname === '/' ? '/index.html' : pathname
    const filePath = path.resolve(WWW_DIR, '.' + rel)
    if (!filePath.startsWith(WWW_DIR) || !existsSync(filePath)) {
      res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
      return res.end('Not found: ' + pathname)
    }

    const ext = path.extname(filePath)
    let buf = await fs.readFile(filePath)
    if (rel === '/index.html') {
      const html = buf.toString('utf8').replace('</head>', `${DEBUG_INJECT_SCRIPT}\n</head>`)
      buf = Buffer.from(html, 'utf8')
    }
    res.writeHead(200, { 'content-type': MIME[ext] || 'application/octet-stream', 'cache-control': 'no-store' })
    res.end(buf)
  })
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  const port = Number(process.env.PORT || 4175)
  const server = createMobileLabServer()
  server.listen(port, '0.0.0.0', () => {
    const lan = getLanIp()
    console.log(`\n[DSH Mobile Lab] Ready!`)
    console.log(`  Mac 模拟器 : http://127.0.0.1:${port}/lab`)
    console.log(`  真机 Wi-Fi : http://${lan}:${port}/?debug=1`)
    console.log(`  按 Ctrl+C 退出\n`)
  })
}
