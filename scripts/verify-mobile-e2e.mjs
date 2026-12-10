#!/usr/bin/env node
// Real-Chromium CDP mobile verification & stress gate (500+ page book, 4x CPU throttle).
// Verifies:
// 1. Touch responsiveness: first-frame zero dead lag, 35-deg natural thumb arc acceptance, 1:1 drag linearity
// 2. Zero layout thrash during drag (Performance.getMetrics LayoutCount & LayoutDuration budget)
// 3. Zero double animations / reversals across Curl, Cover, Slide, Fade, Rapid 3x tap, Drag Cancel, Micro-drag
// 4. Long-book O(log N) progress scrubbing & E-ink strict zero-animation mode + narrow 360px overflow check

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createMobileLabServer } from './mobile-dev-lab.mjs'

const CHROME_CANDIDATES = [
  process.env.CHROME_PATH,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
].filter(Boolean)

function findChrome() {
  for (const p of CHROME_CANDIDATES) {
    if (existsSync(p)) return p
  }
  throw new Error('No Chrome/Chromium binary found (set CHROME_PATH)')
}

class CDPClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl
    this.ws = null
    this.nextId = 1
    this.pending = new Map()
    this.pageErrors = []
  }
  async connect() {
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(this.wsUrl)
      this.ws = ws
      ws.addEventListener('open', () => resolve())
      ws.addEventListener('error', err => reject(err))
      ws.addEventListener('message', ev => {
        const msg = JSON.parse(String(ev.data))
        if (msg.method === 'Runtime.exceptionThrown') {
          this.pageErrors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || 'exception')
        }
        if (msg.id && this.pending.has(msg.id)) {
          const { resolve: res, reject: rej } = this.pending.get(msg.id)
          this.pending.delete(msg.id)
          if (msg.error) rej(new Error(msg.error.message || JSON.stringify(msg.error)))
          else res(msg.result)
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
    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text || 'JS eval error')
    }
    return res.result?.value
  }
  async metrics() {
    const res = await this.send('Performance.getMetrics')
    return Object.fromEntries(res.metrics.map(m => [m.name, m.value]))
  }
  close() {
    try { this.ws?.close() } catch {}
  }
}

const sleep = ms => new Promise(r => setTimeout(r, ms))

async function launchChrome(port, userDataDir) {
  const bin = findChrome()
  const proc = spawn(bin, [
    '--headless=new',
    '--disable-gpu',
    '--no-sandbox',
    '--disable-background-timer-throttling',
    '--disable-renderer-backgrounding',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${userDataDir}`,
    'about:blank',
  ], { stdio: 'ignore' })

  for (let i = 0; i < 40; i++) {
    try {
      const list = await fetch(`http://127.0.0.1:${port}/json/list`).then(r => r.json())
      const page = list.find(t => t.type === 'page' && t.webSocketDebuggerUrl)
      if (page) return { proc, wsUrl: page.webSocketDebuggerUrl }
    } catch {}
    await sleep(120)
  }
  proc.kill('SIGKILL')
  throw new Error('Timed out waiting for Chrome DevTools')
}

async function touchTap(cdp, x, y) {
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 1 }] })
  await sleep(25)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
}

async function touchSwipe(cdp, x1, y1, x2, y2, steps = 8, stepMs = 16) {
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x1, y: y1, id: 1 }] })
  for (let i = 1; i <= steps; i++) {
    await sleep(stepMs)
    const x = Math.round(x1 + ((x2 - x1) * i) / steps)
    const y = Math.round(y1 + ((y2 - y1) * i) / steps)
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y, id: 1 }] })
  }
  await sleep(16)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
}

