// Hardware-accelerated WeRead-style page-turn animation & physics engine.
// Supports: 'cover' (WeRead overlay sheet + shadow + subtle under-page parallax),
// 'slide' (velocity-adaptive smooth slide), 'fade' (soft crossfade), 'none' (instant / e-ink).

import { resolveTapZoneAction } from './reading-core.js'
import { PageCurlRenderer, populateSinglePageColumns } from './page-curl.js'

export const PAGE_TRANSITION_MODES = ['curl', 'cover', 'slide', 'fade', 'none']

export function normalizePageTransition(mode, isEink = false) {
  if (isEink) return 'none'
  return PAGE_TRANSITION_MODES.includes(mode) ? mode : 'curl'
}

export function computeSnapDuration({ remainPx = 0, spreadWidth = 360, velocityPxPerMs = 0, baseMs = 250 } = {}) {
  const w = Math.max(240, Number(spreadWidth) || 360)
  const ratio = Math.max(0.08, Math.min(1, Math.abs(Number(remainPx) || 0) / w))
  const v = Math.abs(Number(velocityPxPerMs) || 0)
  if (v > 0.35) {
    const physicsMs = Math.abs(remainPx) / Math.min(2.6, v * 1.15)
    return Math.round(Math.max(135, Math.min(240, physicsMs)))
  }
  return Math.round(Math.max(150, Math.min(290, baseMs * (0.45 + 0.55 * ratio))))
}

export function resolveGestureSwipe({ dx = 0, dy = 0, dt = 0, vx = 0, spreadWidth = 360 } = {}) {
  const absX = Math.abs(Number(dx) || 0)
  const absY = Math.abs(Number(dy) || 0)
  const elapsed = Math.max(1, Number(dt) || 1)
  const width = Math.max(240, Number(spreadWidth) || 360)
  const speed = Math.abs(Number(vx) || (dx / elapsed))
  if (absX <= absY * 1.12) return 'stay'
  const distThreshold = Math.max(38, Math.min(96, Math.round(width * 0.22)))
  if (absX >= distThreshold) return dx < 0 ? 'next' : 'prev'
  if (absX >= 18 && (speed >= 0.32 || elapsed <= 280)) return dx < 0 ? 'next' : 'prev'
  return 'stay'
}

const EASE_OUT = 'cubic-bezier(0.22, 1, 0.36, 1)'
const PARALLAX_PX = 20
const MAX_DIM = 0.14

export class PageTurnEngine {
  constructor(ctrl) {
    this.ctrl = ctrl
    this.coverLayerEl = null
    this.coverDimEl = null
    this.coverSheetEl = null
    this.coverColsEl = null
    this.coverCachedPage = -1
    this.coverVersion = 1
    this.coverCachedVersion = 0
    this.animTimer = null
    this.bounceTimer = null
    this.cleanupTransition = null
    this.activeAnim = null
    this.dragState = null
    this.curl = new PageCurlRenderer(this)
  }

  attach(viewportEl) {
    this.coverLayerEl = viewportEl?.querySelector('[data-role="cover-layer"]') || null
    this.coverDimEl = viewportEl?.querySelector('[data-role="cover-dim"]') || null
    this.coverSheetEl = viewportEl?.querySelector('[data-role="cover-sheet"]') || null
    this.coverColsEl = viewportEl?.querySelector('[data-role="cover-columns"]') || null
    this.curl.attach(viewportEl)
    this.coverCachedPage = -1
  }

  destroy() {
    this.cancelTimers()
    this.curl.destroy()
    this.activeAnim = null
    this.dragState = null
  }

  cancelTimers() {
    clearTimeout(this.animTimer)
    clearTimeout(this.bounceTimer)
    this.animTimer = null
    this.bounceTimer = null
    if (this.cleanupTransition) {
      this.cleanupTransition()
      this.cleanupTransition = null
    }
  }

  awaitCoverEnd(fallbackMs, onDone) {
    let settled = false
    const finish = () => {
      if (settled) return
      settled = true
      this.cancelTimers()
      onDone()
    }
    const sheet = this.coverSheetEl
    if (sheet) {
      const handler = e => {
        if (e.target === sheet && e.propertyName === 'transform') finish()
      }
      sheet.addEventListener('transitionend', handler)
      this.cleanupTransition = () => sheet.removeEventListener('transitionend', handler)
    }
    this.animTimer = setTimeout(finish, fallbackMs)
  }

  isEink() {
    const s = this.ctrl.settings || {}
    return s.theme === 'eink' || s.deviceMode === 'eink'
  }

  mode() {
    return normalizePageTransition(this.ctrl.settings?.pageTransition, this.isEink())
  }

