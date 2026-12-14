import { escapeHtml, WEREAD_THEMES, WEREAD_FONTS } from './reading-core.js'
import { renderConnectionCardHtml } from './connection-panel.js'
import { svgIcon } from './ui-icons.js'

export function renderNotesListHtml(state, isEink) {
  const shown = state.bookmarks.filter(b => {
    if (state.noteDocFilter && b.documentId !== state.noteDocFilter) return false
    if (!state.noteSearch.trim()) return true
    const hay = [b.quote, b.comment, ...(b.tags ?? []), b.document?.title].join(' ').toLowerCase()
    return hay.includes(state.noteSearch.trim().toLowerCase())
  })

  const pageSize = window.innerWidth >= 900 ? 8 : 6
  state.notesTotalPages = isEink ? Math.max(1, Math.ceil(shown.length / pageSize)) : 1
  state.notesPage = Math.max(0, Math.min(state.notesTotalPages - 1, state.notesPage || 0))
  const visible = isEink ? shown.slice(state.notesPage * pageSize, (state.notesPage + 1) * pageSize) : shown

  return `
    ${!visible.length ? '<div class="wr-empty">暂无笔记</div>' : visible.map(b => `
      <div class="wr-card wr-noteCard">
        <div class="wr-noteDocTitle">${escapeHtml(b.document?.title || '')}</div>
        <blockquote class="wr-quoteBox" style="margin-bottom:8px;">${escapeHtml(b.quote)}</blockquote>
        ${b.comment ? `<p style="margin:0 0 8px;font-size:14px;line-height:1.55;">${escapeHtml(b.comment)}</p>` : ''}
        <div class="wr-barRow">
          <span style="font-size:11px;color:var(--fg-muted);">${escapeHtml((b.tags ?? []).join(' · '))}</span>
          <div class="wr-fxRow6" style="display:flex;">
            <button type="button" class="wr-btnGhost" data-jump-note="${escapeHtml(b.id)}" style="padding:4px 10px;font-size:12px;">原文</button>
            <button type="button" class="wr-btnGhost" data-del-note="${escapeHtml(b.id)}" style="padding:4px 10px;font-size:12px;">删除</button>
          </div>
        </div>
      </div>
    `).join('')}
    ${!isEink || state.notesTotalPages <= 1 ? '' : `
      <div class="wr-einkPager" style="margin-top:12px;">
        <button type="button" class="wr-btnGhost" data-notes-page="prev" ${state.notesPage <= 0 ? 'disabled' : ''}>上一页</button>
        <span style="font-size:12px;color:var(--fg-muted);">${state.notesPage + 1} / ${state.notesTotalPages}</span>
        <button type="button" class="wr-btnGhost" data-notes-page="next" ${state.notesPage >= state.notesTotalPages - 1 ? 'disabled' : ''}>下一页</button>
      </div>
    `}
  `
}

export function renderNotesView(state, isEink) {
  const docsMap = new Map()
  for (const b of state.bookmarks) {
    if (b.documentId && !docsMap.has(b.documentId)) {
      docsMap.set(b.documentId, b.document?.title || b.documentId)
    }
  }

  return `
    <div class="wr-searchRow">
      <input type="search" class="wr-input" placeholder="搜索笔记" value="${escapeHtml(state.noteSearch)}" data-act="search-notes" />
    </div>
    <div style="margin-bottom:10px;">
      <select class="wr-input" data-act="filter-note-doc">
        <option value="">全部书籍（${state.bookmarks.length}）</option>
        ${[...docsMap.entries()].map(([id, title]) => `<option value="${escapeHtml(id)}" ${state.noteDocFilter === id ? 'selected' : ''}>${escapeHtml(title)}</option>`).join('')}
      </select>
    </div>
    <div id="wr-notes-results">${renderNotesListHtml(state, isEink)}</div>
  `
}

