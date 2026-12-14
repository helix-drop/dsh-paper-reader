import {
  HIGHLIGHT_COLORS,
  HIGHLIGHT_STYLES,
  WEREAD_FONTS,
  WEREAD_SPACING_PRESETS,
  WEREAD_THEMES,
  escapeHtml,
  plainText,
  renderTapZonePreviewHtml,
  sliceSelectionMarks,
} from './reading-core.js'
import { readerApi } from './api.js'
import { offlineDb } from './offline-db.js'
import { svgIcon } from './ui-icons.js'

function positionCapsule(capEl, anchorRect) {
  if (!capEl || !anchorRect) return
  const margin = 8
  const gap = 12
  const winW = window.innerWidth || 390
  const winH = window.innerHeight || 844
  const capW = Math.min(capEl.offsetWidth || 320, Math.max(120, winW - margin * 2))
  const capH = capEl.offsetHeight || 72
  const anchorCenterX = (anchorRect.left + anchorRect.right) / 2
  const maxLeft = Math.max(margin, winW - capW - margin)
  const left = Math.round(Math.max(margin, Math.min(anchorCenterX - capW / 2, maxLeft)))

  const aboveTop = anchorRect.top - capH - gap
  const belowTop = anchorRect.bottom + gap
  const fitsAbove = aboveTop >= margin
  const fitsBelow = belowTop + capH <= winH - margin
  const maxTop = Math.max(margin, winH - capH - margin)
  let top
  if (fitsAbove) {
    top = aboveTop
  } else if (fitsBelow) {
    top = belowTop
  } else {
    const spaceAbove = anchorRect.top - margin
    const spaceBelow = winH - margin - anchorRect.bottom
    top = spaceBelow >= spaceAbove ? Math.min(belowTop, maxTop) : Math.max(margin, aboveTop)
  }
  capEl.style.left = `${left}px`
  capEl.style.top = `${Math.round(Math.max(margin, Math.min(top, maxTop)))}px`
}