  markMirrorDirty() {
    this.coverVersion++
    this.coverCachedPage = -1
    this.curl.markDirty()
  }

  syncMirrorImage(ref, url) {
    if (!ref || !url) return
    if (this.coverColsEl) {
      this.coverColsEl.querySelectorAll(`img[data-asset-ref="${CSS.escape(ref)}"]`).forEach(img => {
        img.src = url
      })
    }
    this.curl.syncImage(ref, url)
  }

  syncMirrorGeometry() {
    this.coverCachedPage = -1
    this.curl.syncGeometry()
  }

  prepareCoverPage(pageIndex) {
    const { columnsEl, layoutInfo } = this.ctrl
    if (!this.coverColsEl || !this.coverSheetEl || !columnsEl || !layoutInfo) return false
    this.coverSheetEl.classList.toggle('two-col-spread', layoutInfo.colsPerSpread === 2)
    if (this.coverCachedPage !== pageIndex || this.coverCachedVersion !== this.coverVersion) {
      populateSinglePageColumns(this.coverColsEl, columnsEl, layoutInfo, pageIndex)
      this.coverCachedPage = pageIndex
      this.coverCachedVersion = this.coverVersion
    }
    return true
  }

  hideCoverLayer() {
    if (!this.coverLayerEl) return
    this.coverLayerEl.classList.remove('active')
    if (this.coverSheetEl) {
      this.coverSheetEl.style.transition = 'none'
    }
    if (this.coverDimEl) {
      this.coverDimEl.style.transition = 'none'
      this.coverDimEl.style.opacity = '0'
    }
  }

  commitTrackAndHideCover(targetPage, spreadW) {
    this.setTrackImmediate(-targetPage * spreadW)
    void this.ctrl.trackEl?.offsetWidth
    this.hideCoverLayer()
    this.curl.hide()
  }

  setTrackImmediate(xPx) {
    const track = this.ctrl.trackEl
    if (!track) return
    track.style.transition = 'none'
    track.style.transform = `translate3d(${xPx}px, 0, 0)`
  }

  setTrackAnimated(xPx, durationMs = 240) {
    const track = this.ctrl.trackEl
    if (!track) return
    track.style.transition = `transform ${durationMs}ms ${EASE_OUT}`
    track.style.transform = `translate3d(${xPx}px, 0, 0)`
  }

  finishPending() {
    if (!this.activeAnim) return
    this.cancelTimers()
    this.curl.cancelAnim()
    const anim = this.activeAnim
    this.activeAnim = null
    const spreadW = this.ctrl.layoutInfo?.spreadWidth || this.ctrl.viewportEl?.clientWidth || 360
    this.commitTrackAndHideCover(this.ctrl.currentPage, spreadW)
    if (anim.fadeReset && this.ctrl.trackEl) {
      this.ctrl.trackEl.style.opacity = ''
    }
  }

  edgeBounce(direction) {
    if (this.mode() === 'none') return
    const track = this.ctrl.trackEl
    if (!track) return
    this.finishPending()
    const spreadW = this.ctrl.layoutInfo?.spreadWidth || this.ctrl.viewportEl?.clientWidth || 360
    const base = -this.ctrl.currentPage * spreadW
    const nudge = direction === 'prev' ? 24 : -24
    track.style.transition = 'transform 115ms cubic-bezier(0.3, 0, 0.4, 1)'
    track.style.transform = `translate3d(${base + nudge}px, 0, 0)`
    this.bounceTimer = setTimeout(() => {
      track.style.transition = `transform 210ms ${EASE_OUT}`
      track.style.transform = `translate3d(${base}px, 0, 0)`
      this.bounceTimer = setTimeout(() => {
        track.style.transition = 'none'
      }, 220)
    }, 115)
  }

  // Called for discrete button / tap / physical key page turns
  turnToPage(targetPage, direction) {
    const ctrl = this.ctrl
    const spreadW = ctrl.layoutInfo?.spreadWidth || ctrl.viewportEl?.clientWidth || 360
    const prevPage = ctrl.currentPage
    if (targetPage === prevPage) return
    this.finishPending()
    ctrl.currentPage = targetPage
    ctrl.updatePageIndicator()

    const m = this.mode()
    if (m === 'none') {
      this.setTrackImmediate(-targetPage * spreadW)
      return
    }
    if (m === 'fade') {
      this.runFadeTurn(targetPage, direction, spreadW)
      return
    }
    if (m === 'slide') {
      this.setTrackImmediate(-prevPage * spreadW)
      void ctrl.trackEl?.offsetWidth
      this.setTrackAnimated(-targetPage * spreadW, 250)
      this.activeAnim = { type: 'slide' }
      this.animTimer = setTimeout(() => {
        this.activeAnim = null
        if (ctrl.trackEl) ctrl.trackEl.style.transition = 'none'
      }, 270)
      return
    }
    if (m === 'curl') {
      this.runCurlTapTurn(prevPage, targetPage, direction, spreadW)
      return
    }
    // WeRead 'cover'
    this.runCoverTapTurn(prevPage, targetPage, direction, spreadW)
  }

