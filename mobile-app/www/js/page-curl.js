// Realistic WeRead-style page-curl renderer ("仿真翻页").
// Uses mathematically exact fold-line geometry with GPU-composited transforms:
// - Stationary underlying page (.wr-pagesTrack)
// - Dynamic soft cast shadow onto the revealed page (.wr-curlUnderShadow)
// - Upright razor-sharp front turning page clipped along the tilted fold crease (.wr-curlFrontMask)
// - Curled paper backside flap with exact crease-aligned mirrored faint ink,
//   3D cylindrical paper specular highlight, and outer-edge cast shadow (.wr-curlFlapMask).

const easeOutCubic = t => 1 - Math.pow(1 - Math.max(0, Math.min(1, t)), 3)

export function computeCurlGeometry({ progress = 0, width = 390, height = 760, maxTiltDeg = -6 } = {}) {
  const p = Math.max(0, Math.min(1, Number(progress) || 0))
  const W = Math.max(240, Number(width) || 390)
  const H = Math.max(240, Number(height) || 760)
  const foldX = W * (1 - p)
  const flapW = Math.max(0, W - foldX)
  // Smooth organic corner tilt: 0 deg at p=0 and p=1 so corners never clip at rest
  const sinP = Math.sin(Math.PI * p)
  const tiltDeg = maxTiltDeg * sinP
  const shadowOpacity = Math.min(1, sinP * 1.15)
  const underShadowW = Math.round(18 + 34 * sinP)
  const flapShadowW = Math.round(10 + 18 * sinP)
  return { p, W, H, foldX, flapW, tiltDeg, shadowOpacity, underShadowW, flapShadowW }
}

export class PageCurlRenderer {
  constructor(engine) {
    this.engine = engine
    this.layerEl = null
    this.underShadowEl = null
    this.frontMaskEl = null
    this.frontInnerEl = null
    this.frontColsEl = null
    this.frontCreaseEl = null
    this.flapMaskEl = null
    this.backInnerEl = null
    this.backColsEl = null
    this.flapShadeEl = null
    this.flapEdgeShadowEl = null
    this.dirty = true
    this.rafId = 0
    this.active = false
    this.currentState = null
  }

  attach(viewportEl) {
    this.layerEl = viewportEl?.querySelector('[data-role="curl-layer"]') || null
    this.underShadowEl = viewportEl?.querySelector('[data-role="curl-under-shadow"]') || null
    this.frontMaskEl = viewportEl?.querySelector('[data-role="curl-front-mask"]') || null
    this.frontInnerEl = viewportEl?.querySelector('[data-role="curl-front-inner"]') || null
    this.frontColsEl = viewportEl?.querySelector('[data-role="curl-front-columns"]') || null
    this.frontCreaseEl = viewportEl?.querySelector('[data-role="curl-front-crease"]') || null
    this.flapMaskEl = viewportEl?.querySelector('[data-role="curl-flap-mask"]') || null
    this.backInnerEl = viewportEl?.querySelector('[data-role="curl-back-inner"]') || null
    this.backColsEl = viewportEl?.querySelector('[data-role="curl-back-columns"]') || null
    this.flapShadeEl = viewportEl?.querySelector('[data-role="curl-flap-shade"]') || null
    this.flapEdgeShadowEl = viewportEl?.querySelector('[data-role="curl-flap-edge-shadow"]') || null
    this.dirty = true
  }

  destroy() {
    this.cancelAnim()
    this.hide()
  }

  cancelAnim() {
    if (this.rafId) {
      cancelAnimationFrame(this.rafId)
      this.rafId = 0
    }
  }

  markDirty() {
    this.dirty = true
  }

  syncImage(ref, url) {
    if (!ref || !url) return
    const sel = `img[data-asset-ref="${CSS.escape(ref)}"]`
    this.frontColsEl?.querySelectorAll(sel).forEach(img => { img.src = url })
    this.backColsEl?.querySelectorAll(sel).forEach(img => { img.src = url })
  }

  syncGeometry() {
    const { layoutInfo } = this.engine.ctrl
    if (!layoutInfo || !this.frontColsEl || !this.backColsEl) return
    const spreadW = layoutInfo.spreadWidth
    const H = layoutInfo.height
    const isTwoCol = layoutInfo.colsPerSpread === 2
    this.frontInnerEl?.classList.toggle('two-col-spread', isTwoCol)
    for (const cols of [this.frontColsEl, this.backColsEl]) {
      cols.style.width = `${spreadW}px`
      cols.style.height = `${H}px`
      cols.style.columnWidth = `${layoutInfo.colWidth}px`
    }
  }

  ensureReady() {
    const { columnsEl } = this.engine.ctrl
    if (!this.layerEl || !this.frontColsEl || !this.backColsEl || !columnsEl) return false
    if (this.dirty) {
      const html = columnsEl.innerHTML
      this.frontColsEl.innerHTML = html
      this.backColsEl.innerHTML = html
      this.dirty = false
    }
    this.syncGeometry()
    return true
  }

  hide() {
    this.active = false
    this.currentState = null
    if (this.layerEl) this.layerEl.classList.remove('active')
  }