export function renderSelectionCapsule(ctrl, host) {
  if (!host) return
  if (!ctrl.selectionInfo) {
    host.innerHTML = ''
    return
  }
  const selNorm = plainText(ctrl.selectionInfo.exact)
  const existing = ctrl.marks.filter(
    m =>
      m.view === ctrl.selectionInfo.view &&
      plainText(m.exact || m.quote) === selNorm &&
      (m.blockId === ctrl.selectionInfo.startBlockId || m.blockId === ctrl.selectionInfo.endBlockId)
  )
  const existingIds = new Set(existing.map(m => m.id).filter(Boolean))
  const hasHighlight = existing.length > 0
  const activeColor = existing[0]?.color || ctrl.settings.highlightColor || 'gold'
  const showPrevPageExtend = Boolean(ctrl.selectionInfo.canExtendPrevPage)
  const showNextPageExtend = Boolean(ctrl.selectionInfo.canExtendNextPage)

  host.innerHTML = `
    <div class="wr-selectionCapsule wr-capsuleStack" style="left:8px;top:8px;">
      <div class="wr-capRow">
        ${showPrevPageExtend ? '<button type="button" class="wr-capsuleBtn" data-cap="extend-prev">←跨页</button>' : ''}
        ${hasHighlight ? '<button type="button" class="wr-capsuleBtn" data-cap="remove">取消</button>' : ''}
        ${HIGHLIGHT_STYLES.map(st => `<button type="button" class="wr-capsuleBtn" data-cap-style="${st.id}">${st.label}</button>`).join('')}
        <button type="button" class="wr-capsuleBtn" data-cap="note">想法</button>
        <button type="button" class="wr-capsuleBtn" data-cap="original">原文</button>
        <button type="button" class="wr-capsuleBtn" data-cap="correct">纠错</button>
        <button type="button" class="wr-capsuleBtn" data-cap="copy">复制</button>
        ${showNextPageExtend ? '<button type="button" class="wr-capsuleBtn" data-cap="extend-next">跨页→</button>' : ''}
      </div>
      <div class="wr-capColors">
        ${HIGHLIGHT_COLORS.map(c => `<button type="button" class="wr-capDot ${activeColor === c.id ? 'active' : ''}" data-cap-color="${c.id}" style="background:${c.hex};" title="${c.label}"></button>`).join('')}
      </div>
    </div>
  `

  const capEl = host.querySelector('.wr-selectionCapsule')
  if (capEl) {
    positionCapsule(capEl, ctrl.selectionInfo.anchorRect || {
      left: ctrl.selectionInfo.left,
      right: ctrl.selectionInfo.left + 80,
      top: ctrl.selectionInfo.top,
      bottom: ctrl.selectionInfo.top + 24,
    })
    // Prevent slow press / WebView pointerdown from collapsing selection and destroying capsule before click fires
    const keepSelection = e => {
      ctrl.holdSelectionCapsule?.()
      if (e.cancelable) e.preventDefault()
      e.stopPropagation()
    }
    capEl.addEventListener('mousedown', keepSelection)
    capEl.addEventListener('pointerdown', e => {
      ctrl.holdSelectionCapsule?.()
      e.stopPropagation()
    })
    capEl.addEventListener('touchstart', e => {
      ctrl.holdSelectionCapsule?.()
      e.stopPropagation()
    }, { passive: true })
  }

  const applyHighlight = async (style, color) => {
    const sel = ctrl.selectionInfo
    if (!sel) return
    ctrl.settings = await ctrl.onSettingsChange({ highlightStyle: style, highlightColor: color })
    const primary = existing[0]
    try {
      if (primary?.id) {
        await readerApi.postBookmarkAction(ctrl.settings, { updateBookmark: { id: primary.id, style, color } })
        for (const m of ctrl.marks) {
          if (m.id === primary.id) {
            m.style = style
            m.color = color
          }
        }
      } else {
        const created = await readerApi.postBookmarkAction(ctrl.settings, {
          source: { kind: 'task', id: ctrl.taskId },
          selection: sel,
          highlightOnly: true,
          style,
          color,
        })
        const markId = created?.id || 'local-' + Date.now()
        const slices = sliceSelectionMarks(ctrl.visibleBlocks(), sel, {
          id: markId,
          kind: 'highlight',
          style,
          color,
          standaloneView: ctrl.reading?.standaloneView || '',
        })
        ctrl.marks.push(...slices)
      }
      await offlineDb.saveMarks(ctrl.taskId, ctrl.marks)
      ctrl.clearSelection()
      ctrl.renderBlocks()
      ctrl.onToast('已划线')
    } catch (err) {
      ctrl.onToast(err?.message || '划线失败，请重新选择')
    }
  }

  host.querySelector('[data-cap="extend-prev"]')?.addEventListener('click', () => {
    ctrl.extendSelectionToPage?.(-1)
  })
  host.querySelector('[data-cap="extend-next"]')?.addEventListener('click', () => {
    ctrl.extendSelectionToPage?.(1)
  })

  host.querySelector('[data-cap="remove"]')?.addEventListener('click', async () => {
    try {
      const seen = new Set()
      for (const m of existing) {
        if (!m.id || seen.has(m.id)) continue
        seen.add(m.id)
        try {
          await readerApi.postBookmarkAction(
            ctrl.settings,
            m.kind === 'bookmark' ? { muteHighlight: m.id } : { removeHighlight: m.id }
          )
        } catch (err) {
          if (err?.status !== 404) throw err
        }
      }
      ctrl.marks = ctrl.marks.filter(m => !existingIds.has(m.id))
      await offlineDb.saveMarks(ctrl.taskId, ctrl.marks)
      ctrl.clearSelection()
      ctrl.renderBlocks()
      ctrl.onToast('已取消')
    } catch (err) {
      ctrl.onToast(err?.message || '取消划线失败')
    }
  })

  host.querySelectorAll('[data-cap-style]').forEach(btn => {
    btn.onclick = () => applyHighlight(btn.dataset.capStyle, activeColor)
  })
  host.querySelectorAll('[data-cap-color]').forEach(btn => {
    btn.onclick = async () => {
      const nextColor = btn.dataset.capColor
      const style = existing[0]?.style || ctrl.settings.highlightStyle || 'highlight'
      await applyHighlight(style, nextColor)
    }
  })
  host.querySelector('[data-cap="note"]').onclick = () => {
    const sel = ctrl.selectionInfo
    ctrl.activeSheet = 'noteEditor'
    ctrl.sheetData = { selection: sel }
    ctrl.clearSelection()
    ctrl.renderSheet()
  }
  host.querySelector('[data-cap="original"]').onclick = () => {
    const id = ctrl.selectionInfo?.startBlockId
    ctrl.clearSelection()
    if (id) ctrl.openBilingualDrawer(id)
  }
  host.querySelector('[data-cap="correct"]').onclick = () => {
    const sel = ctrl.selectionInfo
    ctrl.clearSelection()
    if (sel) ctrl.openCorrectionSheet(sel.startBlockId, sel.view)
  }
  host.querySelector('[data-cap="copy"]').onclick = async () => {
    const text = ctrl.selectionInfo?.exact || ''
    let copied = false
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
        copied = true
      }
    } catch {}
    if (!copied && text) {
      try {
        const ta = document.createElement('textarea')
        ta.value = text
        ta.setAttribute('readonly', '')
        ta.style.cssText = 'position:fixed;top:-9999px;left:-9999px;opacity:0;'
        document.body.appendChild(ta)
        ta.select()
        copied = document.execCommand('copy')
        ta.remove()
      } catch {}
    }
    if (copied) ctrl.onToast('已复制')
    ctrl.clearSelection()
  }
}