  runCurlTapTurn(prevPage, targetPage, direction, spreadW) {
    const isNext = direction === 'next'
    const topPage = isNext ? prevPage : targetPage
    const underPage = isNext ? targetPage : prevPage
    if (!this.curl.prepareTurn({ topPage, underPage, spreadW, maxTiltDeg: isNext ? -5.8 : -4.2 })) {
      this.runCoverTapTurn(prevPage, targetPage, direction, spreadW)
      return
    }
    this.activeAnim = { type: 'curl' }
    this.curl.animate({
      fromP: isNext ? 0 : 1,
      toP: isNext ? 1 : 0,
      durationMs: 360,
      onComplete: () => {
        this.activeAnim = null
        this.commitTrackAndHideCover(targetPage, spreadW)
      },
    })
  }

  runFadeTurn(targetPage, direction, spreadW) {
    const track = this.ctrl.trackEl
    if (!track) return
    const drift = direction === 'next' ? 10 : -10
    track.style.transition = 'none'
    track.style.opacity = '0.18'
    track.style.transform = `translate3d(${-targetPage * spreadW + drift}px, 0, 0)`
    void track.offsetWidth
    track.style.transition = `opacity 200ms ease-out, transform 220ms ${EASE_OUT}`
    track.style.opacity = '1'
    track.style.transform = `translate3d(${-targetPage * spreadW}px, 0, 0)`
    this.activeAnim = { type: 'fade', fadeReset: true }
    this.animTimer = setTimeout(() => {
      this.activeAnim = null
      track.style.transition = 'none'
      track.style.opacity = ''
    }, 240)
  }

  runCoverTapTurn(prevPage, targetPage, direction, spreadW) {
    const isNext = direction === 'next'
    const topPage = isNext ? prevPage : targetPage
    const underPage = isNext ? targetPage : prevPage
    if (!this.coverLayerEl || !this.coverSheetEl || !this.coverColsEl || !this.coverDimEl || !this.prepareCoverPage(topPage)) {
      this.setTrackAnimated(-targetPage * spreadW, 240)
      return
    }

    // Initial state (no transition)
    this.coverSheetEl.style.transition = 'none'
    this.coverDimEl.style.transition = 'none'
    if (isNext) {
      this.coverSheetEl.style.transform = 'translate3d(0px, 0, 0)'
      this.coverDimEl.style.opacity = String(MAX_DIM)
      this.setTrackImmediate(-underPage * spreadW + PARALLAX_PX)
    } else {
      this.coverSheetEl.style.transform = `translate3d(${-spreadW}px, 0, 0)`
      this.coverDimEl.style.opacity = '0'
      this.setTrackImmediate(-underPage * spreadW)
    }

    this.coverLayerEl.classList.add('active')
    void this.coverSheetEl.offsetWidth

    const dur = 265
    this.coverSheetEl.style.transition = `transform ${dur}ms ${EASE_OUT}`
    this.coverDimEl.style.transition = `opacity ${dur}ms ease-out`
    if (isNext) {
      this.coverSheetEl.style.transform = `translate3d(${-spreadW}px, 0, 0)`
      this.coverDimEl.style.opacity = '0'
      this.setTrackAnimated(-underPage * spreadW, dur)
    } else {
      this.coverSheetEl.style.transform = 'translate3d(0px, 0, 0)'
      this.coverDimEl.style.opacity = String(MAX_DIM)
      this.setTrackAnimated(-underPage * spreadW + PARALLAX_PX, dur)
    }

    this.activeAnim = { type: 'cover' }
    this.awaitCoverEnd(dur + 80, () => {
      this.activeAnim = null
      this.commitTrackAndHideCover(targetPage, spreadW)
    })
  }

  // --- Interactive drag lifecycle ---

  beginDrag(spreadW, startY = null) {
    this.finishPending()
    const m = this.mode()
    this.dragState = {
      mode: m,
      spreadW,
      startY,
      coverDir: null,
      edgeBlocked: false,
      lastDx: 0,
      lastTime: Date.now(),
      vx: 0,
    }
    if (this.ctrl.trackEl) this.ctrl.trackEl.style.transition = 'none'
  }

