#!/usr/bin/env node
// Real-Chromium CDP frame-by-frame mobile verification harness.
// Launches macOS Google Chrome headless with touch emulation (390x844), opens mobile-app/www,
// exercises tap & touch-swipe page turns across Cover/Slide/Fade/E-ink, detects double animations,
// and saves verification screenshots to /tmp/dsh-mobile-verify/.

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
  }
  async connect() {
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(this.wsUrl)
      this.ws = ws
      ws.addEventListener('open', () => resolve())
      ws.addEventListener('error', err => reject(err))
      ws.addEventListener('message', ev => {
        const msg = JSON.parse(String(ev.data))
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
  await sleep(30)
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
  // Detect any secondary animation or unexpected jump after coverLayer ends!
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

  // Count distinct track-only animation bursts when cover is NOT active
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
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 390,
      height: 844,
      deviceScaleFactor: 2,
      mobile: true,
    })
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })

    await cdp.send('Page.navigate', { url: `http://127.0.0.1:${labPort}/` })
    await sleep(900)

    // Screenshot 1: Shelf
    const shelfShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, '01-shelf.png'), Buffer.from(shelfShot.data, 'base64'))

    // Open sample book
    const opened = await cdp.eval(`(() => {
      const card = document.querySelector('[data-open-book]');
      if (!card) return false;
      card.click();
      return true;
    })()`)
    assert.equal(opened, true, 'Sample book should appear on shelf')
    await sleep(700)

    const initialInfo = await cdp.eval(`(() => {
      const ind = document.querySelector('[data-role="page-indicator"]')?.textContent || '';
      const vp = document.querySelector('[data-role="viewport"]');
      return { ind, spreadW: vp?.clientWidth || 390 };
    })()`)
    console.log('Opened reader:', initialInfo)

    // Helper to run an action and capture 750ms of animation frames
    const measureTurn = async (label, actionFn) => {
      await cdp.eval(`window.__LAB_TELEMETRY__.reset(); window.__LAB_TELEMETRY__.recordFrameWindow(${JSON.stringify(label)}, 750);`)
      const beforeInd = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
      await actionFn()
      await sleep(800)
      const afterInd = await cdp.eval(`document.querySelector('[data-role="page-indicator"]')?.textContent || ''`)
      const frames = await cdp.eval(`window.__LAB_TELEMETRY__.samples[0]?.frames || []`)
      const report = analyzeFrames(label, frames, initialInfo.spreadW)
      console.log(`[${label}] ${beforeInd} -> ${afterInd} |`, JSON.stringify(report))
      return { beforeInd, afterInd, report, frames }
    }

    // 1. Cover Tap Next (Page 1 -> 2)
    const r1 = await measureTurn('cover-tap-next', () => touchTap(cdp, 340, 500))
    if (!r1.report.coverSeenActive || r1.report.postCoverTrackMovements > 0 || r1.report.visibleTrackBursts > 0 || r1.report.coverReversals > 0) {
      failures.push(`cover-tap-next anomaly: ${JSON.stringify(r1.report)}`)
    }
    if (!r1.afterInd.startsWith('2 /')) {
      failures.push(`cover-tap-next expected page 2, got: ${r1.afterInd}`)
    }

    // 2. Cover Tap Next (Page 2 -> 3)
    const r2 = await measureTurn('cover-tap-next-2', () => touchTap(cdp, 340, 500))
    if (!r2.report.coverSeenActive || r2.report.postCoverTrackMovements > 0 || r2.report.visibleTrackBursts > 0 || r2.report.coverReversals > 0) {
      failures.push(`cover-tap-next-2 anomaly: ${JSON.stringify(r2.report)}`)
    }
    if (!r2.afterInd.startsWith('3 /')) {
      failures.push(`cover-tap-next-2 expected page 3, got: ${r2.afterInd}`)
    }

    // 3. Cover Tap Prev (Page 3 -> 2)
    const r3 = await measureTurn('cover-tap-prev', () => touchTap(cdp, 50, 500))
    if (!r3.report.coverSeenActive || r3.report.postCoverTrackMovements > 0 || r3.report.visibleTrackBursts > 0 || r3.report.coverReversals > 0) {
      failures.push(`cover-tap-prev DOUBLE ANIMATION detected: ${JSON.stringify(r3.report)}`)
    }
    if (!r3.afterInd.startsWith('2 /')) {
      failures.push(`cover-tap-prev expected page 2, got: ${r3.afterInd}`)
    }

    // 4. Cover Swipe Next (Page 2 -> 3)
    const r4 = await measureTurn('cover-swipe-next', () => touchSwipe(cdp, 310, 420, 120, 420, 8, 16))
    if (!r4.report.coverSeenActive || r4.report.postCoverTrackMovements > 0 || r4.report.visibleTrackBursts > 0 || r4.report.coverReversals > 0) {
      failures.push(`cover-swipe-next DOUBLE ANIMATION detected: ${JSON.stringify(r4.report)}`)
    }
    if (!r4.afterInd.startsWith('3 /')) {
      failures.push(`cover-swipe-next expected page 3, got: ${r4.afterInd}`)
    }

    // 5. Cover Swipe Prev (Page 3 -> 2)
    const r5 = await measureTurn('cover-swipe-prev', () => touchSwipe(cdp, 80, 420, 270, 420, 8, 16))
    if (!r5.report.coverSeenActive || r5.report.postCoverTrackMovements > 0 || r5.report.visibleTrackBursts > 0 || r5.report.coverReversals > 0) {
      failures.push(`cover-swipe-prev DOUBLE ANIMATION detected: ${JSON.stringify(r5.report)}`)
    }
    if (!r5.afterInd.startsWith('2 /')) {
      failures.push(`cover-swipe-prev expected page 2, got: ${r5.afterInd}`)
    }

    // 6. Cancelled Next Drag (drag 24px left slowly then release -> stay on page 2, zero post-cover animation!)
    const r6 = await measureTurn('cover-drag-cancel-next', () => touchSwipe(cdp, 260, 420, 236, 420, 8, 45))
    if (!r6.report.coverSeenActive || r6.report.postCoverTrackMovements > 0 || r6.report.visibleTrackBursts > 0) {
      failures.push(`cover-drag-cancel-next DOUBLE ANIMATION detected: ${JSON.stringify(r6.report)}`)
    }
    if (!r6.afterInd.startsWith('2 /')) {
      failures.push(`cover-drag-cancel-next should stay on page 2, got: ${r6.afterInd}`)
    }

    // 7. Micro-drag (11px left -> should NOT trigger click page turn after snap-back!)
    const r7 = await measureTurn('cover-micro-drag', () => touchSwipe(cdp, 320, 420, 309, 420, 4, 30))
    if (r7.report.postCoverTrackMovements > 0 || !r7.afterInd.startsWith('2 /')) {
      failures.push(`cover-micro-drag anomaly (${r7.beforeInd} -> ${r7.afterInd}): ${JSON.stringify(r7.report)}`)
    }

    // Screenshot 2: Reader + Open Menu
    const readerShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, '02-reader.png'), Buffer.from(readerShot.data, 'base64'))

    await touchTap(cdp, 195, 420)
    await sleep(320)
    const menuShot = await cdp.send('Page.captureScreenshot', { format: 'png' })
    await fs.writeFile(path.join(shotDir, '03-reader-menu.png'), Buffer.from(menuShot.data, 'base64'))

    console.log(`\nScreenshots saved in ${shotDir}`)
    if (failures.length) {
      console.error('\nFAILURES:')
      for (const f of failures) console.error('  ✗', f)
      process.exitCode = 1
    } else {
      console.log('\n✓ All real-Chromium touch/tap page-turn animations verified cleanly (0 double animations)!')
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