const pillPercent = (val, min, max) => Math.max(0, Math.min(100, ((Number(val) - min) / (max - min)) * 100)).toFixed(1)

const renderPillSliderHtml = ({ typo, left, center, right, min, max, step, val }) => {
  const pct = pillPercent(val, min, max)
  return `
    <div class="wr-pillSlider" data-pill-for="${typo}">
      <span class="wr-pillEdge wr-pillEdgeL">${left}</span>
      <div class="wr-pillInner">
        <div class="wr-pillThumb" data-thumb-for="${typo}" style="left:${pct}%;transform:translate(-${pct}%,-50%);">${center}</div>
      </div>
      <span class="wr-pillEdge wr-pillEdgeR">${right}</span>
      <input type="range" class="wr-pillRange" min="${min}" max="${max}" step="${step}" value="${val}" data-typo="${typo}" data-min="${min}" data-max="${max}" />
    </div>
  `
}

function bindBanner(ctrl, host) {
  const dismiss = host.querySelector('[data-banner="dismiss"]')
  const jump = host.querySelector('[data-banner="jump"]')
  if (dismiss) {
    dismiss.onclick = () => {
      ctrl.syncBanner = null
      ctrl.renderChrome()
    }
  }
  if (jump) {
    jump.onclick = () => {
      const target = ctrl.syncBanner
      ctrl.syncBanner = null
      if (target?.blockId) ctrl.jumpToBlock(target.blockId, target.view)
      else ctrl.renderChrome()
    }
  }
}

const TURN_LABELS = {
  curl: '仿真',
  cover: '覆盖',
  slide: '平移',
  fade: '淡入',
  none: '瞬切',
  scroll: '滚动',
}