  updateDrag(dx, curY = null) {
    const st = this.dragState
    if (!st) return
    const now = Date.now()
    const dt = Math.max(1, now - st.lastTime)
    if (dt >= 4) {
      const instV = (dx - st.lastDx) / dt
      st.vx = st.vx * 0.45 + instV * 0.55
      st.lastDx = dx
      st.lastTime = now
    }

    const ctrl = this.ctrl
    const spreadW = st.spreadW
    if (st.mode === 'none') return

    const atStart = ctrl.currentPage === 0 && dx > 0
    const atEnd = ctrl.currentPage >= ctrl.totalPages - 1 && dx < 0

    if (st.mode === 'slide' || st.mode === 'fade') {
      const damp = atStart || atEnd ? 0.3 : (st.mode === 'fade' ? 0.25 : 1)
      this.setTrackImmediate(-ctrl.currentPage * spreadW + dx * damp)
      if (st.mode === 'fade' && ctrl.trackEl && !atStart && !atEnd) {
        const p = Math.min(1, Math.abs(dx) / spreadW)
        ctrl.trackEl.style.opacity = String((1 - p * 0.45).toFixed(3))
      }
      return
    }

    // Cover / Curl interactive drag
    if (atStart || atEnd) {
      if (st.coverDir) {
        this.hideCoverLayer()
        this.curl.hide()
        st.coverDir = null
      }
      st.edgeBlocked = true
      this.setTrackImmediate(-ctrl.currentPage * spreadW + dx * 0.28)
      return
    }

    st.edgeBlocked = false
    const wantDir = dx < 0 ? 'next' : dx > 0 ? 'prev' : st.coverDir
    if (!wantDir) return

    if (st.mode === 'curl') {
      if (st.coverDir !== wantDir) {
        const topPage = wantDir === 'next' ? ctrl.currentPage : ctrl.currentPage - 1
        const underPage = wantDir === 'next' ? ctrl.currentPage + 1 : ctrl.currentPage
        const tilt = this.curl.tiltFromTouchY(curY ?? st.startY)
        if (!this.curl.prepareTurn({ topPage, underPage, spreadW, maxTiltDeg: tilt })) {
          st.mode = 'slide'
          this.setTrackImmediate(-ctrl.currentPage * spreadW + dx)
          return
        }
        st.coverDir = wantDir
      } else if (curY != null) {
        this.curl.updateTiltFromTouchY(curY)
      }
      // 1:1 fold tracking with finger displacement (instant sticky response)
      const prog = wantDir === 'next'
        ? Math.max(0, Math.min(1, -dx / spreadW))
        : Math.max(0, Math.min(1, 1 - dx / spreadW))
      this.curl.applyFrame(prog)
      return
    }

    if (st.coverDir !== wantDir) {
      const topPage = wantDir === 'next' ? ctrl.currentPage : ctrl.currentPage - 1
      if (!this.coverLayerEl || !this.coverSheetEl || !this.coverColsEl || !this.coverDimEl || !this.prepareCoverPage(topPage)) {
        st.mode = 'slide'
        this.setTrackImmediate(-ctrl.currentPage * spreadW + dx)
        return
      }
      st.coverDir = wantDir
      this.coverSheetEl.style.transition = 'none'
      this.coverDimEl.style.transition = 'none'
      this.coverLayerEl.classList.add('active')
    }

    if (wantDir === 'next') {
      const clampedDx = Math.max(-spreadW, Math.min(0, dx))
      const prog = Math.min(1, Math.abs(clampedDx) / spreadW)
      this.coverSheetEl.style.transform = `translate3d(${clampedDx}px, 0, 0)`
      this.coverDimEl.style.opacity = String(((1 - prog) * MAX_DIM).toFixed(3))
      this.setTrackImmediate(-(ctrl.currentPage + 1) * spreadW + (1 - prog) * PARALLAX_PX)
    } else {
      const clampedDx = Math.max(0, Math.min(spreadW, dx))
      const prog = Math.min(1, clampedDx / spreadW)
      this.coverSheetEl.style.transform = `translate3d(${-spreadW + clampedDx}px, 0, 0)`
      this.coverDimEl.style.opacity = String((prog * MAX_DIM).toFixed(3))
      this.setTrackImmediate(-ctrl.currentPage * spreadW + prog * PARALLAX_PX)
    }
  }