  prepareTurn({ topPage, underPage, spreadW, maxTiltDeg = -5.5 }) {
    if (!this.ensureReady()) return false
    const vp = this.engine.ctrl.viewportEl
    const W = spreadW || vp?.clientWidth || 390
    const H = vp?.clientHeight || 760
    const M = Math.ceil(H * 0.45)

    // Position mirrored column tracks to show exact topPage
    const pageOffset = `translate3d(${-topPage * W}px, 0, 0)`
    this.frontColsEl.style.transform = pageOffset
    this.backColsEl.style.transform = pageOffset

    // Size oversized rotation masks once per turn
    const maskW = W + M
    const maskH = H + 2 * M
    this.frontMaskEl.style.width = `${maskW}px`
    this.frontMaskEl.style.height = `${maskH}px`
    this.frontMaskEl.style.transformOrigin = `${maskW}px ${M + H / 2}px`

    this.frontInnerEl.style.width = `${W}px`
    this.frontInnerEl.style.height = `${H}px`

    this.flapMaskEl.style.height = `${maskH}px`
    this.backInnerEl.style.width = `${W}px`
    this.backInnerEl.style.height = `${H}px`

    this.underShadowEl.style.height = `${maskH}px`
    this.underShadowEl.style.transformOrigin = `0px ${M + H / 2}px`

    // Position real underlying track to underPage immediately
    this.engine.setTrackImmediate(-underPage * W)

    this.currentState = { topPage, underPage, W, H, M, maskW, maxTiltDeg, p: 0 }
    this.active = true
    this.layerEl.classList.add('active')
    return true
  }

  applyFrame(progress) {
    const st = this.currentState
    if (!st) return
    const g = computeCurlGeometry({
      progress,
      width: st.W,
      height: st.H,
      maxTiltDeg: st.maxTiltDeg,
    })
    st.p = g.p

    const { W, H, M, maskW } = st
    const { foldX, flapW, tiltDeg, shadowOpacity, underShadowW, flapShadowW } = g

    // 1. Front page mask (right edge locked to foldX, rotated around (foldX, H/2))
    this.frontMaskEl.style.transform = `translate3d(${foldX - maskW}px, ${-M}px, 0) rotate(${tiltDeg.toFixed(3)}deg)`
    // Counter-rotate front inner so front text remains 100% upright & crisp
    this.frontInnerEl.style.transformOrigin = `${foldX.toFixed(2)}px ${(H / 2).toFixed(2)}px`
    this.frontInnerEl.style.transform = `translate3d(${(maskW - foldX).toFixed(2)}px, ${M}px, 0) rotate(${(-tiltDeg).toFixed(3)}deg)`
    if (this.frontCreaseEl) {
      this.frontCreaseEl.style.opacity = shadowOpacity.toFixed(3)
    }

    // 2. Curled backside flap (right edge locked to foldX, extends left by flapW)
    const clampedFlapW = Math.max(0, flapW)
    this.flapMaskEl.style.width = `${clampedFlapW.toFixed(2)}px`
    this.flapMaskEl.style.transformOrigin = `${clampedFlapW.toFixed(2)}px ${M + H / 2}px`
    this.flapMaskEl.style.transform = `translate3d(${(foldX - clampedFlapW).toFixed(2)}px, ${-M}px, 0) rotate(${tiltDeg.toFixed(3)}deg)`
    this.flapMaskEl.style.opacity = clampedFlapW > 1 ? '1' : '0'

    // Exact mathematical reflection of topPage across the fold line
    this.backInnerEl.style.transformOrigin = `${foldX.toFixed(2)}px ${(H / 2).toFixed(2)}px`
    this.backInnerEl.style.transform = `translate3d(${(clampedFlapW - foldX).toFixed(2)}px, ${M}px, 0) scaleX(-1) rotate(${(-tiltDeg).toFixed(3)}deg)`

    if (this.flapShadeEl) {
      this.flapShadeEl.style.opacity = (0.45 + 0.55 * shadowOpacity).toFixed(3)
    }
    if (this.flapEdgeShadowEl) {
      this.flapEdgeShadowEl.style.width = `${flapShadowW}px`
      this.flapEdgeShadowEl.style.left = `${-flapShadowW}px`
      this.flapEdgeShadowEl.style.opacity = (shadowOpacity * 0.9).toFixed(3)
    }

    // 3. Soft drop shadow cast by the curled cylinder onto the revealed underlying page
    this.underShadowEl.style.width = `${underShadowW}px`
    this.underShadowEl.style.transform = `translate3d(${foldX.toFixed(2)}px, ${-M}px, 0) rotate(${tiltDeg.toFixed(3)}deg)`
    this.underShadowEl.style.opacity = shadowOpacity.toFixed(3)
  }

  animate({ fromP, toP, durationMs = 340, onComplete }) {
    this.cancelAnim()
    const start = performance.now()
    const dur = Math.max(120, Number(durationMs) || 340)
    const step = now => {
      const t = Math.min(1, (now - start) / dur)
      const eased = easeOutCubic(t)
      const p = fromP + (toP - fromP) * eased
      this.applyFrame(p)
      if (t < 1) {
        this.rafId = requestAnimationFrame(step)
      } else {
        this.rafId = 0
        onComplete?.()
      }
    }
    this.applyFrame(fromP)
    this.rafId = requestAnimationFrame(step)
  }

  tiltFromTouchY(touchY) {
    const vp = this.engine.ctrl.viewportEl
    if (!vp || touchY == null) return -5.5
    const rect = vp.getBoundingClientRect()
    const yRatio = Math.max(0, Math.min(1, (touchY - rect.top) / Math.max(1, rect.height)))
    // Bottom-right lift (yRatio > 0.5) -> negative tilt (-7.5deg); top-right lift -> positive tilt (+7.5deg)
    return (0.5 - yRatio) * 14
  }
}