export function renderReaderChrome(ctrl, host) {
  if (!host) return
  const isEink = ctrl.settings.theme === 'eink' || ctrl.settings.deviceMode === 'eink'
  const bannerHtml = ctrl.syncBanner
    ? `
      <div class="wr-syncBanner">
        <span>${escapeHtml(ctrl.syncBanner.deviceName || '其他设备')} · ${ctrl.syncBanner.percent || 1}%</span>
        <div class="wr-fxRow6" style="display:flex;flex-shrink:0;">
          <button type="button" class="wr-btnGhost" data-banner="dismiss" style="padding:4px 8px;font-size:12px;">忽略</button>
          <button type="button" class="wr-btnPrimary" data-banner="jump" style="padding:4px 10px;font-size:12px;">跳转</button>
        </div>
      </div>
    `
    : ''

  if (!ctrl.barsVisible) {
    ctrl.typoSubView = 'main'
    const existingLayer = host.querySelector('.wr-chromeLayer')
    if (existingLayer && !isEink && existingLayer.classList.contains('is-open')) {
      existingLayer.classList.remove('is-open')
      clearTimeout(ctrl._chromeHideTimer)
      ctrl._chromeHideTimer = setTimeout(() => {
        if (!ctrl.barsVisible) {
          host.innerHTML = bannerHtml
          bindBanner(ctrl, host)
        }
      }, 210)
      return
    }
    host.innerHTML = bannerHtml
    bindBanner(ctrl, host)
    return
  }

  clearTimeout(ctrl._chromeHideTimer)
  const wasOpen = Boolean(host.querySelector('.wr-chromeLayer.is-open'))

  const viewSegs = ctrl.hasTranslation
    ? `
      <div class="wr-segGroup wr-segPill">
        <button type="button" class="wr-segBtn ${ctrl.viewMode === 'translation' ? 'active' : ''}" data-view="translation">译文</button>
        <button type="button" class="wr-segBtn ${ctrl.viewMode === 'bilingual' ? 'active' : ''}" data-view="bilingual">双语</button>
        <button type="button" class="wr-segBtn ${ctrl.viewMode === 'original' ? 'active' : ''}" data-view="original">原文</button>
      </div>
    `
    : `<span class="wr-overlayTitle">${escapeHtml(ctrl.reading.title || '')}</span>`

  const s = ctrl.settings
  const panel = ctrl.activeBottomPanel || 'progress'
  const colMode = s.columnLayout || 'auto'
  const biMode = s.bilingualLayout || 'auto'
  const tapMode = s.tapZoneMode || 'ergonomic'
  const activeTurn = s.pageMode === 'scroll' ? 'scroll' : (isEink ? 'none' : (s.pageTransition || 'curl'))

  let panelHtml = ''
  if (panel === 'progress') {
    const pct =
      s.pageMode === 'scroll'
        ? Math.min(
            100,
            Math.max(
              1,
              Math.round(
                ((ctrl.viewportEl?.scrollTop ?? 0) /
                  Math.max(1, (ctrl.viewportEl?.scrollHeight ?? 1) - (ctrl.viewportEl?.clientHeight ?? 0))) *
                  100
              )
            )
          )
        : Math.min(100, Math.max(1, Math.round(((ctrl.currentPage + 1) / Math.max(1, ctrl.totalPages)) * 100)))
    panelHtml = `
      <div class="wr-dockPanel wr-dockCompact">
        <div class="wr-scrubHead" data-role="scrub-label">
          <span class="wr-scrubChap">${escapeHtml(ctrl.currentChapterLabel())}</span>
          <span class="wr-scrubMeta">${s.pageMode === 'scroll' ? `${pct}%` : `${ctrl.currentPage + 1} / ${ctrl.totalPages} · ${pct}%`}</span>
        </div>
        <div class="wr-barRow">
          <button type="button" class="wr-btnGhost wr-chapStepBtn" data-act="prev-chapter">上一章</button>
          ${
            s.pageMode === 'paginated'
              ? `<input type="range" class="wr-cleanRange" min="1" max="${ctrl.totalPages}" value="${ctrl.currentPage + 1}" data-act="scrub" style="flex:1;" />`
              : `<div style="flex:1;height:4px;border-radius:99px;background:var(--surface-alt);overflow:hidden;"><div style="width:${pct}%;height:100%;background:var(--accent);"></div></div>`
          }
          <button type="button" class="wr-btnGhost wr-chapStepBtn" data-act="next-chapter">下一章</button>
        </div>
      </div>
    `
  } else if (panel === 'theme') {
    const isDark = s.theme === 'dark' || s.theme === 'night'
    panelHtml = `
      <div class="wr-dockPanel wr-dockCompact">
        ${isEink ? '' : `
          <div class="wr-barRow">
            <span class="wr-mutedIcon">${svgIcon('sunLow', 16)}</span>
            <input type="range" class="wr-cleanRange" min="35" max="100" step="1" value="${s.brightness ?? 100}" data-typo="brightness" style="flex:1;" />
            <span class="wr-mutedIcon">${svgIcon('theme', 17)}</span>
            <button type="button" class="wr-actionChip ${isDark ? 'active' : ''}" data-act="toggle-dark">
              ${svgIcon(isDark ? 'theme' : 'moon', 14)}<span>${isDark ? '日间' : '夜间'}</span>
            </button>
          </div>
        `}
        <div class="wr-swatchScroll">
          ${WEREAD_THEMES.map(
            t => `
            <button type="button" class="wr-swatchItem ${s.theme === t.id ? 'active' : ''}" data-theme-pick="${t.id}">
              <span class="wr-swatchCircle" style="background:${t.swatch};color:${t.fg};border-color:${s.theme === t.id ? 'var(--accent)' : t.border};">
                ${s.theme === t.id ? svgIcon('check', 15, 2.4) : t.id === 'eink' ? '墨' : ''}
              </span>
              <span>${t.label}</span>
            </button>
          `
          ).join('')}
        </div>
      </div>
    `
  } else if (panel === 'typography') {
    const sub = ctrl.typoSubView || 'main'
    const fontObj = WEREAD_FONTS.find(f => f.id === (s.fontFamily || 'serif')) || WEREAD_FONTS[0]
    const activePreset = WEREAD_SPACING_PRESETS.find(
      p => Math.abs(p.lineHeight - Number(s.lineHeight)) < 0.04 && Math.abs(p.paraSpacing - Number(s.paraSpacing ?? 0.68)) < 0.08
    )?.id || ''
    const letterVal = Number(s.letterSpacing ?? 0.015)

    if (sub === 'fonts') {
      const fontCat = ctrl.fontCat || 'all'
      const shownFonts = WEREAD_FONTS.filter(f => fontCat === 'all' || f.cat === fontCat)
      panelHtml = `
        <div class="wr-dockPanel wr-dockCompact">
          <div class="wr-subHead">
            <button type="button" class="wr-btnGhost wr-subBackBtn" data-typo-sub="main">${svgIcon('back', 15)}<span>返回</span></button>
            <strong style="font-size:13px;">字体</strong>
            <div class="wr-segGroup">
              ${[[400, '细'], [450, '适中'], [500, '中粗'], [600, '粗']].map(([w, lbl]) => `<button type="button" class="wr-segBtn ${(s.fontWeight || 450) === w ? 'active' : ''}" data-font-weight="${w}">${lbl}</button>`).join('')}
            </div>
          </div>
          <div class="wr-segGroup" style="width:100%;display:flex;">
            ${[['all', '全部'], ['serif', '宋体'], ['kaiti', '楷仿'], ['sans', '黑圆'], ['western', '西文']].map(([cid, clabel]) => `<button type="button" class="wr-segBtn ${fontCat === cid ? 'active' : ''}" data-font-cat="${cid}" style="flex:1;padding:5px 4px;">${clabel}</button>`).join('')}
          </div>
          <div class="wr-fontGrid" style="max-height:196px;overflow-y:auto;">
            ${shownFonts.map(f => `
              <button type="button" class="wr-fontCard ${s.fontFamily === f.id ? 'active' : ''}" data-font="${f.id}">
                <span class="wr-fontCardTitle" style="font-family:${escapeHtml(f.stack)};">${escapeHtml(f.label)}</span>
              </button>
            `).join('')}
          </div>
        </div>
      `
    } else if (sub === 'layout') {
      panelHtml = `
        <div class="wr-dockPanel wr-dockCompact">
          <div class="wr-subHead">
            <button type="button" class="wr-btnGhost wr-subBackBtn" data-typo-sub="main">${svgIcon('back', 15)}<span>返回</span></button>
            <strong style="font-size:13px;">版式</strong>
            <div class="wr-fxRow5" style="display:flex;">
              <button type="button" class="wr-actionChip ${s.textIndent ? 'active' : ''}" data-act="toggle-indent">缩进</button>
              <button type="button" class="wr-actionChip ${(s.textAlign || 'justify') === 'justify' ? 'active' : ''}" data-act="toggle-align">${(s.textAlign || 'justify') === 'justify' ? '两端' : '左齐'}</button>
              <button type="button" class="wr-actionChip ${s.showInlineSourceRef ? 'active' : ''}" data-act="toggle-src-ref">页标</button>
            </div>
          </div>
          <div class="wr-barRow">
            <span class="wr-rowLabel">疏密</span>
            <div class="wr-segGroup" style="flex:1;display:flex;">
              ${WEREAD_SPACING_PRESETS.map(p => `<button type="button" class="wr-segBtn ${activePreset === p.id ? 'active' : ''}" data-spacing-preset="${p.id}" style="flex:1;padding:5px 4px;">${p.label}</button>`).join('')}
            </div>
          </div>
          <div class="wr-barRow">
            <span class="wr-rowLabel">分栏</span>
            <div class="wr-segGroup" style="flex:1;display:flex;">
              <button type="button" class="wr-segBtn ${colMode === 'auto' ? 'active' : ''}" style="flex:1;" data-col-layout="auto">自动</button>
              <button type="button" class="wr-segBtn ${colMode === 'single' ? 'active' : ''}" style="flex:1;" data-col-layout="single">单栏</button>
              <button type="button" class="wr-segBtn ${colMode === 'double' ? 'active' : ''}" style="flex:1;" data-col-layout="double">双栏</button>
            </div>
          </div>
          <div class="wr-barRow">
            <span class="wr-rowLabel">双语</span>
            <div class="wr-segGroup" style="flex:1;display:flex;">
              <button type="button" class="wr-segBtn ${biMode === 'auto' ? 'active' : ''}" style="flex:1;" data-bi-layout="auto">自动</button>
              <button type="button" class="wr-segBtn ${biMode === 'stacked' ? 'active' : ''}" style="flex:1;" data-bi-layout="stacked">叠排</button>
              <button type="button" class="wr-segBtn ${biMode === 'parallel' ? 'active' : ''}" style="flex:1;" data-bi-layout="parallel">并排</button>
            </div>
          </div>
          <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;">
            <label class="wr-field" style="margin:0;">字距 <span data-val-for="letterSpacing">${letterVal.toFixed(3)}em</span>
              <input type="range" class="wr-cleanRange" min="-0.02" max="0.08" step="0.005" value="${letterVal}" data-typo="letterSpacing" />
            </label>
            <label class="wr-field" style="margin:0;">段距 <span data-val-for="paraSpacing">${Number(s.paraSpacing ?? 0.68).toFixed(2)}em</span>
              <input type="range" class="wr-cleanRange" min="0.25" max="1.5" step="0.05" value="${s.paraSpacing ?? 0.68}" data-typo="paraSpacing" />
            </label>
          </div>
        </div>
      `
    } else if (sub === 'turn') {
      panelHtml = `
        <div class="wr-dockPanel wr-dockCompact">
          <div class="wr-subHead">
            <button type="button" class="wr-btnGhost wr-subBackBtn" data-typo-sub="main">${svgIcon('back', 15)}<span>返回</span></button>
            <strong style="font-size:13px;">翻页</strong>
            <span style="font-size:12px;color:var(--fg-muted);">${TURN_LABELS[activeTurn] || '仿真'}</span>
          </div>
          <div class="wr-barRow">
            <span class="wr-rowLabel">动效</span>
            <div class="wr-segGroup" style="flex:1;display:flex;">
              ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'curl' ? 'active' : ''}" data-pagemode="curl" style="flex:1;">仿真</button>`}
              ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'cover' ? 'active' : ''}" data-pagemode="cover" style="flex:1;">覆盖</button>`}
              ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'slide' ? 'active' : ''}" data-pagemode="slide" style="flex:1;">平移</button>`}
              ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'fade' ? 'active' : ''}" data-pagemode="fade" style="flex:1;">淡入</button>`}
              <button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'none' ? 'active' : ''}" data-pagemode="none" style="flex:1;">瞬切</button>
              <button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'scroll' ? 'active' : ''}" data-pagemode="scroll" style="flex:1;">滚动</button>
            </div>
          </div>
          <div class="wr-barRow">
            <span class="wr-rowLabel">热区</span>
            <div class="wr-segGroup" style="flex:1;display:flex;">
              <button type="button" class="wr-segBtn ${tapMode === 'ergonomic' ? 'active' : ''}" data-tap-mode="ergonomic" style="flex:1;">单手</button>
              <button type="button" class="wr-segBtn ${tapMode === 'classic' ? 'active' : ''}" data-tap-mode="classic" style="flex:1;">三区</button>
              <button type="button" class="wr-segBtn ${tapMode === 'bottomNext' ? 'active' : ''}" data-tap-mode="bottomNext" style="flex:1;">下半屏</button>
              <button type="button" class="wr-segBtn ${tapMode === 'keysOnly' ? 'active' : ''}" data-tap-mode="keysOnly" style="flex:1;">防误触</button>
            </div>
          </div>
          ${renderTapZonePreviewHtml(tapMode)}
        </div>
      `
    } else {
      panelHtml = `
        <div class="wr-dockPanel wr-dockCompact wr-weReadTypoMain">
          ${renderPillSliderHtml({ typo: 'fontSize', left: 'A', center: String(s.fontSize || 19), right: 'A', min: 14, max: 32, step: 1, val: s.fontSize || 19 })}
          <div class="wr-dualPillRow">
            ${renderPillSliderHtml({ typo: 'marginX', left: '小', center: '边距', right: '大', min: 10, max: 42, step: 2, val: s.marginX || 22 })}
            ${renderPillSliderHtml({ typo: 'lineHeight', left: '紧', center: '行距', right: '松', min: 1.35, max: 2.35, step: 0.05, val: s.lineHeight || 1.85 })}
          </div>
          <div class="wr-pillActionRow">
            <button type="button" class="wr-actionPill" data-typo-sub="fonts" style="font-family:${escapeHtml(fontObj.stack)};"><span>${escapeHtml(fontObj.label)}</span><span class="wr-chev">›</span></button>
            <button type="button" class="wr-actionPill ${s.textIndent ? 'active-soft' : ''}" data-typo-sub="layout"><span>版式</span><span class="wr-chev">›</span></button>
            <button type="button" class="wr-actionPill" data-typo-sub="turn"><span>${TURN_LABELS[activeTurn] || '仿真'}</span><span class="wr-chev">›</span></button>
          </div>
        </div>
      `
    }
  }

  host.innerHTML = `
    ${bannerHtml}
    <div class="wr-chromeLayer ${wasOpen || isEink ? 'is-open' : ''}">
      <div class="wr-overlayTop">
        <button type="button" class="wr-chromeIconBtn" data-act="back" title="书架">${svgIcon('back', 20)}</button>
        ${viewSegs}
        <div class="wr-overlayActions">
          <button type="button" class="wr-chromeIconBtn" data-act="search-book" title="搜索">${svgIcon('search', 18)}</button>
          ${ctrl.reading.pdfLocationAvailable || ctrl.reading.pdfAvailable ? `<button type="button" class="wr-chromeIconBtn" data-act="pdf" title="PDF">${svgIcon('pdf', 18)}</button>` : ''}
          <button type="button" class="wr-chromeIconBtn" data-act="drawer" title="对照">${svgIcon('compare', 18)}</button>
          ${isEink ? `<button type="button" class="wr-chromeIconBtn" data-act="eink-refresh" title="清残影">${svgIcon('einkRefresh', 18)}</button>` : ''}
        </div>
      </div>
      <div class="wr-overlayBottom">
        ${panelHtml}
        <div class="wr-dockNav">
          <button type="button" class="wr-dockBtn" data-act="toc">
            <span class="wr-dockIcon">${svgIcon('toc', 20)}</span>
            <span>目录</span>
          </button>
          <button type="button" class="wr-dockBtn ${panel === 'progress' ? 'active' : ''}" data-dock-panel="progress">
            <span class="wr-dockIcon">${svgIcon('progress', 20)}</span>
            <span>进度</span>
          </button>
          <button type="button" class="wr-dockBtn ${panel === 'theme' ? 'active' : ''}" data-dock-panel="theme">
            <span class="wr-dockIcon">${svgIcon('theme', 20)}</span>
            <span>外观</span>
          </button>
          <button type="button" class="wr-dockBtn ${panel === 'typography' ? 'active' : ''}" data-dock-panel="typography">
            <span class="wr-dockIcon">${svgIcon('typo', 20)}</span>
            <span>排版</span>
          </button>
        </div>
      </div>
    </div>
  `

  if (!wasOpen && !isEink) {
    requestAnimationFrame(() => {
      host.querySelector('.wr-chromeLayer')?.classList.add('is-open')
    })
  }
  if (panel === 'theme') {
    host.querySelector('.wr-swatchItem.active')?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
  }

  bindBanner(ctrl, host)
  host.querySelector('[data-act="back"]').onclick = () => ctrl.onExit()
  host.querySelector('[data-act="eink-refresh"]')?.addEventListener('click', () => ctrl.triggerEinkRefresh())
  host.querySelectorAll('[data-view]').forEach(btn => {
    btn.onclick = () => {
      const nextView = btn.dataset.view
      if (nextView === ctrl.viewMode) return
      const anchor = ctrl.currentTopBlockId()
      ctrl.viewMode = nextView
      ctrl.pendingBlockId = anchor
      ctrl.barsVisible = false
      ctrl.render()
      ctrl.scheduleSaveProgress()
    }
  })
  host.querySelectorAll('[data-dock-panel]').forEach(btn => {
    btn.onclick = () => {
      ctrl.activeBottomPanel = btn.dataset.dockPanel
      ctrl.renderChrome()
    }
  })
  host.querySelector('[data-act="toc"]').onclick = () => {
    ctrl.barsVisible = false
    ctrl.activeSheet = 'toc'
    const items = ctrl.outlineItems()
    const currentBlock = ctrl.currentTopBlockId()
    const activeIdx = Math.max(0, items.findIndex(it => it.id === currentBlock))
    ctrl.tocPage = Math.floor(activeIdx / 10)
    ctrl.renderChrome()
    ctrl.renderSheet()
  }
  host.querySelector('[data-act="search-book"]')?.addEventListener('click', () => {
    ctrl.barsVisible = false
    ctrl.renderChrome()
    ctrl.openSearchSheet()
  })
  host.querySelector('[data-act="pdf"]')?.addEventListener('click', () => {
    const block = ctrl.visibleBlocks().find(b => b.id === ctrl.currentTopBlockId())
    ctrl.barsVisible = false
    ctrl.renderChrome()
    ctrl.openPdfViewer(block?.pdfPage || 1)
  })
  host.querySelector('[data-act="drawer"]').onclick = () => {
    const id = ctrl.currentTopBlockId() || ctrl.visibleBlocks()[0]?.id
    ctrl.barsVisible = false
    ctrl.renderChrome()
    if (id) ctrl.openBilingualDrawer(id)
  }
  host.querySelector('[data-act="prev-chapter"]')?.addEventListener('click', () => ctrl.prevChapter())
  host.querySelector('[data-act="next-chapter"]')?.addEventListener('click', () => ctrl.nextChapter())
  const scrub = host.querySelector('[data-act="scrub"]')
  if (scrub) {
    let scrubRaf = 0
    const applyScrub = () => {
      scrubRaf = 0
      if (ctrl.selectionInfo) ctrl.clearSelection()
      ctrl.currentPage = Math.max(0, Math.min(ctrl.totalPages - 1, Number(scrub.value) - 1))
      const spreadW = ctrl.layoutInfo?.spreadWidth || ctrl.viewportEl?.clientWidth || 360
      ctrl.turnEngine.setTrackImmediate(-ctrl.currentPage * spreadW)
      const chap = ctrl.updatePageIndicator() || ''
      const lbl = host.querySelector('[data-role="scrub-label"]')
      if (lbl) {
        const pct = Math.min(100, Math.max(1, Math.round(((ctrl.currentPage + 1) / Math.max(1, ctrl.totalPages)) * 100)))
        lbl.innerHTML = `<span class="wr-scrubChap">${escapeHtml(chap)}</span><span class="wr-scrubMeta">${ctrl.currentPage + 1} / ${ctrl.totalPages} · ${pct}%</span>`
      }
    }
    scrub.oninput = () => {
      if (!scrubRaf) scrubRaf = requestAnimationFrame(applyScrub)
    }
    scrub.onchange = () => {
      if (scrubRaf) { cancelAnimationFrame(scrubRaf); applyScrub() }
      ctrl.scheduleSaveProgress()
      ctrl.renderChrome()
    }
  }
  host.querySelectorAll('[data-pagemode]').forEach(btn => {
    btn.onclick = async () => {
      const mode = btn.dataset.pagemode
      const anchor = ctrl.currentTopBlockId()
      if (mode === 'scroll') {
        ctrl.settings = await ctrl.onSettingsChange({ pageMode: 'scroll' })
      } else {
        ctrl.settings = await ctrl.onSettingsChange({ pageMode: 'paginated', pageTransition: mode })
      }
      ctrl.pendingBlockId = anchor
      ctrl.render()
    }
  })
  host.querySelectorAll('[data-theme-pick]').forEach(btn => {
    btn.onclick = async () => {
      const t = btn.dataset.themePick
      ctrl.settings = await ctrl.onSettingsChange({ theme: t, deviceMode: t === 'eink' ? 'eink' : 'phone' })
      ctrl.applyTypographyVars()
      ctrl.renderPageTurnBar()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelector('[data-act="toggle-dark"]')?.addEventListener('click', async () => {
    const isDark = ctrl.settings.theme === 'dark' || ctrl.settings.theme === 'night'
    const nextTheme = isDark ? (ctrl._lastLightTheme || 'paper') : 'dark'
    if (!isDark) ctrl._lastLightTheme = ctrl.settings.theme || 'paper'
    ctrl.settings = await ctrl.onSettingsChange({ theme: nextTheme, deviceMode: 'phone' })
    ctrl.applyTypographyVars()
    ctrl.renderPageTurnBar()
    ctrl.recomputeLayout(true)
    ctrl.renderChrome()
  })
  host.querySelectorAll('[data-font-weight]').forEach(btn => {
    btn.onclick = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ fontWeight: Number(btn.dataset.fontWeight) })
      ctrl.applyTypographyVars()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-font-cat]').forEach(btn => {
    btn.onclick = () => {
      ctrl.fontCat = btn.dataset.fontCat
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-font]').forEach(btn => {
    btn.onclick = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ fontFamily: btn.dataset.font })
      ctrl.applyTypographyVars()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-spacing-preset]').forEach(btn => {
    btn.onclick = async () => {
      const preset = WEREAD_SPACING_PRESETS.find(p => p.id === btn.dataset.spacingPreset)
      if (!preset) return
      ctrl.settings = await ctrl.onSettingsChange({
        lineHeight: preset.lineHeight,
        paraSpacing: preset.paraSpacing,
        marginX: preset.marginX,
        letterSpacing: preset.letterSpacing ?? 0.01,
      })
      ctrl.applyTypographyVars()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelector('[data-act="toggle-indent"]')?.addEventListener('click', async () => {
    ctrl.settings = await ctrl.onSettingsChange({ textIndent: !ctrl.settings.textIndent })
    ctrl.applyTypographyVars()
    ctrl.recomputeLayout(true)
    ctrl.renderChrome()
  })
  host.querySelector('[data-act="toggle-align"]')?.addEventListener('click', async () => {
    const next = (ctrl.settings.textAlign || 'justify') === 'justify' ? 'left' : 'justify'
    ctrl.settings = await ctrl.onSettingsChange({ textAlign: next })
    ctrl.applyTypographyVars()
    ctrl.recomputeLayout(true)
    ctrl.renderChrome()
  })
  host.querySelector('[data-act="toggle-src-ref"]')?.addEventListener('click', async () => {
    ctrl.settings = await ctrl.onSettingsChange({ showInlineSourceRef: !ctrl.settings.showInlineSourceRef })
    ctrl.pendingBlockId = ctrl.currentTopBlockId()
    ctrl.renderBlocks()
    ctrl.renderChrome()
  })
  host.querySelectorAll('[data-typo-sub]').forEach(btn => {
    btn.onclick = () => {
      ctrl.typoSubView = btn.dataset.typoSub
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-typo]').forEach(inp => {
    inp.oninput = () => {
      const k = inp.dataset.typo
      const val = Number(inp.value)
      ctrl.settings[k] = val
      if (!isEink || k === 'brightness') {
        ctrl.applyTypographyVars()
        if (k === 'marginX') document.documentElement.style.setProperty('--reader-pad-x', `${val}px`)
      }
      const thumb = host.querySelector(`[data-thumb-for="${k}"]`)
      if (thumb && inp.dataset.min !== undefined) {
        const pct = pillPercent(val, Number(inp.dataset.min), Number(inp.dataset.max))
        thumb.style.left = `${pct}%`
        thumb.style.transform = `translate(-${pct}%,-50%)`
        if (k === 'fontSize') thumb.textContent = String(Math.round(val))
      }
      const valSpan = host.querySelector(`[data-val-for="${k}"]`)
      if (valSpan) valSpan.textContent = `${val.toFixed(k === 'letterSpacing' ? 3 : 2)}em`
    }
    inp.onchange = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ [inp.dataset.typo]: Number(inp.value) })
      ctrl.applyTypographyVars()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-col-layout]').forEach(btn => {
    btn.onclick = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ columnLayout: btn.dataset.colLayout })
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-bi-layout]').forEach(btn => {
    btn.onclick = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ bilingualLayout: btn.dataset.biLayout })
      ctrl.pendingBlockId = ctrl.currentTopBlockId()
      ctrl.renderBlocks()
      ctrl.renderChrome()
    }
  })
  host.querySelectorAll('[data-tap-mode]').forEach(btn => {
    btn.onclick = async () => {
      ctrl.settings = await ctrl.onSettingsChange({ tapZoneMode: btn.dataset.tapMode })
      ctrl.renderPageTurnBar()
      ctrl.recomputeLayout(true)
      ctrl.renderChrome()
      ctrl.flashTapZoneHint?.()
    }
  })
}