  endDrag({ dx, dy, dt, cancelled }) {
    const st = this.dragState
    this.dragState = null
    if (!st) return { decision: 'stay' }

    const ctrl = this.ctrl
    const spreadW = st.spreadW
    const decision = cancelled
      ? 'stay'
      : resolveGestureSwipe({ dx, dy, dt, vx: st.vx, spreadWidth: spreadW })

    const canNext = decision === 'next' && ctrl.currentPage < ctrl.totalPages - 1
    const canPrev = decision === 'prev' && ctrl.currentPage > 0
    const finalDecision = canNext ? 'next' : canPrev ? 'prev' : 'stay'

    if (st.mode === 'none') {
      if (finalDecision === 'next') {
        ctrl.currentPage++
        this.setTrackImmediate(-ctrl.currentPage * spreadW)
        ctrl.updatePageIndicator()
      } else if (finalDecision === 'prev') {
        ctrl.currentPage--
        this.setTrackImmediate(-ctrl.currentPage * spreadW)
        ctrl.updatePageIndicator()
      }
      return { decision: finalDecision, hitEdge: decision !== 'stay' && finalDecision === 'stay' ? decision : '' }
    }

    if (st.mode === 'slide' || st.edgeBlocked || !st.coverDir) {
      if (st.mode === 'fade') {
        if (finalDecision === 'next') {
          ctrl.currentPage++
          ctrl.updatePageIndicator()
          this.runFadeTurn(ctrl.currentPage, 'next', spreadW)
          return { decision: 'next', hitEdge: '' }
        }
        if (finalDecision === 'prev') {
          ctrl.currentPage--
          ctrl.updatePageIndicator()
          this.runFadeTurn(ctrl.currentPage, 'prev', spreadW)
          return { decision: 'prev', hitEdge: '' }
        }
        if (ctrl.trackEl) {
          ctrl.trackEl.style.transition = `opacity 160ms ease, transform 200ms ${EASE_OUT}`
          ctrl.trackEl.style.opacity = '1'
          ctrl.trackEl.style.transform = `translate3d(${-ctrl.currentPage * spreadW}px, 0, 0)`
        }
        return { decision: 'stay', hitEdge: decision !== 'stay' ? decision : '' }
      }

      if (finalDecision === 'next') ctrl.currentPage++
      else if (finalDecision === 'prev') ctrl.currentPage--
      if (finalDecision !== 'stay') ctrl.updatePageIndicator()

      const curX = -((finalDecision === 'next' ? ctrl.currentPage - 1 : finalDecision === 'prev' ? ctrl.currentPage + 1 : ctrl.currentPage) * spreadW) + dx * (st.edgeBlocked ? 0.28 : 1)
      const targetX = -ctrl.currentPage * spreadW
      const dur = computeSnapDuration({ remainPx: targetX - curX, spreadWidth: spreadW, velocityPxPerMs: st.vx })
      this.setTrackAnimated(targetX, dur)
      this.activeAnim = { type: 'slide' }
      this.animTimer = setTimeout(() => {
        this.activeAnim = null
        if (ctrl.trackEl) ctrl.trackEl.style.transition = 'none'
      }, dur + 20)
      return { decision: finalDecision, hitEdge: decision !== 'stay' && finalDecision === 'stay' ? decision : '' }
    }

    // Curl drag completion
    if (st.mode === 'curl') {
      const dir = st.coverDir
      const commit = (dir === 'next' && finalDecision === 'next') || (dir === 'prev' && finalDecision === 'prev')
      const curP = this.curl.currentState?.p ?? (dir === 'next' ? 0 : 1)
      const targetP = dir === 'next' ? (commit ? 1 : 0) : (commit ? 0 : 1)
      const remainPx = Math.abs(targetP - curP) * spreadW
      const dur = computeSnapDuration({ remainPx, spreadWidth: spreadW, velocityPxPerMs: st.vx, baseMs: 310 })
      if (commit) {
        ctrl.currentPage += dir === 'next' ? 1 : -1
        ctrl.updatePageIndicator()
      }
      this.activeAnim = { type: 'curl' }
      const velPPerMs = -st.vx / Math.max(240, spreadW)
      this.curl.animate({
        fromP: curP,
        toP: targetP,
        durationMs: dur,
        initialVelocityPPerMs: velPPerMs,
        onComplete: () => {
          this.activeAnim = null
          this.commitTrackAndHideCover(ctrl.currentPage, spreadW)
        },
      })
      return { decision: finalDecision, hitEdge: '' }
    }

    // Cover drag completion
    const dir = st.coverDir
    const commit = (dir === 'next' && finalDecision === 'next') || (dir === 'prev' && finalDecision === 'prev')
    const clampedDx = dir === 'next' ? Math.max(-spreadW, Math.min(0, dx)) : Math.max(0, Math.min(spreadW, dx))
    const remainPx = commit ? (spreadW - Math.abs(clampedDx)) : Math.abs(clampedDx)
    const dur = computeSnapDuration({ remainPx, spreadWidth: spreadW, velocityPxPerMs: st.vx, baseMs: 245 })

    if (commit) {
      ctrl.currentPage += dir === 'next' ? 1 : -1
      ctrl.updatePageIndicator()
    }

    this.coverSheetEl.style.transition = `transform ${dur}ms ${EASE_OUT}`
    this.coverDimEl.style.transition = `opacity ${dur}ms ease-out`
    if (dir === 'next') {
      if (commit) {
        this.coverSheetEl.style.transform = `translate3d(${-spreadW}px, 0, 0)`
        this.coverDimEl.style.opacity = '0'
        this.setTrackAnimated(-ctrl.currentPage * spreadW, dur)
      } else {
        this.coverSheetEl.style.transform = 'translate3d(0px, 0, 0)'
        this.coverDimEl.style.opacity = String(MAX_DIM)
        this.setTrackAnimated(-(ctrl.currentPage + 1) * spreadW + PARALLAX_PX, dur)
      }
    } else {
      if (commit) {
        this.coverSheetEl.style.transform = 'translate3d(0px, 0, 0)'
        this.coverDimEl.style.opacity = String(MAX_DIM)
        this.setTrackAnimated(-(ctrl.currentPage + 1) * spreadW + PARALLAX_PX, dur)
      } else {
        this.coverSheetEl.style.transform = `translate3d(${-spreadW}px, 0, 0)`
        this.coverDimEl.style.opacity = '0'
        this.setTrackAnimated(-ctrl.currentPage * spreadW, dur)
      }
    }

    this.activeAnim = { type: 'cover' }
    this.awaitCoverEnd(dur + 80, () => {
      this.activeAnim = null
      this.commitTrackAndHideCover(ctrl.currentPage, spreadW)
    })

    return { decision: finalDecision, hitEdge: '' }
  }
}