export function renderSettingsView(state, { appVersion, currentSyncCardHtml, isEink }) {
  const s = state.settings
  const colMode = s.columnLayout || 'auto'
  const biMode = s.bilingualLayout || 'auto'
  const tapMode = s.tapZoneMode || 'ergonomic'
  const curTheme = s.theme || 'paper'
  const curFont = s.fontFamily || 'serif'
  const activeTurn = s.pageMode === 'scroll' ? 'scroll' : (isEink ? 'none' : (s.pageTransition || 'curl'))
  const sec = state.settingsSection || 'conn'

  const connHtml = renderConnectionCardHtml(s, {
    syncing: state.syncing,
    syncAbortActive: Boolean(state.syncAbortController),
    syncStatusCardHtml: currentSyncCardHtml(false),
  })

  const appearanceHtml = `
    <div class="wr-card">
      <h3 class="wr-cardTitle">主题与字体</h3>
      <div class="wr-field">主题
        <div class="wr-swatchScroll" style="margin-top:4px;">
          ${WEREAD_THEMES.map(t => `
            <button type="button" class="wr-swatchItem ${curTheme === t.id ? 'active' : ''}" data-set-theme="${t.id}">
              <span class="wr-swatchCircle" style="background:${t.swatch};color:${t.fg};border-color:${curTheme === t.id ? 'var(--accent)' : t.border};">${curTheme === t.id ? svgIcon('check', 15, 2.4) : (t.id === 'eink' ? '墨' : '')}</span>
              <span>${escapeHtml(t.label)}</span>
            </button>
          `).join('')}
        </div>
      </div>
      <div class="wr-field" style="margin-bottom:0;">字体
        <div class="wr-fontGrid" style="margin-top:4px;">
          ${WEREAD_FONTS.map(f => `
            <button type="button" class="wr-fontCard ${curFont === f.id ? 'active' : ''}" data-set-font="${f.id}">
              <span class="wr-fontCardTitle" style="font-family:${escapeHtml(f.stack)};">${escapeHtml(f.label)}</span>
            </button>
          `).join('')}
        </div>
      </div>
    </div>
  `

  const deviceHtml = `
    <div class="wr-card">
      <h3 class="wr-cardTitle">设备与排版</h3>
      <div class="wr-field">设备模式
        <div class="wr-segGroup" style="width:100%;display:flex;">
          <button type="button" class="wr-segBtn ${s.deviceMode === 'phone' ? 'active' : ''}" style="flex:1;" data-devmode="phone">手机</button>
          <button type="button" class="wr-segBtn ${s.deviceMode === 'eink' && tapMode !== 'keysOnly' ? 'active' : ''}" style="flex:1;" data-devmode="eink">墨水屏</button>
          <button type="button" class="wr-segBtn ${s.deviceMode === 'eink' && tapMode === 'keysOnly' ? 'active' : ''}" style="flex:1;" data-devmode="eink-stylus">N10 笔控</button>
        </div>
      </div>
      <div class="wr-field">翻页动效
        <div class="wr-segGroup" style="width:100%;display:flex;">
          ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'curl' ? 'active' : ''}" style="flex:1;" data-set-turn="curl">仿真</button>`}
          ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'cover' ? 'active' : ''}" style="flex:1;" data-set-turn="cover">覆盖</button>`}
          ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'slide' ? 'active' : ''}" style="flex:1;" data-set-turn="slide">平移</button>`}
          ${isEink ? '' : `<button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'fade' ? 'active' : ''}" style="flex:1;" data-set-turn="fade">淡入</button>`}
          <button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'none' ? 'active' : ''}" style="flex:1;" data-set-turn="none">瞬切</button>
          <button type="button" class="wr-segBtn wr-segCompact ${activeTurn === 'scroll' ? 'active' : ''}" style="flex:1;" data-set-turn="scroll">滚动</button>
        </div>
      </div>
      <div class="wr-field">分栏
        <div class="wr-segGroup" style="width:100%;display:flex;">
          <button type="button" class="wr-segBtn ${colMode === 'auto' ? 'active' : ''}" style="flex:1;" data-set-col="auto">自动</button>
          <button type="button" class="wr-segBtn ${colMode === 'single' ? 'active' : ''}" style="flex:1;" data-set-col="single">单栏</button>
          <button type="button" class="wr-segBtn ${colMode === 'double' ? 'active' : ''}" style="flex:1;" data-set-col="double">双栏</button>
        </div>
      </div>
      <div class="wr-field">双语
        <div class="wr-segGroup" style="width:100%;display:flex;">
          <button type="button" class="wr-segBtn ${biMode === 'auto' ? 'active' : ''}" style="flex:1;" data-set-bi="auto">自动</button>
          <button type="button" class="wr-segBtn ${biMode === 'stacked' ? 'active' : ''}" style="flex:1;" data-set-bi="stacked">叠排</button>
          <button type="button" class="wr-segBtn ${biMode === 'parallel' ? 'active' : ''}" style="flex:1;" data-set-bi="parallel">并排</button>
        </div>
      </div>
      <div class="wr-field" style="margin-bottom:0;">点击热区
        <div class="wr-segGroup" style="width:100%;display:flex;">
          <button type="button" class="wr-segBtn ${tapMode === 'ergonomic' ? 'active' : ''}" style="flex:1;" data-set-tap="ergonomic">单手</button>
          <button type="button" class="wr-segBtn ${tapMode === 'classic' ? 'active' : ''}" style="flex:1;" data-set-tap="classic">三区</button>
          <button type="button" class="wr-segBtn ${tapMode === 'bottomNext' ? 'active' : ''}" style="flex:1;" data-set-tap="bottomNext">下半屏</button>
          <button type="button" class="wr-segBtn ${tapMode === 'keysOnly' ? 'active' : ''}" style="flex:1;" data-set-tap="keysOnly">防误触</button>
        </div>
      </div>
    </div>
  `

  const keysHtml = `
    <div class="wr-card">
      <h3 class="wr-cardTitle">物理按键</h3>
      <div class="wr-field">上一页
        <div class="wr-keyChipRow">${(s.prevKeys || []).map(k => `<span class="wr-keyChip">${escapeHtml(k)}</span>`).join('')}</div>
      </div>
      <div class="wr-field">下一页
        <div class="wr-keyChipRow">${(s.nextKeys || []).map(k => `<span class="wr-keyChip">${escapeHtml(k)}</span>`).join('')}</div>
      </div>
      <div class="wr-fxWrap8" style="display:flex;flex-wrap:wrap;">
        <button type="button" class="wr-btnGhost" data-capture="prev">${state.keyCaptureTarget === 'prev' ? '请按键...' : '录制上一页'}</button>
        <button type="button" class="wr-btnGhost" data-capture="next">${state.keyCaptureTarget === 'next' ? '请按键...' : '录制下一页'}</button>
      </div>
    </div>
  `

  const footer = `<p style="margin:8px 0 16px;text-align:center;font-size:12px;color:var(--fg-muted);">DSH v${escapeHtml(appVersion)}</p>`

  if (isEink) {
    const sections = [
      ['conn', '连接', connHtml],
      ['appearance', '外观', appearanceHtml],
      ['device', '设备', deviceHtml],
      ['keys', '按键', keysHtml],
    ]
    const active = sections.find(([id]) => id === sec) || sections[0]
    return `
      <div class="wr-segGroup wr-einkSettingsTabs" style="width:100%;display:flex;margin-bottom:12px;">
        ${sections.map(([id, label]) => `<button type="button" class="wr-segBtn ${active[0] === id ? 'active' : ''}" style="flex:1;" data-settings-sec="${id}">${label}</button>`).join('')}
      </div>
      ${active[2]}
      ${footer}
    `
  }

  return `${connHtml}${appearanceHtml}${deviceHtml}${keysHtml}${footer}`
}

export function renderSyncSheetHtml(state, { currentSyncCardHtml, isEink }) {
  if (!state.syncSheetOpen) return ''
  const allDocs = state.library.documents ?? []
  const mdMissing = allDocs.filter(d => !state.cachedIds.has(d.id)).length
  const pdfDocsCount = allDocs.filter(d => d.hasPdf !== false).length
  const pdfCachedCount = allDocs.filter(d => d.hasPdf !== false && state.cachedPdfIds.has(d.id)).length
  const dockSide = window.innerWidth >= 680

  return `
    <div class="wr-sheetBackdrop ${dockSide ? 'dock-side' : ''} is-open" data-sync-backdrop="1">
      <div class="wr-sheet">
        <div class="wr-barRow">
          <h3 style="margin:0;font-size:15px;">同步与离线</h3>
          <button type="button" class="wr-chromeIconBtn" data-act="close-sync-sheet" title="关闭">${svgIcon('close', 18)}</button>
        </div>
        <div data-role="sync-card-host">${currentSyncCardHtml(false)}</div>
        <div class="wr-syncSheetStats">
          <div class="wr-statBox">
            <span class="wr-statVal">${state.cachedIds.size} / ${allDocs.length}</span>
            <span class="wr-statLbl">正文离线</span>
          </div>
          <div class="wr-statBox">
            <span class="wr-statVal">${pdfCachedCount} / ${pdfDocsCount}</span>
            <span class="wr-statLbl">PDF 离线</span>
          </div>
          <div class="wr-statBox">
            <span class="wr-statVal">${state.outboxCount}</span>
            <span class="wr-statLbl">待上传</span>
          </div>
        </div>
        <div class="wr-fxCol8" style="display:flex;flex-direction:column;">
          <button type="button" class="wr-btnPrimary" data-act="sync-now" ${state.syncing ? 'disabled' : ''}>${state.syncing ? '同步中...' : '立即同步'}</button>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <button type="button" class="wr-btnGhost" data-act="dl-all-md" ${state.syncing ? 'disabled' : ''}>下载全部 MD${mdMissing > 0 ? ` (${mdMissing})` : ''}</button>
            <button type="button" class="wr-btnGhost" data-act="dl-all-files" ${state.syncing ? 'disabled' : ''}>下载含 PDF</button>
          </div>
          ${state.syncing && state.syncAbortController ? '<button type="button" class="wr-btnGhost" data-act="cancel-sync" style="color:#dc2626;">取消同步</button>' : ''}
          ${isEink ? '' : ''}
        </div>
      </div>
    </div>
  `
}