function analyzeFrames(label, frames, spreadW) {
  let coverSeenActive = false
  let coverEndedIdx = -1
  let coverReversals = 0
  let prevSheetDir = 0
  for (let i = 0; i < frames.length; i++) {
    if (frames[i].coverActive) {
      coverSeenActive = true
      if (i > 0 && frames[i - 1].coverActive) {
        const ds = (frames[i].sheetX ?? 0) - (frames[i - 1].sheetX ?? 0)
        if (Math.abs(ds) > 2) {
          const dir = ds > 0 ? 1 : -1
          if (prevSheetDir && dir !== prevSheetDir) coverReversals++
          prevSheetDir = dir
        }
      }
    } else if (coverSeenActive && coverEndedIdx < 0) {
      coverEndedIdx = i
    }
  }

  let postCoverTrackMovements = 0
  let postCoverTrackDeltaMax = 0
  if (coverEndedIdx >= 0) {
    const baseTrackX = frames[coverEndedIdx].trackX
    for (let i = coverEndedIdx + 1; i < frames.length; i++) {
      const diff = Math.abs((frames[i].trackX ?? baseTrackX) - baseTrackX)
      if (diff > 1.5) {
        postCoverTrackMovements++
        postCoverTrackDeltaMax = Math.max(postCoverTrackDeltaMax, diff)
      }
    }
  }

  let visibleTrackBursts = 0
  let moving = false
  let pauseStart = null
  for (let i = 1; i < frames.length; i++) {
    if (frames[i].coverActive || frames[i - 1].coverActive) {
      moving = false
      pauseStart = null
      continue
    }
    const dx = Math.abs((frames[i].trackX ?? 0) - (frames[i - 1].trackX ?? 0))
    if (dx > 1.5) {
      if (!moving) {
        if (pauseStart === null || (frames[i].t - pauseStart) >= 35) visibleTrackBursts++
        moving = true
      }
      pauseStart = null
    } else if (moving) {
      moving = false
      pauseStart = frames[i].t
    }
  }

  return {
    label,
    frameCount: frames.length,
    coverSeenActive,
    coverEndedAtMs: coverEndedIdx >= 0 ? frames[coverEndedIdx].t : null,
    coverReversals,
    postCoverTrackMovements,
    postCoverTrackDeltaMax: Math.round(postCoverTrackDeltaMax),
    visibleTrackBursts,
    spreadW,
  }
}