export function bindViewportInteractions(ctrl) {
  const vp = ctrl.viewportEl
  if (!vp) return

  let scrollSelRaf = 0
  vp.addEventListener(
    'scroll',
    () => {
      if (ctrl.settings.pageMode === 'scroll') {
        ctrl.updatePageIndicator()
        ctrl.scheduleSaveProgress()
        if (ctrl.selectionInfo && !scrollSelRaf) {
          scrollSelRaf = requestAnimationFrame(() => {
            scrollSelRaf = 0
            if (ctrl.selectionInfo) ctrl.inspectSelection()
          })
        }
      } else {
        if (vp.scrollLeft !== 0) vp.scrollLeft = 0
        if (vp.scrollTop !== 0) vp.scrollTop = 0
      }
    },
    { passive: true }
  )

  let gesture = null
  let dragRafId = 0
  let pendingDragDx = null
  let pendingDragY = null
  let edgeTurnTimer = null
  let edgeTurnDir = 0
  const clearEdgeTurn = () => {
    if (edgeTurnTimer) { clearTimeout(edgeTurnTimer); edgeTurnTimer = null }
    edgeTurnDir = 0
  }
  const updateEdgeDwellTurn = (x, y) => {
    if (ctrl.settings.pageMode !== 'paginated') { clearEdgeTurn(); return }
    const sel = window.getSelection()
    if (!sel || sel.isCollapsed) { clearEdgeTurn(); return }
    const r = vp.getBoundingClientRect()
    const nearRight = x >= r.right - 34 || (y >= r.bottom - 34 && x >= r.left + r.width * 0.55)
    const nearLeft = x <= r.left + 34 || (y <= r.top + 34 && x <= r.left + r.width * 0.45)
    const want = nearRight && ctrl.currentPage < ctrl.totalPages - 1 ? 1 : (nearLeft && ctrl.currentPage > 0 ? -1 : 0)
    if (!want) { clearEdgeTurn(); return }
    if (want !== edgeTurnDir) {
      clearEdgeTurn()
      edgeTurnDir = want
      edgeTurnTimer = setTimeout(() => {
        const dir = edgeTurnDir
        clearEdgeTurn()
        if (dir) ctrl.extendSelectionToPage?.(dir)
      }, 420)
    }
  }
  const cancelDragRaf = () => {
    if (dragRafId) { cancelAnimationFrame(dragRafId); dragRafId = 0 }
    pendingDragDx = null
    pendingDragY = null
  }
  const flushDragDx = () => {
    dragRafId = 0
    if (pendingDragDx !== null && gesture?.mode === 'swipe') {
      const dx = pendingDragDx
      const py = pendingDragY
      pendingDragDx = null
      pendingDragY = null
      ctrl.turnEngine.updateDrag(dx, py)
    }
  }
  const isInteractive = t => Boolean(t?.closest?.('[data-fn-id],[data-drawer-block],button,a,input,textarea,select'))
  const resetDrag = () => {
    cancelDragRaf()
    if (ctrl.turnEngine.dragState) {
      ctrl.turnEngine.endDrag({ dx: 0, dy: 0, dt: 1, cancelled: true })
    }
    if (ctrl.trackEl) ctrl.trackEl.classList.remove('dragging')
  }
  const startGesture = (x, y, isTouch, pointerType, target) => {
    clearEdgeTurn()
    if (ctrl.activeSheet || ctrl.selectionInfo || isInteractive(target)) return
    const sel = window.getSelection()
    if (sel && !sel.isCollapsed) return
    if (ctrl.settings.tapZoneMode === 'keysOnly' && pointerType === 'pen') return
    // Let desktop mouse drag directly select text inside reading blocks instead of hijacking into a page swipe
    if (!isTouch && pointerType === 'mouse' && target?.closest?.('[data-bookmark-block]')) return
    const spreadW = ctrl.layoutInfo?.spreadWidth || Math.max(240, vp.clientWidth)
    gesture = { mode: 'pending', x, y, originDx: 0, dx: 0, dy: 0, time: Date.now(), isTouch, spreadW }
  }
  const moveGesture = (x, y, ev) => {
    const sel = window.getSelection()
    if (sel && !sel.isCollapsed) {
      if (gesture) { gesture = null; resetDrag() }
      updateEdgeDwellTurn(x, y)
      return
    }
    clearEdgeTurn()
    if (!gesture) return
    const dx = x - gesture.x, dy = y - gesture.y
    gesture.dx = dx; gesture.dy = dy
    if (gesture.mode === 'pending') {
      // Protect long-press from thumb tremor: keep 4px instant drag for quick swipes, raise to 14px after 220ms hold
      const holdMs = Date.now() - gesture.time
      const minMove = holdMs >= 220 ? 14 : 4
      if (Math.abs(dx) < minMove && Math.abs(dy) < minMove) return
      // In paginated mode there is no vertical scroll, so accept natural thumb arcs (up to ~59° diagonal)
      if (ctrl.settings.pageMode === 'paginated' && ctrl.settings.tapZoneMode !== 'keysOnly' && Math.abs(dx) >= Math.abs(dy) * 0.6) {
        gesture.mode = 'swipe'
        // Subtract only the activation deadzone (NOT full dx) so the very first touchmove moves immediately!
        gesture.originDx = Math.sign(dx) * Math.min(minMove, Math.abs(dx) * 0.5)
        if (ctrl.barsVisible) { ctrl.barsVisible = false; ctrl.renderChrome() }
        if (ctrl.trackEl) ctrl.trackEl.classList.add('dragging')
        ctrl.turnEngine.beginDrag(gesture.spreadW, y)
      } else if (Math.abs(dy) >= 14) {
        gesture.mode = 'other'
        return
      } else {
        return
      }
    }
    if (gesture.mode === 'swipe') {
      if (ev?.cancelable) ev.preventDefault()
      pendingDragDx = dx - gesture.originDx
      pendingDragY = y
      if (!dragRafId) {
        // Apply immediately on first move frame, then coalesce 120Hz moves to vsync
        if (ctrl.turnEngine.dragState && !ctrl.turnEngine.dragState.coverDir && ctrl.turnEngine.dragState.lastDx === 0) {
          flushDragDx()
        } else {
          dragRafId = requestAnimationFrame(flushDragDx)
        }
      }
    }
  }
  const endGesture = (x, y, cancelled) => {
    clearEdgeTurn()
    const g = gesture
    const lastPending = pendingDragDx
    const lastPendingY = pendingDragY
    gesture = null
    cancelDragRaf()
    if (!g) return
    const sel = window.getSelection()
    if (sel && !sel.isCollapsed) { resetDrag(); setTimeout(() => ctrl.inspectSelection(), 60); return }
    const rawDx = (x ?? g.x + g.dx) - g.x
    const dx = g.mode === 'swipe' ? (rawDx - g.originDx) : rawDx
    const dy = (y ?? g.y + g.dy) - g.y, dt = Date.now() - g.time
    if (ctrl.trackEl) ctrl.trackEl.classList.remove('dragging')
    if (cancelled || ctrl.settings.pageMode !== 'paginated' || ctrl.settings.tapZoneMode === 'keysOnly') {
      if (g.mode === 'swipe') ctrl.turnEngine.endDrag({ dx, dy, dt, cancelled: true })
      return
    }
    if (g.mode === 'swipe') {
      if (lastPending !== null) ctrl.turnEngine.updateDrag(lastPending, lastPendingY)
      ctrl.lastSwipeAt = Date.now()
      const { decision, hitEdge } = ctrl.turnEngine.endDrag({ dx, dy, dt, cancelled: false })
      if (decision !== 'stay') ctrl.scheduleSaveProgress()
      else if (hitEdge === 'prev') ctrl.onToast('第一页')
      else if (hitEdge === 'next') ctrl.onToast('最后一页')
    } else if (Math.hypot(rawDx, dy) >= 8) {
      ctrl.lastSwipeAt = Date.now()
    }
  }

  vp.addEventListener('touchstart', e => {
    if (e.touches.length !== 1) { gesture = null; clearEdgeTurn(); resetDrag(); return }
    startGesture(e.touches[0].clientX, e.touches[0].clientY, true, 'touch', e.target)
  }, { passive: true })
  vp.addEventListener('touchmove', e => {
    if (e.touches.length === 1) {
      if (gesture?.isTouch) moveGesture(e.touches[0].clientX, e.touches[0].clientY, e)
      else updateEdgeDwellTurn(e.touches[0].clientX, e.touches[0].clientY)
    }
  }, { passive: false })
  vp.addEventListener('touchend', e => {
    clearEdgeTurn()
    if (gesture?.isTouch) { const t = e.changedTouches[0]; endGesture(t?.clientX, t?.clientY, false) }
  }, { passive: true })
  vp.addEventListener('touchcancel', () => {
    clearEdgeTurn()
    if (gesture?.isTouch) endGesture(null, null, true)
  }, { passive: true })

  vp.addEventListener('pointerdown', e => {
    if (e.pointerType === 'touch' || (e.button && e.button !== 0)) return
    startGesture(e.clientX, e.clientY, false, e.pointerType, e.target)
  }, { passive: true })
  vp.addEventListener('pointermove', e => {
    if (gesture && !gesture.isTouch && e.pointerType !== 'touch') moveGesture(e.clientX, e.clientY, e)
  })
  vp.addEventListener('pointerup', e => {
    if (gesture && !gesture.isTouch && e.pointerType !== 'touch') endGesture(e.clientX, e.clientY, false)
  }, { passive: true })
  vp.addEventListener('pointercancel', e => {
    if (gesture && !gesture.isTouch && e.pointerType !== 'touch') endGesture(null, null, true)
  }, { passive: true })

  for (const edgeEl of [ctrl.root.querySelector('[data-role="mini-top"]'), ctrl.root.querySelector('[data-role="mini-bottom"]')]) {
    if (edgeEl) edgeEl.onclick = () => { if (ctrl.selectionInfo) ctrl.clearSelection(); else { ctrl.barsVisible = !ctrl.barsVisible; ctrl.renderChrome() } }
  }
  vp.addEventListener('click', e => {
    if (Date.now() - ctrl.lastSwipeAt < 380) return
    const fnBtn = e.target.closest?.('[data-fn-id]')
    if (fnBtn) {
      e.stopPropagation()
      ctrl.openFootnoteSheet(fnBtn.dataset.fnId, fnBtn.dataset.fnView, fnBtn.dataset.fnBlock)
      return
    }
    const drawerBtn = e.target.closest?.('[data-drawer-block]')
    if (drawerBtn) {
      e.stopPropagation()
      ctrl.openBilingualDrawer(drawerBtn.dataset.drawerBlock)
      return
    }
    const noteBtn = e.target.closest?.('[data-note-bubble]')
    if (noteBtn) { e.stopPropagation(); ctrl.openMarkDetail(noteBtn.dataset.noteBubble); return }
    const markEl = e.target.closest?.('mark[data-mark-ids]')
    if (markEl && (!window.getSelection() || window.getSelection().isCollapsed)) { e.stopPropagation(); ctrl.openMarkDetail(markEl.dataset.markIds); return }
    const sel = window.getSelection()
    if (sel && !sel.isCollapsed) return
    if (ctrl.selectionInfo) {
      ctrl.clearSelection()
      return
    }
    if (Date.now() - ctrl.lastSelectionDismissAt < 320) return
    if (ctrl.barsVisible) {
      ctrl.barsVisible = false
      ctrl.renderChrome()
      return
    }
    const rect = vp.getBoundingClientRect()
    const xRatio = (e.clientX - rect.left) / Math.max(1, rect.width)
    const yRatio = (e.clientY - rect.top) / Math.max(1, rect.height)
    const action = resolveTapZoneAction({
      xRatio,
      yRatio,
      tapZoneMode: ctrl.settings.tapZoneMode || 'ergonomic',
      isPortraitPhone: Boolean(ctrl.layoutInfo?.isPortraitPhone),
    })
    if (action === 'prev') ctrl.prevPage()
    else if (action === 'next') ctrl.nextPage()
    else if (action === 'menu') {
      ctrl.barsVisible = true
      ctrl.renderChrome()
    }
  })
}
