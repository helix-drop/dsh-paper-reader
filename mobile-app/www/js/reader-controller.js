import {
  buildFootnoteIndex, computeViewportLayout, escapeHtml, footnoteDisplayNumbers,
  renderBlockBodyHtml, renderBlockCommentsBubbleHtml, resolveFontStack, resolveFootnote,
} from './reading-core.js'
import { readerApi } from './api.js'
import { offlineDb } from './offline-db.js'
import { nativeBridge } from './native-bridge.js'
import { renderReaderChrome, renderSelectionCapsule } from './reader-menus.js'
import { renderReaderSheet } from './reader-sheets.js'
import { PageTurnEngine, bindViewportInteractions } from './page-turn-engine.js'
import { extendReaderSelectionToPage, inspectReaderSelection } from './selection-engine.js'
import { svgIcon } from './ui-icons.js'

function nowClock() {
  const d = new Date()
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export class ReaderController {
  constructor({ root, taskId, reading, settings, initialBlockId, initialView, initialSearchQuery = '', onExit, onToast, onSettingsChange }) {
    this.root = root
    this.taskId = taskId
    this.reading = reading
    this.settings = settings
    this.onExit = onExit
    this.onToast = onToast
    this.onSettingsChange = onSettingsChange
    this.searchQuery = initialSearchQuery || ''

    const hasTrans = Boolean(
      reading.comparisonAvailable || reading.blocks?.some(b => b.translation) || reading.standaloneView === 'translation'
    )
    if (initialView && ['original', 'translation', 'bilingual'].includes(initialView)) {
      this.viewMode = initialView === 'original' || hasTrans ? initialView : 'original'
    } else {
      this.viewMode = hasTrans ? 'translation' : 'original'
    }

    this.hasTranslation = hasTrans
    this.marks = []
    this.barsVisible = false
    this.typoSubView = 'main'
    this.activeBottomPanel = 'progress' // 'progress' | 'theme' | 'typography'
    this.tocSubTab = 'outline' // 'outline' | 'marks'
    this.activeSheet = null // 'toc' | 'drawer' | 'footnote' | 'noteEditor' | 'correction' | 'pdf'
    this.sheetData = null
    this.selectionInfo = null
    this.currentPage = 0
    this.totalPages = 1
    this.pendingBlockId = initialBlockId || ''
    this.syncBanner = null
    this.pdfState = { page: 1, zoom: 100, loading: false, error: '', imgUrl: '', fallbackPdfUrl: '' }
    this.layoutInfo = null
    this.tocPage = 0
    this.tocTotalPages = 1

    this.viewportEl = null
    this.trackEl = null
    this.columnsEl = null
    this.saveTimer = null
    this.selectionTimer = null
    this.clockTimer = null
    this.resizeTimer = null
    this.destroyed = false
    this.touchStart = null
    this.lastSwipeAt = 0
    this.lastSelectionDismissAt = 0
    this.capsuleHoldUntil = 0
    this._pdfReqEpoch = 0
    this.lastChapterJump = null
    this.turnEngine = new PageTurnEngine(this)
  }

  async mount() {
    await nativeBridge.setImmersive(true)
    await nativeBridge.setSelectionMenuDisabled(true)
    await nativeBridge.configureKeys({
      enabled: true,
      prevKeys: this.settings.prevKeys,
      nextKeys: this.settings.nextKeys,
    })

    this.marks = await offlineDb.getMarks(this.taskId).catch(() => [])
    if (this.destroyed) return
    this.render()
    this.bindGlobalEvents()
    void this.refreshRemoteInBackground()
  }

  async refreshRemoteInBackground() {
    void this.checkRemoteProgress()
    try {
      const remoteMarks = await readerApi.loadMarks(this.settings, this.taskId)
      if (this.destroyed || !Array.isArray(remoteMarks)) return
      if (JSON.stringify(remoteMarks) !== JSON.stringify(this.marks)) {
        this.marks = remoteMarks
        const sel = window.getSelection()
        if (!this.selectionInfo && (!sel || sel.isCollapsed)) {
          this.renderBlocks()
        }
      }
    } catch {}
  }

  destroy() {
    this.destroyed = true
    this._pdfReqEpoch++
    this._revokePdfUrls()
    this.turnEngine?.destroy()
    clearTimeout(this.saveTimer)
    clearTimeout(this.selectionTimer)
    clearTimeout(this.resizeTimer)
    clearInterval(this.clockTimer)
    this.saveProgressNow(true)
    window.removeEventListener('resize', this.onResize)
    window.removeEventListener('reader:safe-insets', this.onResize)
    window.removeEventListener('keydown', this.onKeyDown)
    window.removeEventListener('reader:physical-key', this.onPhysicalKey)
    document.removeEventListener('selectionchange', this.onSelectionChange)
    nativeBridge.setImmersive(false)
    nativeBridge.setSelectionMenuDisabled(false)
    nativeBridge.configureKeys({ enabled: false, prevKeys: [], nextKeys: [] })
  }

  async checkRemoteProgress() {
    if (!this.reading?.documentId) return
    const allLocal = await offlineDb.getAllProgress()
    const local = allLocal[this.reading.documentId]
    if (!this.pendingBlockId && local?.blockId) {
      this.pendingBlockId = local.blockId
      if (local.view && ['original', 'translation', 'bilingual'].includes(local.view)) {
        this.viewMode = local.view
      }
      this.renderBlocks()
    }
    const remote = await readerApi.fetchServerProgress(this.settings, this.reading.documentId)
    if (this.destroyed || !remote?.blockId) return
    if (!local || (remote.updatedAt > (local.updatedAt || 0) && remote.blockId !== local.blockId)) {
      if (!local) {
        this.pendingBlockId = remote.blockId
        if (remote.view && ['original', 'translation', 'bilingual'].includes(remote.view)) {
          this.viewMode = remote.view
        }
        this.renderBlocks()
      } else {
        this.syncBanner = remote
        this.renderChrome()
      }
    }
  }

  activeBlocks() {
    if (this.viewMode === 'original' && this.reading.standaloneView === 'translation' && this.reading.originalBlocks) {
      return this.reading.originalBlocks
    }
    return this.reading.blocks ?? []
  }

  hiddenSet() {
    const list =
      this.viewMode === 'original'
        ? (this.reading.originalOutline?.hiddenBlocks ?? [])
        : (this.reading.hiddenBlocks ?? [])
    return new Set(list)
  }

  visibleBlocks() {
    const hidden = this.hiddenSet()
    return this.activeBlocks().filter(b => !hidden.has(b.id))
  }

  outlineItems() {
    if (this.viewMode === 'original') {
      return this.reading.originalOutline?.outline ?? this.reading.outline ?? []
    }
    return this.reading.outline ?? []
  }

  bindGlobalEvents() {
    this.onResize = () => {
      if (this.activeSheet === 'noteEditor' || this.activeSheet === 'correction') return
      clearTimeout(this.resizeTimer)
      this.resizeTimer = setTimeout(() => { if (!this.destroyed) this.recomputeLayout(true) }, 90)
    }
    this.onKeyDown = e => {
      const isPrev = this.settings.prevKeys.includes(e.key) || this.settings.prevKeys.includes(e.keyCode)
      const isNext = this.settings.nextKeys.includes(e.key) || this.settings.nextKeys.includes(e.keyCode) || e.key === ' '
      if (this.activeSheet) {
        if (e.key === 'Escape') {
          this.closeSheet()
        } else if (this.activeSheet === 'toc' && (isPrev || isNext)) {
          e.preventDefault()
          this.turnTocPage(isPrev ? -1 : 1)
        } else if (this.activeSheet === 'pdf' && (isPrev || isNext)) {
          e.preventDefault()
          const nextP = this.pdfState.page + (isPrev ? -1 : 1)
          if (nextP >= 1) void this.loadPdfPage(nextP)
        }
        return
      }
      if (isPrev) {
        e.preventDefault()
        this.prevPage()
      } else if (isNext) {
        e.preventDefault()
        this.nextPage()
      }
    }
    this.onPhysicalKey = e => {
      const dir = e.detail?.direction
      if (this.activeSheet) {
        if (this.activeSheet === 'toc') this.turnTocPage(dir === 'prev' ? -1 : 1)
        else if (this.activeSheet === 'pdf') {
          const nextP = this.pdfState.page + (dir === 'prev' ? -1 : 1)
          if (nextP >= 1) void this.loadPdfPage(nextP)
        }
        return
      }
      if (dir === 'prev') this.prevPage()
      else if (dir === 'next') this.nextPage()
    }
    this.onSelectionChange = () => {
      clearTimeout(this.selectionTimer)
      this.selectionTimer = setTimeout(() => this.inspectSelection(), 200)
    }
    window.addEventListener('resize', this.onResize)
    window.addEventListener('reader:safe-insets', this.onResize)
    window.addEventListener('keydown', this.onKeyDown)
    window.addEventListener('reader:physical-key', this.onPhysicalKey)
    document.addEventListener('selectionchange', this.onSelectionChange)
    this.clockTimer = setInterval(() => {
      const el = this.root.querySelector('[data-role="clock"]')
      if (el) el.textContent = nowClock()
    }, 30000)
  }

  applyTypographyVars() {
    const s = this.settings
    const r = document.documentElement.style
    const w = Number(s.fontWeight || 450)
    const strokePx = w >= 600 ? '0.62px' : w >= 500 ? '0.42px' : w >= 450 ? '0.26px' : '0.12px'
    const cssWeight = w >= 600 ? 600 : w >= 450 ? 500 : 400
    r.setProperty('--reader-size', `${s.fontSize || 19}px`)
    r.setProperty('--reader-weight', String(cssWeight))
    r.setProperty('--reader-stroke', strokePx)
    r.setProperty('--reader-lh', String(s.lineHeight || 1.85))
    r.setProperty('--reader-ls', `${s.letterSpacing ?? 0.01}em`)
    r.setProperty('--reader-para-gap', `${s.paraSpacing ?? 0.85}em`)
    r.setProperty('--reader-indent', s.textIndent ? '2em' : '0em')
    r.setProperty('--reader-align', s.textAlign || 'justify')
    r.setProperty('--reader-pad-x', `${this.layoutInfo?.horizontalPadding ?? s.marginX}px`)
    r.setProperty('--reader-font', resolveFontStack(s.fontFamily))
    r.setProperty('--reader-dimmer', Math.max(0, Math.min(0.65, (100 - Number(s.brightness ?? 100)) / 100)).toFixed(2))
    if (this.trackEl) this.trackEl.classList.toggle('no-anim', s.pageTransition === 'none' || s.theme === 'eink' || s.deviceMode === 'eink')
  }

  triggerEinkRefresh() {
    const readerEl = this.root.querySelector('[data-role="reader"]')
    if (!readerEl) return
    readerEl.querySelector('.wr-einkFlashOverlay')?.remove()
    const el = document.createElement('div')
    el.className = 'wr-einkFlashOverlay is-black'
    readerEl.appendChild(el)
    setTimeout(() => {
      el.classList.remove('is-black')
      el.classList.add('is-white')
      setTimeout(() => el.remove(), 70)
    }, 65)
  }

  render() {
    if (this.selectionInfo) {
      this.selectionInfo = null
      this.capsuleHoldUntil = 0
    }
    this.applyTypographyVars()
    const isScroll = this.settings.pageMode === 'scroll'
    this.root.innerHTML = `
      <div class="wr-reader" data-role="reader">
        <div class="wr-brightnessDimmer"></div>
        <div class="wr-readerMiniTop" data-role="mini-top">
          <span class="wr-miniLeft" data-role="mini-top-left">${escapeHtml(this.reading.title || '')}</span>
          <span class="wr-miniRight" data-role="mini-top-right">
            <span data-role="spread-chapter" class="wr-spreadChapter"></span>
            <span data-role="view-badge">${this.viewMode === 'bilingual' ? '双语' : this.viewMode === 'original' ? '原文' : '译文'}</span>
          </span>
        </div>
        <div class="wr-readerViewport ${isScroll ? 'scroll-mode' : ''}" data-role="viewport">
          <div class="wr-pagesTrack ${this.settings.pageTransition === 'none' ? 'no-anim' : ''}" data-role="track">
            <div class="${isScroll ? 'wr-scrollFlow' : 'wr-columns'}" data-role="columns"></div>
          </div>
          ${isScroll ? '' : `
            <div class="wr-coverLayer" data-role="cover-layer" aria-hidden="true">
              <div class="wr-coverDim" data-role="cover-dim"></div>
              <div class="wr-coverSheet" data-role="cover-sheet">
                <div class="wr-coverViewport">
                  <div class="wr-columns wr-coverColumns" data-role="cover-columns"></div>
                </div>
                <div class="wr-coverShadow"></div>
              </div>
            </div>
            <div class="wr-curlLayer" data-role="curl-layer" aria-hidden="true">
              <div class="wr-curlFoldFrame" data-role="curl-fold-frame">
                <div class="wr-curlUnderShadow" data-role="curl-under-shadow"></div>
                <div class="wr-curlFrontMask" data-role="curl-front-mask">
                  <div class="wr-curlFrontInner" data-role="curl-front-inner">
                    <div class="wr-coverViewport">
                      <div class="wr-columns wr-coverColumns" data-role="curl-front-columns"></div>
                    </div>
                  </div>
                  <div class="wr-curlFrontCrease" data-role="curl-front-crease"></div>
                </div>
                <div class="wr-curlFlapEdgeShadow" data-role="curl-flap-edge-shadow"></div>
                <div class="wr-curlFlapMask" data-role="curl-flap-mask">
                  <div class="wr-curlFlapSlider" data-role="curl-flap-slider">
                    <div class="wr-curlBackInner" data-role="curl-back-inner">
                      <div class="wr-coverViewport">
                        <div class="wr-columns wr-coverColumns wr-curlBackColumns" data-role="curl-back-columns"></div>
                      </div>
                    </div>
                    <div class="wr-curlFlapShade" data-role="curl-flap-shade"></div>
                  </div>
                </div>
              </div>
            </div>
          `}
        </div>
        <div data-role="page-turn-bar"></div>
        <div class="wr-readerMiniBottom" data-role="mini-bottom">
          <span data-role="page-indicator">1 / 1</span>
          <span data-role="clock">${nowClock()}</span>
        </div>
        <div data-role="chrome"></div>
        <div data-role="capsule"></div>
        <div data-role="sheet"></div>
      </div>
    `

    this.viewportEl = this.root.querySelector('[data-role="viewport"]')
    this.trackEl = this.root.querySelector('[data-role="track"]')
    this.columnsEl = this.root.querySelector('[data-role="columns"]')
    this.turnEngine.attach(this.viewportEl)

    this.bindReaderInteractions()
    this.renderPageTurnBar()
    this.renderBlocks()
    this.renderChrome()
  }

  renderPageTurnBar() {
    const host = this.root.querySelector('[data-role="page-turn-bar"]')
    if (!host) return
    const show = Boolean(this.settings.showPageTurnBar || this.settings.tapZoneMode === 'keysOnly')
    if (!show) {
      host.innerHTML = ''
      return
    }
    const isEink = this.settings.theme === 'eink' || this.settings.deviceMode === 'eink'
    host.innerHTML = `
      <div class="wr-pageTurnBar">
        <button type="button" class="wr-pageTurnBtn wr-ptMajor" data-pt="prev">${svgIcon('back', 16)}<span>上一页</span></button>
        <button type="button" class="wr-pageTurnBtn wr-ptTool" data-pt="toc" title="目录">${svgIcon('toc', 16)}</button>
        <button type="button" class="wr-pageTurnBtn wr-ptTool" data-pt="drawer" title="对照">${svgIcon('compare', 16)}</button>
        ${isEink ? `<button type="button" class="wr-pageTurnBtn wr-ptTool" data-pt="refresh" title="清残影">${svgIcon('einkRefresh', 16)}</button>` : ''}
        <button type="button" class="wr-pageTurnBtn wr-ptTool" data-pt="menu" title="菜单">${svgIcon('menu', 16)}</button>
        <button type="button" class="wr-pageTurnBtn wr-ptMajor" data-pt="next"><span>下一页</span>${svgIcon('next', 16)}</button>
      </div>
    `
    host.querySelector('[data-pt="prev"]').onclick = () => this.prevPage()
    host.querySelector('[data-pt="next"]').onclick = () => this.nextPage()
    host.querySelector('[data-pt="toc"]').onclick = () => {
      this.barsVisible = false
      this.activeSheet = 'toc'
      this.renderChrome()
      this.renderSheet()
    }
    host.querySelector('[data-pt="drawer"]').onclick = () => {
      const id = this.currentTopBlockId() || this.visibleBlocks()[0]?.id
      if (id) this.openBilingualDrawer(id)
    }
    host.querySelector('[data-pt="refresh"]')?.addEventListener('click', () => this.triggerEinkRefresh())
    host.querySelector('[data-pt="menu"]').onclick = () => {
      this.barsVisible = !this.barsVisible
      this.renderChrome()
    }
  }

  computeCurrentLayout() {
    const W = Math.max(240, this.viewportEl?.clientWidth || window.innerWidth || 390)
    const rawH = Math.max(240, this.viewportEl?.clientHeight || window.innerHeight || 844)
    let padY = 0
    if (this.viewportEl && this.settings.pageMode !== 'scroll') {
      const cs = getComputedStyle(this.viewportEl)
      padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
    }
    const H = Math.max(240, Math.floor(rawH - padY))
    return computeViewportLayout({
      width: W,
      height: H,
      columnLayout: this.settings.columnLayout || 'auto',
      bilingualLayout: this.settings.bilingualLayout || 'auto',
      viewMode: this.viewMode,
      marginX: this.settings.marginX,
    })
  }

  renderBlocks() {
    if (!this.columnsEl) return
    this.layoutInfo = this.computeCurrentLayout()
    this.applyTypographyVars()

    const blocks = this.visibleBlocks()
    this._blockOrderMap = new Map(blocks.map((b, i) => [b.id, i]))
    const isTrans = this.viewMode !== 'original'
    const outline = this.outlineItems()
    const noteNumbers = footnoteDisplayNumbers(
      this.activeBlocks(),
      this.reading.kind === 'paper' ? [] : outline,
      isTrans && !this.reading.standaloneView
    )
    const origNoteNumbers =
      this.viewMode === 'bilingual'
        ? footnoteDisplayNumbers(
            this.reading.originalBlocks ?? this.reading.blocks ?? [],
            this.reading.kind === 'paper' ? [] : (this.reading.originalOutline?.outline ?? []),
            false
          )
        : noteNumbers

    const marksByBlock = new Map()
    const activeViewKey = this.viewMode === 'original' ? 'original' : 'translation'
    for (const m of this.marks) {
      if (m.view !== activeViewKey && !(this.viewMode === 'bilingual' && m.view === 'original')) continue
      if (!marksByBlock.has(m.blockId)) marksByBlock.set(m.blockId, [])
      marksByBlock.get(m.blockId).push(m)
    }

    const useParallelBilingual = this.viewMode === 'bilingual' && this.layoutInfo.effectiveBilingual === 'parallel'

    const html = blocks
      .map(b => {
        const mainText = this.viewMode === 'original' ? (b.sourceText ?? b.text) : this.reading.standaloneView === 'translation' ? b.text : (b.translation ?? b.text)
        const origBlockId = b.sourceBlockId || b.id
        const blockMarks = (marksByBlock.get(b.id) ?? []).filter(m => m.view === (this.viewMode === 'original' ? 'original' : 'translation'))
        const commentPool = [...(marksByBlock.get(b.id) ?? []), ...(origBlockId !== b.id ? (marksByBlock.get(origBlockId) ?? []) : [])].filter(m => m.comment)
        const seenCommentIds = new Set()
        const uniqueComments = commentPool.filter(m => { const k = m.id || m.comment; if (seenCommentIds.has(k)) return false; seenCommentIds.add(k); return true })
        const bubble = renderBlockCommentsBubbleHtml(uniqueComments)
        const showSrcRef = Boolean(this.settings.showInlineSourceRef)
        const body = renderBlockBodyHtml(mainText, b, {
          view: this.viewMode === 'original' ? 'original' : 'translation',
          marks: blockMarks, noteNumbers, showDrawerTrigger: showSrcRef && this.viewMode === 'translation' && Boolean(b.sourceText || b.pdfPage), searchQuery: this.searchQuery,
        })
        if (this.viewMode === 'bilingual' && b.sourceText && b.sourceText !== mainText) {
          const srcMarks = (marksByBlock.get(origBlockId) ?? []).filter(m => m.view === 'original')
          const srcHtml = renderBlockBodyHtml(b.sourceText, { ...b, id: origBlockId }, { view: 'original', marks: srcMarks, noteNumbers: origNoteNumbers, showDrawerTrigger: showSrcRef && Boolean(b.pdfPage), searchQuery: this.searchQuery })
          if (useParallelBilingual) {
            return `<div class="wr-block bilingual-parallel" data-block-id="${escapeHtml(b.id)}"><div class="wr-bilingualPrimary" data-bookmark-block="${escapeHtml(b.id)}" data-bookmark-view="translation">${body}${bubble}</div><div class="wr-bilingualSource" data-bookmark-block="${escapeHtml(origBlockId)}" data-bookmark-view="original">${srcHtml}</div></div>`
          }
          const bilingualExtra = `<div class="wr-bilingualSource" data-bookmark-block="${escapeHtml(origBlockId)}" data-bookmark-view="original">${srcHtml}</div>`
          return `<div class="wr-block" data-block-id="${escapeHtml(b.id)}"><div class="wr-bilingualPrimary" data-bookmark-block="${escapeHtml(b.id)}" data-bookmark-view="translation">${body}${bubble}</div>${bilingualExtra}</div>`
        }
        return `<div class="wr-block" data-block-id="${escapeHtml(b.id)}" data-bookmark-block="${escapeHtml(b.id)}" data-bookmark-view="${this.viewMode === 'original' ? 'original' : 'translation'}">${body}${bubble}</div>`
      })
      .join('')

    this.columnsEl.innerHTML = html
    this.turnEngine.markMirrorDirty()
    this.hydrateImages()
    requestAnimationFrame(() => this.recomputeLayout(false))
  }

  hydrateImages() {
    const imgs = this.columnsEl?.querySelectorAll('img[data-asset-ref]') ?? []
    for (const img of imgs) {
      const ref = img.getAttribute('data-asset-ref')
      readerApi
        .loadAssetUrl(this.settings, this.taskId, ref)
        .then(url => {
          if (this.destroyed) return
          img.src = url
          this.turnEngine.syncMirrorImage(ref, url)
          img.onload = () => {
            if (this.destroyed) return
            clearTimeout(this.resizeTimer)
            this.resizeTimer = setTimeout(() => { if (!this.destroyed) this.recomputeLayout(true) }, 60)
          }
        })
        .catch(() => {
          img.alt = `[图片暂不可用: ${ref}]`
        })
    }
  }

  recomputeLayout(preserveCurrent = true) {
    if (!this.viewportEl || !this.columnsEl || !this.trackEl) return

    const prevBilingual = this.layoutInfo?.effectiveBilingual
    const layout = this.computeCurrentLayout()
    this.layoutInfo = layout
    this.applyTypographyVars()

    if (this.viewMode === 'bilingual' && prevBilingual && prevBilingual !== layout.effectiveBilingual) {
      this.pendingBlockId = this.currentTopBlockId()
      this.renderBlocks()
      return
    }

    if (this.settings.pageMode === 'scroll') {
      this.viewportEl.classList.remove('two-col-spread')
      this.trackEl.style.width = ''
      this.columnsEl.style.width = ''
      this.columnsEl.style.height = ''
      this.columnsEl.style.columnWidth = ''
      this.trackEl.style.transform = ''
      if (this.pendingBlockId) {
        const esc = CSS.escape(this.pendingBlockId)
        const target = this.columnsEl.querySelector(`[data-block-id="${esc}"]`) || this.columnsEl.querySelector(`[data-bookmark-block="${esc}"]`)
        if (target) target.scrollIntoView({ block: 'start' })
        this.pendingBlockId = ''
      }
      this.updatePageIndicator()
      return
    }

    const anchorBlock = preserveCurrent && !this.pendingBlockId ? this.currentTopBlockId() : this.pendingBlockId
    const spreadW = layout.spreadWidth
    const H = layout.height

    this.viewportEl.scrollLeft = 0
    this.viewportEl.scrollTop = 0
    this.viewportEl.classList.toggle('two-col-spread', layout.colsPerSpread === 2)
    this.trackEl.style.width = `${spreadW}px`
    this.columnsEl.style.width = `${spreadW}px`
    this.columnsEl.style.height = `${H}px`
    this.columnsEl.style.columnWidth = `${layout.colWidth}px`

    const totalWidth = this.columnsEl.scrollWidth
    this.totalPages = Math.max(1, Math.ceil((totalWidth - 4) / spreadW))

    if (anchorBlock) {
      const esc = CSS.escape(anchorBlock)
      const el = this.columnsEl.querySelector(`[data-block-id="${esc}"]`) || this.columnsEl.querySelector(`[data-bookmark-block="${esc}"]`)
      if (el) {
        const colIdx = Math.max(0, Math.min(this.totalPages - 1, Math.floor((el.offsetLeft + 4) / spreadW)))
        this.currentPage = colIdx
      }
      this.pendingBlockId = ''
    } else {
      this.currentPage = Math.max(0, Math.min(this.totalPages - 1, this.currentPage))
    }

    this.turnEngine.finishPending()
    this.turnEngine.syncMirrorGeometry()
    this.applyPageTransform(spreadW, true)
  }

  applyPageTransform(spreadW = this.layoutInfo?.spreadWidth || this.viewportEl?.clientWidth || 360, instant = false) {
    if (!this.trackEl) return
    if (this.viewportEl && this.settings.pageMode !== 'scroll') {
      this.viewportEl.scrollLeft = 0
      this.viewportEl.scrollTop = 0
    }
    if (instant) {
      this.turnEngine.setTrackImmediate(-this.currentPage * spreadW)
    } else {
      this.trackEl.style.transition = ''
      this.trackEl.style.transform = `translate3d(${-this.currentPage * spreadW}px, 0, 0)`
    }
    this.updatePageIndicator()
  }

  currentTopBlockId() {
    if (!this.columnsEl || !this.viewportEl) return ''
    const children = this.columnsEl.children
    const n = children.length
    if (!n) return ''
    if (this.settings.pageMode === 'scroll') {
      const top = this.viewportEl.getBoundingClientRect().top + 24
      let lo = 0, hi = n - 1, ans = 0
      while (lo <= hi) {
        const mid = (lo + hi) >> 1
        if (children[mid].getBoundingClientRect().bottom > top) { ans = mid; hi = mid - 1 }
        else lo = mid + 1
      }
      return children[ans]?.getAttribute('data-block-id') || ''
    }
    const spreadW = this.layoutInfo?.spreadWidth || Math.max(240, this.viewportEl.clientWidth)
    const minLeft = this.currentPage * spreadW
    const maxLeft = (this.currentPage + 1) * spreadW
    // O(log N) binary search over monotonically ordered multi-column blocks
    let lo = 0, hi = n
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (children[mid].offsetLeft < minLeft - 4) lo = mid + 1
      else hi = mid
    }
    if (lo < n && children[lo].offsetLeft < maxLeft) {
      return children[lo].getAttribute('data-block-id') || ''
    }
    const prevIdx = Math.max(0, lo - 1)
    return children[prevIdx]?.getAttribute('data-block-id') || ''
  }

  currentChapterLabel() {
    const outline = this.outlineItems()
    if (!outline.length) return this.reading.title || ''
    const blockId = this.currentTopBlockId()
    const order = this._blockOrderMap || new Map(this.visibleBlocks().map((b, i) => [b.id, i]))
    const idx = order.get(blockId)
    if (idx === undefined) return outline[0].label
    let active = outline[0].label
    for (const item of outline) {
      const oIdx = order.get(item.id)
      if (oIdx !== undefined && oIdx <= idx) active = item.label
    }
    return active
  }

  updatePageIndicator() {
    const ind = this.root.querySelector('[data-role="page-indicator"]')
    const leftEl = this.root.querySelector('[data-role="mini-top-left"]')
    const spreadChEl = this.root.querySelector('[data-role="spread-chapter"]')
    const badgeEl = this.root.querySelector('[data-role="view-badge"]')
    const isTwoCol = this.settings.pageMode === 'paginated' && this.layoutInfo?.colsPerSpread === 2
    const chapter = this.currentChapterLabel()
    if (leftEl) leftEl.textContent = isTwoCol ? (this.reading.title || chapter) : chapter
    if (spreadChEl) {
      spreadChEl.textContent = isTwoCol && chapter && chapter !== this.reading.title ? chapter : ''
    }
    if (badgeEl) {
      const viewName = this.viewMode === 'bilingual' ? '双语' : this.viewMode === 'original' ? '原文' : '译文'
      badgeEl.textContent = isTwoCol ? `${viewName} · 双栏` : viewName
    }
    if (!ind) return chapter
    if (this.settings.pageMode === 'scroll') {
      const maxScroll = Math.max(1, (this.viewportEl?.scrollHeight ?? 1) - (this.viewportEl?.clientHeight ?? 0))
      const pct = Math.min(100, Math.max(1, Math.round(((this.viewportEl?.scrollTop ?? 0) / maxScroll) * 100)))
      ind.textContent = `${pct}%`
    } else {
      const pct = Math.min(100, Math.max(1, Math.round(((this.currentPage + 1) / this.totalPages) * 100)))
      ind.textContent = isTwoCol
        ? `第 ${this.currentPage * 2 + 1}–${Math.min(this.totalPages * 2, this.currentPage * 2 + 2)} 面 · ${pct}%`
        : `${this.currentPage + 1} / ${this.totalPages} · ${pct}%`
    }
    return chapter
  }

  prevPage() {
    if (this.selectionInfo) this.clearSelection()
    this.lastChapterJump = null
    if (this.settings.pageMode === 'scroll') {
      const delta = Math.round((this.viewportEl?.clientHeight || 500) * 0.85)
      if (this.settings.theme === 'eink' || this.settings.deviceMode === 'eink') {
        if (this.viewportEl) this.viewportEl.scrollTop -= delta
      } else {
        this.viewportEl?.scrollBy({ top: -delta, behavior: 'smooth' })
      }
      return
    }
    if (this.currentPage > 0) {
      this.turnEngine.turnToPage(this.currentPage - 1, 'prev')
      this.scheduleSaveProgress()
    } else {
      this.turnEngine.edgeBounce('prev')
      this.onToast('第一页')
    }
  }

  nextPage() {
    if (this.selectionInfo) this.clearSelection()
    this.lastChapterJump = null
    if (this.settings.pageMode === 'scroll') {
      const delta = Math.round((this.viewportEl?.clientHeight || 500) * 0.85)
      if (this.settings.theme === 'eink' || this.settings.deviceMode === 'eink') {
        if (this.viewportEl) this.viewportEl.scrollTop += delta
      } else {
        this.viewportEl?.scrollBy({ top: delta, behavior: 'smooth' })
      }
      return
    }
    if (this.currentPage < this.totalPages - 1) {
      this.turnEngine.turnToPage(this.currentPage + 1, 'next')
      this.scheduleSaveProgress()
    } else {
      this.turnEngine.edgeBounce('next')
      this.onToast('最后一页')
    }
  }

  jumpToBlock(blockId, viewMode, opts = {}) {
    if (this.selectionInfo) this.clearSelection()
    if (!opts.fromChapter) this.lastChapterJump = null
    if (viewMode && viewMode !== this.viewMode && (viewMode === 'original' || this.hasTranslation)) {
      this.viewMode = viewMode
      const mapped = this.activeBlocks().find(b => b.id === blockId || b.sourceBlockId === blockId)
      this.pendingBlockId = mapped?.id || blockId
      this.render()
      return
    }
    const mapped = this.activeBlocks().find(b => b.id === blockId || b.sourceBlockId === blockId)
    this.pendingBlockId = mapped?.id || blockId
    this.recomputeLayout(false)
    this.scheduleSaveProgress()
  }

  jumpToSearchMatch(blockId, viewMode) {
    if (this.selectionInfo) this.clearSelection()
    if (viewMode && viewMode !== this.viewMode && (viewMode === 'original' || this.hasTranslation)) {
      this.jumpToBlock(blockId, viewMode)
      return
    }
    const mapped = this.activeBlocks().find(b => b.id === blockId || b.sourceBlockId === blockId)
    this.pendingBlockId = mapped?.id || blockId
    this.renderBlocks()
    this.scheduleSaveProgress()
  }

  stepChapter(delta) {
    const items = this.outlineItems()
    if (!items.length) return this.onToast('本文档无章节目录')
    const blocks = this.visibleBlocks()
    const order = new Map(blocks.map((b, i) => [b.id, i]))
    const top = items.filter(it => (it.level || 1) <= 1 && order.has(it.id))
    const targets = top.length > 1 ? top : items.filter(it => order.has(it.id))
    if (!targets.length) return this.onToast('本文档无有效章节节点')

    let pos = -1
    if (this.lastChapterJump?.viewMode === this.viewMode) {
      pos = targets.findIndex(it => it.id === this.lastChapterJump.id)
    }
    if (pos < 0) {
      const curIdx = order.get(this.currentTopBlockId()) ?? 0
      for (let i = 0; i < targets.length; i++) {
        if ((order.get(targets[i].id) ?? 0) <= curIdx) pos = i
      }
    }
    const nextPos = delta < 0 ? pos - 1 : pos + 1
    if (nextPos < 0) return this.onToast('已在第一章')
    if (nextPos >= targets.length) return this.onToast('已是最后一章')
    const target = targets[nextPos]
    this.lastChapterJump = { id: target.id, viewMode: this.viewMode }
    this.jumpToBlock(target.id, undefined, { fromChapter: true })
    this.onToast(`已跳转：${target.label}`)
  }

  prevChapter() {
    this.stepChapter(-1)
  }

  nextChapter() {
    this.stepChapter(1)
  }

  scheduleSaveProgress() {
    clearTimeout(this.saveTimer)
    this.saveTimer = setTimeout(() => this.saveProgressNow(false), 900)
  }

  saveProgressNow(immediate = false) {
    if (!this.reading?.documentId) return
    const blockId = this.currentTopBlockId()
    if (!blockId) return
    let percent = 1
    let page = this.currentPage + 1
    let totalPages = this.totalPages
    if (this.settings.pageMode === 'scroll' && this.viewportEl) {
      const maxScroll = Math.max(1, this.viewportEl.scrollHeight - this.viewportEl.clientHeight)
      percent = Math.min(100, Math.max(1, Math.round((this.viewportEl.scrollTop / maxScroll) * 100)))
      page = 1
      totalPages = 1
    } else {
      percent = Math.min(100, Math.max(1, Math.round(((this.currentPage + 1) / Math.max(1, this.totalPages)) * 100)))
    }
    const entry = {
      documentId: this.reading.documentId,
      taskId: this.taskId,
      blockId,
      view: this.viewMode,
      version: this.reading.version,
      page,
      totalPages,
      percent,
      title: this.reading.title,
      deviceId: this.settings.deviceId,
      deviceName: this.settings.deviceName,
      updatedAt: Date.now(),
    }
    void readerApi.saveProgress(this.settings, entry)
  }

  bindReaderInteractions() {
    bindViewportInteractions(this)
  }

  flashTapZoneHint() {
    const readerEl = this.root.querySelector('[data-role="reader"]')
    if (!readerEl) return
    readerEl.querySelector('.wr-tapHintOverlay')?.remove()
    const mode = this.settings.tapZoneMode || 'ergonomic'
    const el = document.createElement('div')
    el.className = 'wr-tapHintOverlay'
    const isKeys = mode === 'keysOnly'
    el.innerHTML = `<div class="wr-tapHintCol">${isKeys ? '禁用' : '上一页'}</div><div class="wr-tapHintCol mid">菜单</div><div class="wr-tapHintCol">${isKeys ? '禁用' : '下一页'}</div>`
    readerEl.appendChild(el)
    setTimeout(() => el.remove(), 900)
  }

  holdSelectionCapsule(ms = 900) {
    this.capsuleHoldUntil = Date.now() + ms
    clearTimeout(this.selectionTimer)
  }

  inspectSelection() {
    return inspectReaderSelection(this)
  }

  extendSelectionToPage(delta) {
    return extendReaderSelectionToPage(this, delta)
  }

  clearSelection() {
    this.capsuleHoldUntil = 0
    this.selectionInfo = null
    this.lastSelectionDismissAt = Date.now()
    try {
      window.getSelection()?.removeAllRanges()
    } catch {}
    this.renderCapsule()
  }

  renderCapsule() {
    renderSelectionCapsule(this, this.root.querySelector('[data-role="capsule"]'))
  }

  renderChrome() {
    renderReaderChrome(this, this.root.querySelector('[data-role="chrome"]'))
  }

  turnTocPage(delta) {
    if (this.activeSheet !== 'toc') return
    const next = Math.max(0, Math.min(this.tocTotalPages - 1, this.tocPage + delta))
    if (next !== this.tocPage) {
      this.tocPage = next
      this.renderSheet()
    }
  }

  openBilingualDrawer(blockId) {
    if (this.selectionInfo) this.clearSelection()
    const block = this.activeBlocks().find(b => b.id === blockId || b.sourceBlockId === blockId)
    if (!block) return
    this.activeSheet = 'drawer'
    this.sheetData = { block }
    this.renderSheet()
  }

  openFootnoteSheet(fnId, view, originBlockId) {
    if (this.selectionInfo) this.clearSelection()
    const isTrans = view === 'translation' && !this.reading.standaloneView
    const blocks = isTrans ? this.reading.blocks : (this.reading.originalBlocks ?? this.reading.blocks)
    const idx = buildFootnoteIndex(blocks, isTrans)
    const entry = resolveFootnote(idx, fnId)

    const altBlocks = isTrans ? (this.reading.originalBlocks ?? this.reading.blocks) : this.reading.blocks
    const altIdx = buildFootnoteIndex(altBlocks, !isTrans && !this.reading.standaloneView)
    const altEntry = this.hasTranslation ? resolveFootnote(altIdx, fnId) : null

    const allIds = [...idx.entries.keys()]
    const fnPos = allIds.indexOf(entry?.id || fnId)
    this.activeSheet = 'footnote'
    this.sheetData = { fnId, entry, altEntry, showAlt: false, view, originBlockId, allIds, fnPos }
    this.renderSheet()
  }

  openCorrectionSheet(blockId, view) {
    if (this.selectionInfo) this.clearSelection()
    const block = this.activeBlocks().find(b => b.id === blockId || b.sourceBlockId === blockId)
    if (!block) return
    const raw =
      view === 'original'
        ? (block.sourceText ?? block.text)
        : this.reading.standaloneView === 'translation'
        ? block.text
        : (block.translation ?? block.text)
    this.activeSheet = 'correction'
    this.sheetData = { block, view, raw }
    this.renderSheet()
  }

  _revokePdfUrls() {
    if (this.pdfState?.imgUrl?.startsWith('blob:')) {
      try { URL.revokeObjectURL(this.pdfState.imgUrl) } catch {}
      this.pdfState.imgUrl = ''
    }
    if (this.pdfState?.fallbackPdfUrl?.startsWith('blob:')) {
      try { URL.revokeObjectURL(this.pdfState.fallbackPdfUrl) } catch {}
      this.pdfState.fallbackPdfUrl = ''
    }
  }

  async openPdfViewer(page = 1) {
    if (this.selectionInfo) this.clearSelection()
    this._revokePdfUrls()
    this.activeSheet = 'pdf'
    this.pdfState = {
      page: Math.max(1, Number(page) || 1),
      zoom: 100,
      loading: true,
      error: '',
      imgUrl: '',
      fallbackPdfUrl: '',
    }
    this.renderSheet()
    await this.loadPdfPage(this.pdfState.page)
  }

  async loadPdfPage(page) {
    const epoch = ++this._pdfReqEpoch
    this._revokePdfUrls()
    this.pdfState.page = Math.max(1, Number(page) || 1)
    this.pdfState.loading = true
    this.pdfState.error = ''
    this.renderSheet()
    try {
      const res = await readerApi.loadPdfPageImageUrl(
        this.settings,
        this.taskId,
        this.pdfState.page,
        this.settings.theme === 'eink' ? 200 : 180
      )
      if (this.destroyed || this.activeSheet !== 'pdf' || epoch !== this._pdfReqEpoch) {
        if (res?.url?.startsWith('blob:')) { try { URL.revokeObjectURL(res.url) } catch {} }
        return
      }
      if (res.fallback === 'pdf') {
        const pdfUrl = await readerApi.downloadFullPdf(this.settings, this.taskId)
        if (this.destroyed || this.activeSheet !== 'pdf' || epoch !== this._pdfReqEpoch) {
          if (pdfUrl?.startsWith('blob:')) { try { URL.revokeObjectURL(pdfUrl) } catch {} }
          return
        }
        this.pdfState.fallbackPdfUrl = pdfUrl
        this.pdfState.loading = false
      } else {
        this.pdfState.imgUrl = res.url
        this.pdfState.loading = false
      }
    } catch (err) {
      if (epoch !== this._pdfReqEpoch) return
      this.pdfState.loading = false
      this.pdfState.error = err.message || '加载 PDF 页面失败'
    }
    this.renderSheet()
  }

  openSearchSheet() { if (this.selectionInfo) this.clearSelection(); this.activeSheet = 'search'; this.renderSheet() }
  openMarkDetail(ids) { if (this.selectionInfo) this.clearSelection(); this.activeSheet = 'markDetail'; this.sheetData = { ids }; this.renderSheet() }
  closeSheet() {
    if (this.activeSheet === 'pdf') {
      this._pdfReqEpoch++
      this._revokePdfUrls()
    }
    if (this.activeSheet === 'toc') this.tocSearch = ''
    this.activeSheet = null
    this.sheetData = null
    this.renderSheet()
  }

  handleBack() {
    if (this.activeSheet) { this.closeSheet(); return true }
    if (this.selectionInfo) { this.clearSelection(); return true }
    if (this.barsVisible) { this.barsVisible = false; this.renderChrome(); return true }
    void this.onExit()
    return true
  }

  renderSheet() {
    if (this.activeSheet && this.selectionInfo) this.clearSelection()
    const editingText = this.activeSheet === 'noteEditor' || this.activeSheet === 'correction' || this.activeSheet === 'search' || this.activeSheet === 'markDetail'
    void nativeBridge.setSelectionMenuDisabled(!editingText)
    renderReaderSheet(this, this.root.querySelector('[data-role="sheet"]'))
  }
}