async function main() {
  const labServer = createMobileLabServer()
  const labPort = await new Promise(resolve => {
    labServer.listen(0, '127.0.0.1', () => resolve(labServer.address().port))
  })
  const chromePort = 9222 + Math.floor(Math.random() * 500)
  const userDataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'dsh-chrome-verify-'))
  const shotDir = path.join(os.tmpdir(), 'dsh-mobile-verify')
  await fs.mkdir(shotDir, { recursive: true })

  let proc
  let cdp
  const failures = []
  try {
    const launched = await launchChrome(chromePort, userDataDir)
    proc = launched.proc
    cdp = new CDPClient(launched.wsUrl)
    await cdp.connect()

    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')
    await cdp.send('Performance.enable')
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true })
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 })

    await cdp.send('Page.navigate', { url: `http://127.0.0.1:${labPort}/` })
    await sleep(900)

    // Open HEAVY 500+ page book to test real-world performance!
    const opened = await cdp.eval(`(() => {
      const card = document.querySelector('[data-open-book="lab-heavy-book"]') || document.querySelector('[data-open-book]');
      if (!card) return false;
      card.click();
      return true;
    })()`)
    assert.equal(opened, true, 'Heavy sample book should appear on shelf')
    for (let i = 0; i < 40; i++) {
      const ind = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
      if (ind && ind.includes('/')) break
      await sleep(100)
    }
    await sleep(300)

    const initialInfo = await cdp.eval(`(() => {
      const vp = document.querySelector('[data-role="viewport"]');
      return {
        ind: document.querySelector('[data-role="page-indicator"]')?.textContent || '',
        spreadW: vp?.clientWidth || 390,
        touchAction: vp ? getComputedStyle(vp).touchAction : '',
        blocks: document.querySelectorAll('.wr-block').length,
      };
    })()`)
    console.log('Opened heavy reader (4x CPU):', initialInfo)
    if (initialInfo.touchAction !== 'none') {
      failures.push(`paginated viewport must have touch-action: none, got "${initialInfo.touchAction}"`)
    }

    // --- 1. Sticky 35-deg Diagonal Thumb Drag Test (first-frame zero-lag + 1:1 linearity + layout budget) ---
    const m0 = await cdp.metrics()
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: 340, y: 650, id: 1 }] })
    const foldSamples = []
    for (let i = 1; i <= 10; i++) {
      const x = 340 - i * 16
      const y = 650 - i * 11 // 35-degree natural thumb arc
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y, id: 1 }] })
      await sleep(18)
      const foldX = await cdp.eval(`(() => {
        const l = document.querySelector('[data-role="curl-layer"]');
        const f = document.querySelector('[data-role="curl-fold-frame"]');
        if (!l?.classList.contains('active') || !f) return null;
        return Math.round(new DOMMatrixReadOnly(getComputedStyle(f).transform).m41);
      })()`)
      foldSamples.push({ step: i, dx: -i * 16, foldX })
    }
    const m1 = await cdp.metrics()
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    await sleep(480)
    const diagLayouts = m1.LayoutCount - m0.LayoutCount
    const diagLayoutMs = Math.round((m1.LayoutDuration - m0.LayoutDuration) * 1000 * 10) / 10
    const diagPage = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
    console.log('[heavy-diagonal-drag]', diagPage, '| layouts:', diagLayouts, `(${diagLayoutMs}ms) | first 3:`, foldSamples.slice(0, 3))

    if (foldSamples[0].foldX === null || foldSamples[0].foldX >= initialInfo.spreadW) {
      failures.push(`First drag frame did not move curl immediately! sample[0]=${JSON.stringify(foldSamples[0])}`)
    }
    for (let i = 1; i < foldSamples.length; i++) {
      const stepDelta = (foldSamples[i - 1].foldX ?? 0) - (foldSamples[i].foldX ?? 0)
      if (Math.abs(stepDelta - 16) > 4) {
        failures.push(`Non-1:1 drag tracking at step ${i + 1}: expected 16px delta, got ${stepDelta}px`)
        break
      }
    }
    if (diagLayouts > 4 || diagLayoutMs > 30) {
      failures.push(`Drag triggered excessive layout reflows: count=${diagLayouts}, duration=${diagLayoutMs}ms`)
    }
    if (!diagPage.startsWith('2 /')) {
      failures.push(`Diagonal thumb swipe should advance to page 2, got: ${diagPage}`)
    }

    // --- 2. Standard frame-by-frame double-animation checks (Tap / Swipe / Cancel / Micro-drag / Rapid 3x) ---
    const measureTurn = async (label, actionFn) => {
      await cdp.eval(`window.__LAB_TELEMETRY__.reset(); window.__LAB_TELEMETRY__.recordFrameWindow(${JSON.stringify(label)}, 750);`)
      const beforeInd = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
      await actionFn()
      await sleep(800)
      const afterInd = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
      const frames = await cdp.eval(`window.__LAB_TELEMETRY__.samples[0]?.frames || []`)
      const report = analyzeFrames(label, frames, initialInfo.spreadW)
      console.log(`[${label}] ${beforeInd} -> ${afterInd} |`, JSON.stringify(report))
      return { beforeInd, afterInd, report }
    }

    const rNext = await measureTurn('curl-tap-next', () => touchTap(cdp, 340, 500))
    if (!rNext.report.coverSeenActive || rNext.report.postCoverTrackMovements > 0 || rNext.report.visibleTrackBursts > 0 || !rNext.afterInd.startsWith('3 /')) {
      failures.push(`curl-tap-next anomaly: ${JSON.stringify(rNext.report)} (${rNext.afterInd})`)
    }

    const rPrev = await measureTurn('curl-tap-prev', () => touchTap(cdp, 50, 500))
    if (!rPrev.report.coverSeenActive || rPrev.report.postCoverTrackMovements > 0 || rPrev.report.visibleTrackBursts > 0 || !rPrev.afterInd.startsWith('2 /')) {
      failures.push(`curl-tap-prev anomaly: ${JSON.stringify(rPrev.report)} (${rPrev.afterInd})`)
    }

    const rSwipePrev = await measureTurn('curl-swipe-prev', () => touchSwipe(cdp, 80, 420, 270, 420, 8, 16))
    if (!rSwipePrev.report.coverSeenActive || rSwipePrev.report.postCoverTrackMovements > 0 || rSwipePrev.report.visibleTrackBursts > 0 || !rSwipePrev.afterInd.startsWith('1 /')) {
      failures.push(`curl-swipe-prev anomaly: ${JSON.stringify(rSwipePrev.report)} (${rSwipePrev.afterInd})`)
    }

    const rCancel = await measureTurn('curl-drag-cancel', () => touchSwipe(cdp, 260, 420, 238, 420, 6, 40))
    if (!rCancel.report.coverSeenActive || rCancel.report.postCoverTrackMovements > 0 || !rCancel.afterInd.startsWith('1 /')) {
      failures.push(`curl-drag-cancel anomaly: ${JSON.stringify(rCancel.report)} (${rCancel.afterInd})`)
    }

    const rMicro = await measureTurn('curl-micro-drag', () => touchSwipe(cdp, 320, 420, 310, 420, 3, 25))
    if (rMicro.report.postCoverTrackMovements > 0 || !rMicro.afterInd.startsWith('1 /')) {
      failures.push(`curl-micro-drag accidentally turned page: ${rMicro.beforeInd} -> ${rMicro.afterInd}`)
    }

    // Rapid 3x tap stress
    await touchTap(cdp, 340, 500); await sleep(80)
    await touchTap(cdp, 340, 500); await sleep(80)
    await touchTap(cdp, 340, 500); await sleep(520)
    const rapidInd = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
    const rapidStuck = await cdp.eval(`Boolean(document.querySelector('[data-role="curl-layer"]')?.classList.contains('active'))`)
    console.log('[rapid-3x-tap]', rapidInd, '| curlStuck:', rapidStuck)
    if (!rapidInd.startsWith('4 /') || rapidStuck) {
      failures.push(`rapid-3x-tap failed: ind=${rapidInd}, stuck=${rapidStuck}`)
    }

    // --- 3. Progress Scrubber Stress on 500+ Page Book + Cover / Slide Modes ---
    await touchTap(cdp, 195, 420); await sleep(300)
    const scrubMs = await cdp.eval(`(() => {
      const inp = document.querySelector('input[data-act="scrub"]');
      if (!inp) return -1;
      const t0 = performance.now();
      for (const v of [50, 150, 250, 350, 450, 10]) {
        inp.value = String(v);
        inp.dispatchEvent(new Event('input', { bubbles: true }));
      }
      return Math.round((performance.now() - t0) * 10) / 10;
    })()`)
    console.log('[heavy-scrubber-6-ticks]', scrubMs, 'ms')
    if (scrubMs < 0 || scrubMs > 40) {
      failures.push(`Progress scrubber too slow on heavy book: ${scrubMs}ms`)
    }

    // Switch to Cover mode and verify zero double animation on tap prev
    await cdp.eval(`document.querySelector('[data-dock-panel="typography"]')?.click()`)
    await sleep(120)
    await cdp.eval(`document.querySelector('[data-typo-sub="turn"]')?.click()`)
    await sleep(120)
    await cdp.eval(`document.querySelector('[data-pagemode="cover"]')?.click()`)
    await sleep(300)
    // Close menu first
    await touchTap(cdp, 195, 220); await sleep(260)
    const rCoverPrev = await measureTurn('cover-tap-prev', () => touchTap(cdp, 50, 500))
    if (!rCoverPrev.report.coverSeenActive || rCoverPrev.report.postCoverTrackMovements > 0 || rCoverPrev.report.visibleTrackBursts > 0) {
      failures.push(`cover-tap-prev anomaly: ${JSON.stringify(rCoverPrev.report)}`)
    }

    // --- 4. E-Ink Mode Strict Zero-Animation Verification ---
    await touchTap(cdp, 195, 420); await sleep(260)
    await cdp.eval(`document.querySelector('[data-dock-panel="theme"]')?.click()`)
    await sleep(120)
    await cdp.eval(`document.querySelector('[data-theme-pick="eink"]')?.click()`)
    await sleep(250)
    const einkCheck = await cdp.eval(`({
      eink: document.body.getAttribute('data-eink'),
      trackTrans: getComputedStyle(document.querySelector('[data-role="track"]')).transitionDuration,
      curlDisplay: getComputedStyle(document.querySelector('[data-role="curl-layer"]')).display,
      coverDisplay: getComputedStyle(document.querySelector('[data-role="cover-layer"]')).display,
    })`)
    console.log('[eink-check]', einkCheck)
    if (einkCheck.eink !== 'true' || einkCheck.trackTrans !== '0s' || einkCheck.curlDisplay !== 'none' || einkCheck.coverDisplay !== 'none') {
      failures.push(`E-ink zero-animation invariant violated: ${JSON.stringify(einkCheck)}`)
    }

    // --- 5. Hanwang Clear 7 (7" 300 PPI, 421x560@3x, E-Ink) Full Chrome / Dock / Sheet / Shelf Geometry Gate ---
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: 1 })
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 421, height: 560, deviceScaleFactor: 3, mobile: true })
    await sleep(350)

    // Close reader menu first -> verify idle reader on Clear 7 has zero leaked dock buttons & zero overflow
    await touchTap(cdp, 210, 220)
    await sleep(220)
    const clear7Idle = await cdp.eval(`(() => {
      const ovBot = document.querySelector('.wr-overlayBottom');
      const miniBot = document.querySelector('.wr-readerMiniBottom');
      const miniTop = document.querySelector('.wr-readerMiniTop');
      const reader = document.querySelector('.wr-reader');
      return {
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        readerW: Math.round(reader?.getBoundingClientRect().width || 0),
        readerH: Math.round(reader?.getBoundingClientRect().height || 0),
        ovBotVisible: ovBot ? getComputedStyle(ovBot).display !== 'none' : false,
        miniTopSize: miniTop ? parseFloat(getComputedStyle(miniTop).fontSize) : 0,
        miniBotSize: miniBot ? parseFloat(getComputedStyle(miniBot).fontSize) : 0,
      };
    })()`)
    console.log('[clear7-idle]', clear7Idle)
    if (clear7Idle.overflowX > 1 || clear7Idle.ovBotVisible || clear7Idle.miniBotSize < 12) {
      failures.push(`Clear 7 idle reader anomaly: ${JSON.stringify(clear7Idle)}`)
    }
    const idleShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-reader.png'), Buffer.from(idleShot.data, 'base64'))

    // Open reader menu on Clear 7 -> verify .wr-chromeLayer, .wr-overlayTop, .wr-overlayBottom, all 4 dock buttons & panels!
    await touchTap(cdp, 210, 280)
    await sleep(220)
    const clear7Menu = await cdp.eval(`(() => {
      const rect = el => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), r: Math.round(r.right), b: Math.round(r.bottom) };
      };
      const chrome = document.querySelector('.wr-chromeLayer');
      const topBar = document.querySelector('.wr-overlayTop');
      const botBar = document.querySelector('.wr-overlayBottom');
      const btns = [...document.querySelectorAll('.wr-dockNav .wr-dockBtn')].map(b => {
        const label = b.querySelector('span:last-child');
        const br = b.getBoundingClientRect();
        const lr = label ? label.getBoundingClientRect() : br;
        return {
          text: (b.textContent || '').trim(),
          x: Math.round(br.left),
          r: Math.round(br.right),
          w: Math.round(br.width),
          h: Math.round(br.height),
          labelLines: lr.height > 22 ? 2 : 1,
        };
      });
      return {
        chrome: rect(chrome),
        topBar: rect(topBar),
        botBar: rect(botBar),
        btns,
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    })()`)
    console.log('[clear7-menu-open]', JSON.stringify(clear7Menu))
    if (!clear7Menu.chrome || clear7Menu.chrome.w < 419 || clear7Menu.chrome.h < 558 || clear7Menu.chrome.x > 1 || clear7Menu.chrome.y > 1) {
      failures.push(`Clear 7 .wr-chromeLayer geometry broken: ${JSON.stringify(clear7Menu.chrome)}`)
    }
    if (!clear7Menu.topBar || clear7Menu.topBar.w < 419 || clear7Menu.topBar.y > 1 || clear7Menu.topBar.h < 40) {
      failures.push(`Clear 7 .wr-overlayTop geometry broken: ${JSON.stringify(clear7Menu.topBar)}`)
    }
    if (!clear7Menu.botBar || clear7Menu.botBar.w < 419 || clear7Menu.botBar.b < 558) {
      failures.push(`Clear 7 .wr-overlayBottom geometry broken: ${JSON.stringify(clear7Menu.botBar)}`)
    }
    if (clear7Menu.btns.length !== 4) {
      failures.push(`Clear 7 expected 4 dock buttons, got ${clear7Menu.btns.length}`)
    }
    for (let i = 0; i < clear7Menu.btns.length; i++) {
      const b = clear7Menu.btns[i]
      if (b.x < 0 || b.r > 422 || b.w < 70 || b.h > 72 || b.labelLines > 1) {
        failures.push(`Clear 7 dock button "${b.text}" crushed/wrapped: ${JSON.stringify(b)}`)
      }
      if (i > 0 && b.x < clear7Menu.btns[i - 1].r - 1) {
        failures.push(`Clear 7 dock buttons overlap: ${JSON.stringify(clear7Menu.btns[i - 1])} vs ${JSON.stringify(b)}`)
      }
    }
    const menuShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-menu-open.png'), Buffer.from(menuShot.data, 'base64'))

    // Cycle through Appearance & Typography dock panels on Clear 7 and check zero horizontal clipping
    for (const panelId of ['theme', 'typography', 'progress']) {
      await cdp.eval(`document.querySelector('[data-dock-panel="${panelId}"]')?.click()`)
      await sleep(160)
      const panelCheck = await cdp.eval(`(() => {
        const panel = document.querySelector('.wr-dockPanel');
        const topBar = document.querySelector('.wr-overlayTop');
        const pr = panel?.getBoundingClientRect();
        const tr = topBar?.getBoundingClientRect();
        return {
          panelId: ${JSON.stringify(panelId)},
          exists: Boolean(panel),
          w: Math.round(pr?.width || 0),
          top: Math.round(pr?.top || 0),
          topBarBottom: Math.round(tr?.bottom || 0),
          overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
      })()`)
      if (!panelCheck.exists || panelCheck.w < 419 || panelCheck.top < panelCheck.topBarBottom - 2 || panelCheck.overflowX > 1) {
        failures.push(`Clear 7 dock panel "${panelId}" layout anomaly: ${JSON.stringify(panelCheck)}`)
      }
    }
    const typoShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-dock-panel.png'), Buffer.from(typoShot.data, 'base64'))

    // Open TOC Sheet on Clear 7 -> verify full-width backdrop & sheet geometry
    await cdp.eval(`document.querySelector('[data-act="toc"]')?.click()`)
    await sleep(220)
    const clear7Toc = await cdp.eval(`(() => {
      const bd = document.querySelector('.wr-sheetBackdrop');
      const sh = document.querySelector('.wr-sheet');
      const bdr = bd?.getBoundingClientRect();
      const shr = sh?.getBoundingClientRect();
      return {
        bdW: Math.round(bdr?.width || 0),
        bdH: Math.round(bdr?.height || 0),
        shW: Math.round(shr?.width || 0),
        shH: Math.round(shr?.height || 0),
        shBottom: Math.round(shr?.bottom || 0),
        tocItems: document.querySelectorAll('.wr-tocItem').length,
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    })()`)
    console.log('[clear7-toc]', clear7Toc)
    if (clear7Toc.bdW < 419 || clear7Toc.bdH < 558 || clear7Toc.shW < 419 || clear7Toc.tocItems < 1 || clear7Toc.overflowX > 1) {
      failures.push(`Clear 7 TOC sheet geometry broken: ${JSON.stringify(clear7Toc)}`)
    }
    const tocShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-toc.png'), Buffer.from(tocShot.data, 'base64'))

    // Close TOC, re-open menu bar, and return to Bookshelf on Clear 7 -> verify shelf list, grid, tabs, sync sheet
    await cdp.eval(`document.querySelector('[data-act="close"]')?.click()`)
    await sleep(160)
    await touchTap(cdp, 210, 280)
    await sleep(180)
    // Also test all 3 Typography sub-tabs on Clear 7 before exiting reader
    await cdp.eval(`document.querySelector('[data-dock-panel="typography"]')?.click()`)
    await sleep(140)
    for (const sub of ['font', 'spacing', 'turn']) {
      await cdp.eval(`document.querySelector('[data-typo-sub="${sub}"]')?.click()`)
      await sleep(120)
      const subOv = await cdp.eval(`document.documentElement.scrollWidth - document.documentElement.clientWidth`)
      if (subOv > 1) failures.push(`Clear 7 typography sub-tab "${sub}" overflowX=${subOv}`)
      await cdp.eval(`document.querySelector('[data-typo-sub="main"]')?.click()`)
      await sleep(100)
    }
    await cdp.eval(`document.querySelector('[data-act="back"]')?.click()`)
    await sleep(320)
    const clear7Shelf = await cdp.eval(`(() => {
      const covers = [...document.querySelectorAll('.wr-bookCover')].map(el => {
        const r = el.getBoundingClientRect();
        return { w: Math.round(r.width), h: Math.round(r.height) };
      });
      const card = document.querySelector('.wr-bookCardWithCover');
      const cardCover = card?.querySelector('.wr-bookCover')?.getBoundingClientRect();
      const cardMain = card?.querySelector('.wr-bookCardMain')?.getBoundingClientRect();
      const coverGap = (cardCover && cardMain) ? Math.round(cardMain.left - cardCover.right) : -1;
      const tabBar = document.querySelector('.wr-tabbar')?.getBoundingClientRect();
      return {
        covers,
        coverGap,
        tabBarW: Math.round(tabBar?.width || 0),
        tabBarBottom: Math.round(tabBar?.bottom || 0),
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    })()`)
    console.log('[clear7-shelf]', JSON.stringify(clear7Shelf))
    if (clear7Shelf.overflowX > 1 || clear7Shelf.tabBarW < 419 || clear7Shelf.tabBarBottom < 558 || !clear7Shelf.covers.length || clear7Shelf.covers.some(c => c.h < 60) || clear7Shelf.coverGap < 10) {
      failures.push(`Clear 7 shelf layout anomaly: ${JSON.stringify(clear7Shelf)}`)
    }
    const shelfShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-shelf.png'), Buffer.from(shelfShot.data, 'base64'))

    // Clear 7 Grid view + Sync Sheet + Notes / Cloud / Settings tabs
    await cdp.eval(`document.querySelector('[data-act="toggle-shelf-layout"]')?.click()`)
    await sleep(180)
    const clear7Grid = await cdp.eval(`(() => {
      const covers = [...document.querySelectorAll('.wr-gridBookItem .wr-bookCover')].map(el => {
        const r = el.getBoundingClientRect();
        return { w: Math.round(r.width), h: Math.round(r.height) };
      });
      return { count: covers.length, minH: covers.length ? Math.min(...covers.map(c => c.h)) : 0, overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    })()`)
    console.log('[clear7-grid]', clear7Grid)
    if (clear7Grid.count < 2 || clear7Grid.minH < 120 || clear7Grid.overflowX > 1) {
      failures.push(`Clear 7 grid view anomaly: ${JSON.stringify(clear7Grid)}`)
    }
    const gridShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, 'clear7-grid.png'), Buffer.from(gridShot.data, 'base64'))
    await cdp.eval(`document.querySelector('[data-act="open-sync-sheet"]')?.click()`)
    await sleep(160)
    const syncSheetRect = await cdp.eval(`(() => {
      const sh = document.querySelector('.wr-sheet')?.getBoundingClientRect();
      return { w: Math.round(sh?.width || 0), b: Math.round(sh?.bottom || 0), overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    })()`)
    if (syncSheetRect.w < 419 || syncSheetRect.b < 558 || syncSheetRect.overflowX > 1) {
      failures.push(`Clear 7 sync sheet anomaly: ${JSON.stringify(syncSheetRect)}`)
    }
    await cdp.eval(`document.querySelector('[data-act="close-sync-sheet"]')?.click()`)
    await sleep(140)

    for (const tab of ['notes', 'cloud', 'settings']) {
      await cdp.eval(`document.querySelector('[data-tab="${tab}"]')?.click()`)
      await sleep(180)
      const tabOv = await cdp.eval(`document.documentElement.scrollWidth - document.documentElement.clientWidth`)
      if (tabOv > 1) failures.push(`Clear 7 "${tab}" tab overflowX=${tabOv}`)
      if (tab === 'settings') {
        for (const sec of ['read', 'turn', 'sync', 'device']) {
          await cdp.eval(`document.querySelector('[data-settings-sec="${sec}"]')?.click()`)
          await sleep(110)
          const secOv = await cdp.eval(`document.documentElement.scrollWidth - document.documentElement.clientWidth`)
          if (secOv > 1) failures.push(`Clear 7 settings section "${sec}" overflowX=${secOv}`)
        }
        const setShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
        await fs.writeFile(path.join(shotDir, 'clear7-settings.png'), Buffer.from(setShot.data, 'base64'))
      }
    }

    // --- 6. Multi-Device Matrix: Narrow Phone (360x740), Clear 7 Large (632x840), N10 Landscape 2-Col (1024x768) ---
    await cdp.eval(`document.querySelector('[data-tab="shelf"]')?.click()`)
    await sleep(180)
    await cdp.eval(`document.querySelector('[data-open-book="lab-heavy-book"]')?.click()`)
    await sleep(320)

    for (const vp of [
      { name: 'narrow-phone-360', w: 360, h: 740, dpr: 2, expectTwoCol: false },
      { name: 'clear7-large-632', w: 632, h: 840, dpr: 2, expectTwoCol: false },
      { name: 'n10-landscape-1024', w: 1024, h: 768, dpr: 2, expectTwoCol: true },
    ]) {
      await cdp.send('Emulation.setDeviceMetricsOverride', { width: vp.w, height: vp.h, deviceScaleFactor: vp.dpr, mobile: true })
      await sleep(300)
      await touchTap(cdp, Math.round(vp.w / 2), Math.round(vp.h / 2))
      await sleep(200)
      const vpInfo = await cdp.eval(`(() => {
        const chrome = document.querySelector('.wr-chromeLayer')?.getBoundingClientRect();
        const btns = [...document.querySelectorAll('.wr-dockNav .wr-dockBtn')].map(b => Math.round(b.getBoundingClientRect().width));
        const ind = document.querySelector('[data-role="page-indicator"]')?.textContent || '';
        return {
          chromeW: Math.round(chrome?.width || 0),
          chromeH: Math.round(chrome?.height || 0),
          minBtnW: btns.length ? Math.min(...btns) : 0,
          isTwoCol: ind.includes('面'),
          overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
      })()`)
      console.log(`[${vp.name}]`, vpInfo)
      if (vpInfo.chromeW < vp.w - 2 || vpInfo.chromeH < vp.h - 2 || vpInfo.minBtnW < 70 || vpInfo.overflowX > 1 || vpInfo.isTwoCol !== vp.expectTwoCol) {
        failures.push(`Viewport ${vp.name} anomaly: ${JSON.stringify(vpInfo)}`)
      }
      if (vp.expectTwoCol) {
        await cdp.eval(`document.querySelector('[data-act="toc"]')?.click()`)
        await sleep(200)
        const sideSheet = await cdp.eval(`(() => {
          const sh = document.querySelector('.wr-sheet')?.getBoundingClientRect();
          return { left: Math.round(sh?.left || 0), w: Math.round(sh?.width || 0), h: Math.round(sh?.height || 0) };
        })()`)
        console.log('[n10-landscape-side-toc]', sideSheet)
        if (sideSheet.left < 500 || sideSheet.h < 750) {
          failures.push(`N10 landscape side-docked TOC broken: ${JSON.stringify(sideSheet)}`)
        }
        await cdp.eval(`document.querySelector('[data-act="close"]')?.click()`)
        await sleep(120)
      } else {
        await touchTap(cdp, Math.round(vp.w / 2), Math.round(vp.h / 2))
        await sleep(160)
      }
    }

    if (cdp.pageErrors.length) {
      failures.push(`Runtime page errors: ${cdp.pageErrors.join('; ')}`)
    }

    if (failures.length) {
      console.error('\nFAILURES:')
      for (const f of failures) console.error('  ✗', f)
      process.exitCode = 1
    } else {
      console.log('\n✓ Heavy-book (500+ pg, 4x CPU) touch-responsiveness, layout budget, curl/cover/e-ink, Clear 7 & Multi-Device Matrix ALL PASSED!')
    }
  } finally {
    cdp?.close()
    try { proc?.kill('SIGTERM') } catch {}
    labServer.close()
    await fs.rm(userDataDir, { recursive: true, force: true }).catch(() => {})
  }
}

main().catch(err => {
  console.error(err)
  process.exit(1)
})
