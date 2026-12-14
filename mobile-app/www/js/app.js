import { escapeHtml, WEREAD_THEMES, renderBookCoverHtml as renderEditorialCoverHtml, renderLibrarySearchSectionHtml, renderSyncStatusCardHtml } from './reading-core.js'
import { offlineDb } from './offline-db.js'
import { readerApi } from './api.js'
import { nativeBridge } from './native-bridge.js'
import { startPipelineNoticeWatch } from './pipeline-notices.js'
import { ReaderController } from './reader-controller.js'
import { bindConnectionCard } from './connection-panel.js'
import { CloudSessionsPanel } from './cloud-sessions.js'
import { renderNotesView, renderNotesListHtml, renderSettingsView, renderSyncSheetHtml } from './shell-views.js'
import { svgIcon } from './ui-icons.js'

const appEl = document.getElementById('app')

const APP_VERSION = '0.3.0'
const state = {
  tab: 'shelf', // shelf | notes | cloud | settings
  settings: null,
  library: { documents: [], folders: [], meta: {} },
  progress: {},
  bookmarks: [],
  cachedIds: new Set(),
  cachedPdfIds: new Set(),
  outboxCount: 0,
  searchQuery: '',
  libSearch: { loading: false, query: '', data: null, timer: null, ctrl: null },
  selectedFolder: 'all',
  noteSearch: '',
  noteDocFilter: '',
  notesPage: 0,
  notesTotalPages: 1,
  settingsSection: 'conn',
  syncSheetOpen: false,
  syncing: false,
  syncProgressText: '',
  syncProgress: null,
  syncStatus: null,
  syncAbortController: null,
  downloadingId: '',
  openingId: '',
  openingTitle: '',
  openAbortController: null,
  coverAbortController: null,
  keyCaptureTarget: null, // 'prev' | 'next' | null
  reader: null,
  shelfPage: 0,
  shelfTotalPages: 1,
  toastMsg: '',
  toastTimer: null,
}

function isEinkMode() {
  return state.settings?.deviceMode === 'eink' || state.settings?.theme === 'eink'
}

function abortCovers() {
  if (state.coverAbortController) {
    state.coverAbortController.abort()
    state.coverAbortController = null
  }
}

function currentSyncCardHtml(showActions = true) {
  const docs = state.library.documents ?? []
  const pdfTotal = docs.filter(d => d.hasPdf !== false).length
  return renderSyncStatusCardHtml({
    syncing: state.syncing, syncProgress: state.syncProgress, syncStatus: state.syncStatus,
    cachedMd: state.cachedIds.size, totalDocs: docs.length,
    cachedPdf: state.cachedPdfIds.size, totalPdfDocs: pdfTotal,
    outboxCount: state.outboxCount,
    serverConfigured: Boolean(state.settings?.serverUrl || !nativeBridge.isNative()),
    hasCancel: Boolean(state.syncAbortController), showActions,
  })
}

function bindSyncCardActions(root = appEl) {
  root?.querySelectorAll('[data-act="cancel-sync"]').forEach(b => { b.onclick = () => state.syncAbortController?.abort() })
  root?.querySelectorAll('[data-act="sync-now"]').forEach(b => { b.onclick = () => performSync(false) })
  root?.querySelectorAll('[data-act="goto-settings"]').forEach(b => { b.onclick = () => { state.syncSheetOpen = false; state.tab = 'settings'; render() } })
}

function renderStatusBanners() {
  let syncEl = document.getElementById('wr-sync-bar')
  if (!state.syncing || !state.syncProgressText || state.reader || state.syncSheetOpen) {
    syncEl?.remove()
  } else {
    if (!syncEl) {
      syncEl = document.createElement('div'); syncEl.id = 'wr-sync-bar'; syncEl.className = 'wr-syncFloatBar'; document.body.appendChild(syncEl)
    }
    syncEl.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(state.syncProgressText)}</span><button type="button" class="wr-btnGhost" data-act="cancel-sync" style="padding:4px 10px;font-size:12px;flex-shrink:0;">取消</button>`
    syncEl.querySelector('[data-act="cancel-sync"]').onclick = () => state.syncAbortController?.abort()
  }
  appEl.querySelectorAll('[data-role="sync-card-host"]').forEach(host => {
    host.innerHTML = currentSyncCardHtml(false); bindSyncCardActions(host)
  })

  let openEl = document.getElementById('wr-opening-banner')
  if (!state.openingId || !state.openingTitle || state.reader) {
    openEl?.remove()
  } else {
    if (!openEl) {
      openEl = document.createElement('div')
      openEl.id = 'wr-opening-banner'
      openEl.className = 'wr-syncFloatBar'
      document.body.appendChild(openEl)
    }
    openEl.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">正在加载：${escapeHtml(state.openingTitle)}</span><button type="button" class="wr-btnGhost" data-act="cancel-open" style="padding:4px 10px;font-size:12px;flex-shrink:0;">取消</button>`
    openEl.querySelector('[data-act="cancel-open"]').onclick = () => {
      state.openAbortController?.abort()
    }
  }
}

function showToast(msg) {
  state.toastMsg = msg
  clearTimeout(state.toastTimer)
  renderToast()
  state.toastTimer = setTimeout(() => {
    state.toastMsg = ''
    renderToast()
  }, 2400)
}

function renderToast() {
  let el = document.getElementById('wr-global-toast')
  if (!state.toastMsg) {
    if (el) el.remove()
    return
  }
  if (!el) {
    el = document.createElement('div')
    el.id = 'wr-global-toast'
    el.className = 'wr-toast'
    document.body.appendChild(el)
  }
  el.textContent = state.toastMsg
}

function applyThemeAttributes(settings) {
  const themeId = settings.theme || 'paper'
  document.body.setAttribute('data-theme', themeId)
  document.body.setAttribute('data-eink', settings.deviceMode === 'eink' || themeId === 'eink' ? 'true' : 'false')
  const found = WEREAD_THEMES.find(t => t.id === themeId)
  const bg = found ? found.bg : '#f6f1e7'
  const metaTheme = document.querySelector('meta[name="theme-color"]')
  if (metaTheme) metaTheme.setAttribute('content', bg)
  void nativeBridge.setAppearance({ bgColor: bg, dark: Boolean(found?.dark) })
}

let pipelineNotices = { kick() {} }
const cloudPanel = new CloudSessionsPanel({
  readerApi,
  getSettings: () => state.settings,
  onOpenBook: id => openBook(id),
  showToast,
  onRenderNeeded: () => { if (!state.reader && state.tab !== 'cloud') render() },
})

async function updateSettings(patch) {
  state.settings = await offlineDb.saveSettings(patch)
  applyThemeAttributes(state.settings)
  pipelineNotices.kick()
  return state.settings
}

async function refreshLocalState() {
  const [lib, progress, bookmarks, cachedIds, cachedPdfIds, outbox, syncStatus] = await Promise.all([
    offlineDb.getLibraryCache(),
    offlineDb.getAllProgress(),
    offlineDb.getBookmarks(),
    offlineDb.listCachedBookIds(),
    offlineDb.listCachedPdfIds(),
    offlineDb.listOutbox(),
    offlineDb.getSyncStatus(),
  ])
  state.library = lib; state.progress = progress; state.bookmarks = bookmarks
  state.cachedIds = cachedIds; state.cachedPdfIds = cachedPdfIds
  state.outboxCount = outbox.length; state.syncStatus = syncStatus
}

async function performSync(silent = false, options = {}) {
  if (state.syncing) {
    if (!options.preempt) return
    state.syncAbortController?.abort()
    for (let i = 0; i < 40 && state.syncing; i++) {
      await new Promise(r => setTimeout(r, 50))
    }
    if (state.syncing) return
  }
  abortCovers()
  const includePdfs = options.includePdfs !== undefined ? Boolean(options.includePdfs) : Boolean(state.settings?.syncIncludePdfs)
  const ctrl = new AbortController()
  state.syncAbortController = ctrl; state.syncing = true
  state.syncProgress = { phase: 'start', phaseLabel: includePdfs ? '下载 MD 与 PDF' : '同步书库', pct: 3 }
  state.syncProgressText = state.syncProgress.phaseLabel
  render()
  try {
    let lastCountRefresh = 0
    const res = await readerApi.syncAll(state.settings, {
      syncBooks: true, includePdfs, signal: ctrl.signal,
      onProgress: p => {
        state.syncProgress = p
        const frac = p.total > 0 ? ` ${p.done}/${p.total}` : ''
        state.syncProgressText = `${p.phaseLabel || '同步中'}${frac}${p.title ? ` · ${p.title}` : ''}`
        if (p.phase === 'books' && p.done - lastCountRefresh >= 4) {
          lastCountRefresh = p.done
          void offlineDb.listCachedBookIds().then(ids => { state.cachedIds = ids })
        } else if (p.phase === 'pdfs') {
          void offlineDb.listCachedPdfIds().then(ids => { state.cachedPdfIds = ids })
        }
        renderStatusBanners()
      },
    })
    await refreshLocalState()
    const summary = {
      at: Date.now(), ok: !ctrl.signal.aborted, aborted: ctrl.signal.aborted, error: '',
      totalDocs: res.totalDocs ?? (state.library.documents?.length ?? 0),
      addedBooks: res.addedBooks || 0, renamedBooks: res.renamedBooks || 0, removedBooks: res.removedBooks || 0,
      syncedBooks: res.syncedBooks || 0, skippedBooks: res.skippedBooks || 0, failedBooks: res.failedBooks || 0,
      syncedPdfs: res.syncedPdfs || 0, skippedPdfs: res.skippedPdfs || 0, failedPdfs: res.failedPdfs || 0,
    }
    state.syncStatus = summary; await offlineDb.saveSyncStatus(summary)
    if (ctrl.signal.aborted) {
      showToast('已取消')
    } else if (!silent) {
      const notes = [
        res.addedBooks ? `+${res.addedBooks}` : '',
        res.renamedBooks ? `改名 ${res.renamedBooks}` : '',
        res.syncedBooks ? `更新 ${res.syncedBooks}` : '',
        includePdfs && res.syncedPdfs ? `PDF +${res.syncedPdfs}` : '',
        res.failedBooks || res.failedPdfs ? `失败 ${(res.failedBooks || 0) + (res.failedPdfs || 0)}` : '',
      ].filter(Boolean)
      showToast(notes.length ? `同步完成（${notes.join('，')}）` : '已是最新')
    }
  } catch (err) {
    const msg = ctrl.signal.aborted ? '已取消' : (err.message || '同步失败')
    const errSummary = { ...(state.syncStatus || {}), at: Date.now(), ok: false, aborted: ctrl.signal.aborted, error: msg }
    state.syncStatus = errSummary; await offlineDb.saveSyncStatus(errSummary).catch(() => {})
    if (!ctrl.signal.aborted && !silent) showToast(msg)
  } finally {
    state.syncing = false; state.syncProgress = null; state.syncProgressText = ''
    if (state.syncAbortController === ctrl) state.syncAbortController = null
    render()
  }
}

async function openBook(taskId, blockId = '', view = '', searchQuery = '') {
  if (!taskId || state.openingId === taskId) return
  state.syncSheetOpen = false
  state.openAbortController?.abort()
  abortCovers()

  const ctrl = new AbortController()
  const doc = state.library.documents?.find(d => d.id === taskId)
  state.openingId = taskId
  state.openAbortController = ctrl
  state.openingTitle = ''

  const waitTimer = setTimeout(() => {
    if (state.openingId === taskId && !ctrl.signal.aborted) {
      state.openingTitle = doc?.name || '文献'
      renderStatusBanners()
    }
  }, 150)

  try {
    const res = await readerApi.loadReading(state.settings, taskId, {
      preferOffline: true,
      signal: ctrl.signal,
    })
    if (state.openingId !== taskId || ctrl.signal.aborted) return
    state.cachedIds.add(taskId)
    clearTimeout(waitTimer)
    state.openingId = ''
    state.openingTitle = ''
    state.openAbortController = null
    renderStatusBanners()

    state.reader = new ReaderController({
      root: appEl,
      taskId,
      reading: res.reading,
      settings: state.settings,
      initialBlockId: blockId,
      initialView: view,
      initialSearchQuery: searchQuery,
      onToast: showToast,
      onSettingsChange: async patch => updateSettings(patch),
      onExit: async () => {
        state.reader?.destroy()
        state.reader = null
        await refreshLocalState()
        render()
      },
    })
    await state.reader.mount()
    if (res.offlineFallback) showToast('离线打开')
  } catch (err) {
    if (!err?.cancelled && !ctrl.signal.aborted) {
      showToast(err.message || '打开失败')
    }
  } finally {
    clearTimeout(waitTimer)
    if (state.openAbortController === ctrl) {
      state.openingId = ''
      state.openingTitle = ''
      state.openAbortController = null
    }
    renderStatusBanners()
  }
}

function progressForDoc(doc) {
  if (!doc) return null
  const keys = [
    doc.documentId,
    doc.id,
    doc.id ? `document:${doc.id}` : null,
    doc.documentId?.startsWith('document:') ? doc.documentId.slice(9) : null,
  ].filter(Boolean)
  let best = null
  for (const k of keys) {
    const entry = state.progress[k]
    if (entry && (!best || (entry.updatedAt || 0) > (best.updatedAt || 0))) {
      best = entry
    }
  }
  return best
}

function renderBookCoverHtml(doc, isEink, badgeText = '') {
  const cachedUrl = doc?.hasCover === true ? readerApi.getCachedCoverUrl(doc.id, String(doc.coverSha256 ?? '')) : null
  return renderEditorialCoverHtml(doc, isEink, badgeText, cachedUrl)
}

let coverHydrateToken = 0
async function hydrateShelfCovers() {
  const token = ++coverHydrateToken
  if (state.syncing || state.openingId || state.reader) return
  abortCovers()
  const ctrl = new AbortController()
  state.coverAbortController = ctrl

  const imgs = [...appEl.querySelectorAll('img.wr-bookCoverImg[data-cover-task]')]
  if (!imgs.length) return
  const byTask = new Map()
  for (const img of imgs) {
    const taskId = img.getAttribute('data-cover-task')
    if (!taskId) continue
    if (!byTask.has(taskId)) byTask.set(taskId, [])
    byTask.get(taskId).push(img)
  }
  const tasks = [...byTask.keys()]
  const concurrency = 3
  let idx = 0
  const worker = async () => {
    while (idx < tasks.length) {
      if (token !== coverHydrateToken || ctrl.signal.aborted || state.syncing || state.openingId) return
      const taskId = tasks[idx++]
      const els = byTask.get(taskId) ?? []
      const sha = els[0]?.getAttribute('data-cover-sha') || ''
      const url = await readerApi.loadCoverUrl(state.settings, taskId, { signal: ctrl.signal, hasCover: true, coverSha256: sha })
      if (token !== coverHydrateToken || ctrl.signal.aborted) return
      for (const el of els) {
        el.removeAttribute('data-cover-task')
        if (url) {
          el.src = url
          el.classList.add('loaded')
        } else {
          el.remove()
        }
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, tasks.length) }, () => worker()))
}

function renderShelf() {
  return `
    <div class="wr-searchRow">
      <div class="wr-searchBox">
        <span class="wr-searchLead">${svgIcon('search', 16)}</span>
        <input type="search" class="wr-input wr-searchInput" placeholder="搜索书名、作者或正文" value="${escapeHtml(state.searchQuery)}" data-act="search-shelf" />
      </div>
    </div>
    <div id="wr-shelf-results">${renderShelfBody()}</div>
  `
}

function renderShelfBody() {
  const docs = (state.library.documents ?? []).filter(d => {
    const meta = state.library.meta?.[d.id] ?? {}
    if (meta.hidden) return false
    if (state.selectedFolder !== 'all') {
      const ids = meta.folderId ? String(meta.folderId).split(',').map(s => s.trim()).filter(Boolean) : []
      if (state.selectedFolder === 'uncategorized') {
        if (ids.length) return false
      } else if (!ids.includes(state.selectedFolder)) {
        return false
      }
    }
    if (state.searchQuery.trim()) {
      const hay = [d.name, d.author, d.titleSource].filter(Boolean).join(' ').toLowerCase()
      if (!hay.includes(state.searchQuery.trim().toLowerCase())) return false
    }
    return true
  }).slice().sort((a, b) => {
    const pa = progressForDoc(a)?.updatedAt || 0
    const pb = progressForDoc(b)?.updatedAt || 0
    return pb - pa
  })

  const folders = state.library.folders ?? []
  const kindLabel = { book: '整书', paper: '论文', chapter: '章节', collection: '合集' }
  const isEink = isEinkMode()
  const shelfLayout = state.settings?.shelfLayout || 'list'
  const pageSize = shelfLayout === 'grid'
    ? (window.innerWidth >= 980 ? 12 : 9)
    : (window.innerWidth >= 980 ? 9 : 6)
  state.shelfTotalPages = isEink ? Math.max(1, Math.ceil(docs.length / pageSize)) : 1
  state.shelfPage = Math.max(0, Math.min(state.shelfTotalPages - 1, state.shelfPage))
  const visibleDocs = isEink ? docs.slice(state.shelfPage * pageSize, (state.shelfPage + 1) * pageSize) : docs

  const recentDoc = !state.searchQuery.trim() && state.selectedFolder === 'all' && state.shelfPage === 0 && docs.length >= 2
    ? docs.find(d => (progressForDoc(d)?.percent || 0) > 0)
    : null
  const recentProg = recentDoc ? progressForDoc(recentDoc) : null
  const allDocs = state.library.documents ?? []
  const searching = Boolean(state.searchQuery.trim())

  return `
    ${!searching ? `<div class="wr-pillRow">
      <button type="button" class="wr-pill ${state.selectedFolder === 'all' ? 'active' : ''}" data-folder="all">全部 (${allDocs.length})</button>
      <button type="button" class="wr-pill ${state.selectedFolder === 'uncategorized' ? 'active' : ''}" data-folder="uncategorized">未归类</button>
      ${folders.map(f => `<button type="button" class="wr-pill ${state.selectedFolder === f.id ? 'active' : ''}" data-folder="${escapeHtml(f.id)}">${escapeHtml(f.name)}</button>`).join('')}
    </div>` : ''}
    ${recentDoc ? `
      <div class="wr-heroContinue wr-heroCompact" data-open-book="${escapeHtml(recentDoc.id)}">
        ${renderBookCoverHtml(recentDoc, isEink)}
        <div class="wr-heroBody">
          <div class="wr-barRow">
            <span class="wr-heroTag">最近 · ${recentProg?.percent || 0}%</span>
            <span class="wr-heroArrow">${svgIcon('next', 16)}</span>
          </div>
          <h3 class="wr-heroTitle">${escapeHtml(recentDoc.name)}</h3>
          ${recentDoc.author || recentDoc.titleSource ? `<div class="wr-heroMeta">${escapeHtml([recentDoc.author, recentDoc.titleSource].filter(Boolean).join(' · '))}</div>` : ''}
          <div class="wr-progressTrack"><div class="wr-progressFill" style="width:${recentProg?.percent || 0}%"></div></div>
        </div>
      </div>
    ` : ''}
    <div id="wr-lib-search-host">${renderLibrarySearchSectionHtml(state.libSearch, state.searchQuery, docs)}</div>
    ${searching ? '' : !visibleDocs.length ? `
      <div class="wr-empty">暂无文献</div>
    ` : shelfLayout === 'grid' ? `
      <div class="wr-bookGrid">
        ${visibleDocs.map(d => {
          const prog = progressForDoc(d)
          const pct = prog?.percent || 0
          const isCached = state.cachedIds.has(d.id)
          return `
            <div class="wr-gridBookItem" data-open-book="${escapeHtml(d.id)}">
              ${renderBookCoverHtml(d, isEink, isCached ? '离线' : '')}
              <h4 class="wr-gridBookName">${escapeHtml(d.name)}</h4>
              <span class="wr-gridBookProg">${pct > 0 ? `${pct}%` : '未读'}</span>
            </div>
          `
        }).join('')}
      </div>
    ` : `
      <div class="wr-bookList">
        ${visibleDocs.map(d => {
          const prog = progressForDoc(d)
          const pct = prog?.percent || 0
          const isCached = state.cachedIds.has(d.id)
          const hasPdfCached = state.cachedPdfIds.has(d.id)
          const busy = state.downloadingId === d.id
          return `
            <div class="wr-bookCard wr-bookCardWithCover" data-open-book="${escapeHtml(d.id)}">
              ${renderBookCoverHtml(d, isEink)}
              <div class="wr-bookCardMain">
                <div class="wr-bookTop">
                  <div style="min-width:0;flex:1;">
                    <h3 class="wr-bookTitle">${escapeHtml(d.name)}</h3>
                    <div class="wr-bookMeta">${escapeHtml([d.author, d.titleSource, kindLabel[d.kind] || d.kind].filter(Boolean).join(' · '))}</div>
                  </div>
                  <button type="button" class="wr-cardCacheBtn ${isCached ? 'is-cached' : ''}" data-dl-book="${escapeHtml(d.id)}" title="${isCached ? '更新离线' : '缓存离线'}">
                    ${busy ? '...' : isCached ? (hasPdfCached ? 'MD+PDF' : '离线') : svgIcon('download', 15)}
                  </button>
                </div>
                <div class="wr-cardFoot">
                  <div class="wr-progressTrack" style="flex:1;"><div class="wr-progressFill" style="width:${pct}%"></div></div>
                  <span class="wr-cardPct">${pct > 0 ? `${pct}%` : '未读'}</span>
                </div>
              </div>
            </div>
          `
        }).join('')}
      </div>
    `}
    ${searching || !isEink || state.shelfTotalPages <= 1 ? '' : `
      <div class="wr-einkPager" style="margin-top:12px;">
        <button type="button" class="wr-btnGhost" data-shelf-page="prev" ${state.shelfPage <= 0 ? 'disabled' : ''}>上一页</button>
        <span style="font-size:12px;color:var(--fg-muted);">${state.shelfPage + 1} / ${state.shelfTotalPages}</span>
        <button type="button" class="wr-btnGhost" data-shelf-page="next" ${state.shelfPage >= state.shelfTotalPages - 1 ? 'disabled' : ''}>下一页</button>
      </div>
    `}
  `
}

function render() {
  renderStatusBanners()
  if (state.reader) return
  const isEink = isEinkMode()
  const bodyHtml = state.tab === 'notes'
    ? renderNotesView(state, isEink)
    : state.tab === 'cloud'
      ? cloudPanel.renderHtml()
      : state.tab === 'settings'
        ? renderSettingsView(state, { appVersion: APP_VERSION, currentSyncCardHtml, isEink })
        : renderShelf()
  const shelfLayout = state.settings?.shelfLayout || 'list'
  const syncAlert = state.syncing || state.outboxCount > 0 || (state.syncStatus && state.syncStatus.ok === false)
  const syncDotCls = state.syncing ? 'running' : state.syncStatus?.ok === false ? 'error' : state.outboxCount > 0 ? 'running' : ''

  appEl.innerHTML = `
    <div class="wr-shell">
      <header class="wr-topbar">
        <span class="wr-brand">DSH</span>
        <div class="wr-fxRow6" style="display:flex;align-items:center;">
          ${state.tab === 'shelf' ? `
            <button type="button" class="wr-chromeIconBtn" data-act="toggle-shelf-layout" title="${shelfLayout === 'grid' ? '列表' : '宫格'}">
              ${svgIcon(shelfLayout === 'grid' ? 'list' : 'grid', 19)}
            </button>
          ` : ''}
          <button type="button" class="wr-chromeIconBtn wr-syncIconBtn ${state.syncing ? 'is-spinning' : ''}" data-act="open-sync-sheet" title="同步与离线">
            ${svgIcon('sync', 19)}
            ${syncAlert ? `<span class="wr-topDot ${syncDotCls}"></span>` : ''}
          </button>
        </div>
      </header>
      <main class="wr-main">${bodyHtml}</main>
      <nav class="wr-tabbar">
        <button type="button" class="wr-tabBtn ${state.tab === 'shelf' ? 'active' : ''}" data-tab="shelf">
          ${svgIcon('shelf', 20)}<span>书架</span>
        </button>
        <button type="button" class="wr-tabBtn ${state.tab === 'notes' ? 'active' : ''}" data-tab="notes">
          ${svgIcon('notes', 20)}<span>笔记</span>
        </button>
        <button type="button" class="wr-tabBtn ${state.tab === 'cloud' ? 'active' : ''}" data-tab="cloud">
          <span class="wr-tabIconWrap">${svgIcon('cloud', 20)}${cloudPanel.activeCount > 0 ? '<span class="wr-cloudNavDot"></span>' : ''}</span><span>云端</span>
        </button>
        <button type="button" class="wr-tabBtn ${state.tab === 'settings' ? 'active' : ''}" data-tab="settings">
          ${svgIcon('settings', 20)}<span>设置</span>
        </button>
      </nav>
      ${renderSyncSheetHtml(state, { currentSyncCardHtml, isEink })}
    </div>
  `

  appEl.querySelectorAll('[data-tab]').forEach(btn => {
    btn.onclick = () => {
      const next = btn.dataset.tab
      if (state.tab === 'cloud' && next !== 'cloud') cloudPanel.stopStream()
      state.tab = next
      render()
      if (next === 'cloud' && !cloudPanel.hasOpenDetail()) void cloudPanel.refreshTasks()
    }
  })

  appEl.querySelector('[data-act="open-sync-sheet"]')?.addEventListener('click', () => {
    state.syncSheetOpen = true
    render()
  })
  appEl.querySelector('[data-act="close-sync-sheet"]')?.addEventListener('click', () => {
    state.syncSheetOpen = false
    render()
  })
  appEl.querySelector('[data-sync-backdrop="1"]')?.addEventListener('click', e => {
    if (e.target === e.currentTarget) {
      state.syncSheetOpen = false
      render()
    }
  })

  const layoutBtn = appEl.querySelector('[data-act="toggle-shelf-layout"]')
  if (layoutBtn) {
    layoutBtn.onclick = async () => {
      const next = (state.settings?.shelfLayout || 'list') === 'grid' ? 'list' : 'grid'
      await updateSettings({ shelfLayout: next })
      state.shelfPage = 0
      render()
    }
  }

  const bindDownloadActions = beforeRun => {
    appEl.querySelectorAll('[data-act="dl-all-md"]').forEach(btn => {
      btn.onclick = async () => { await beforeRun?.(); await performSync(false, { includePdfs: false }) }
    })
    appEl.querySelectorAll('[data-act="dl-all-files"]').forEach(btn => {
      btn.onclick = async () => { await beforeRun?.(); await performSync(false, { includePdfs: true, preempt: true }) }
    })
    bindSyncCardActions(appEl)
  }
  bindDownloadActions()

  if (state.tab === 'shelf') {
    const bindSearchHits = root => {
      root?.querySelectorAll('[data-act="clear-shelf-search"]').forEach(el => {
        el.onclick = () => { state.searchQuery = ''; render() }
      })
      root?.querySelectorAll('[data-open-book]').forEach(el => { el.onclick = () => openBook(el.dataset.openBook) })
      root?.querySelectorAll('[data-search-jump]').forEach(btn => {
        btn.onclick = () => openBook(btn.dataset.searchJump, btn.dataset.jumpBlock, btn.dataset.jumpView, state.searchQuery.trim())
      })
    }
    const scheduleSearch = () => {
      clearTimeout(state.libSearch.timer); state.libSearch.ctrl?.abort()
      const q = state.searchQuery.trim()
      if (!q) {
        state.libSearch = { loading: false, query: '', data: null, timer: null, ctrl: null }
        const h = document.getElementById('wr-lib-search-host'); if (h) h.innerHTML = ''; return
      }
      const ctrl = new AbortController()
      state.libSearch = { ...state.libSearch, loading: true, query: q, ctrl }
      const paint = () => {
        const h = document.getElementById('wr-lib-search-host'); if (!h) return
        const tl = q.toLowerCase()
        const tMatches = (state.library.documents ?? []).filter(d => [d.name, d.author, d.titleSource].filter(Boolean).join(' ').toLowerCase().includes(tl))
        h.innerHTML = renderLibrarySearchSectionHtml(state.libSearch, state.searchQuery, tMatches); bindSearchHits(h)
      }
      paint()
      state.libSearch.timer = setTimeout(async () => {
        try {
          const data = await readerApi.searchLibrary(state.settings, q, {
            documents: state.library.documents ?? [], meta: state.library.meta ?? {}, signal: ctrl.signal,
          })
          if (!ctrl.signal.aborted && state.searchQuery.trim() === q) {
            state.libSearch = { ...state.libSearch, loading: false, query: q, data }; paint()
          }
        } catch {}
      }, 140)
    }
    const bindShelfBody = () => {
      const root = document.getElementById('wr-shelf-results') || appEl
      root.querySelectorAll('[data-folder]').forEach(btn => { btn.onclick = () => { state.selectedFolder = btn.dataset.folder; state.shelfPage = 0; render() } })
      root.querySelector('[data-shelf-page="prev"]')?.addEventListener('click', () => { if (state.shelfPage > 0) { state.shelfPage--; render() } })
      root.querySelector('[data-shelf-page="next"]')?.addEventListener('click', () => { if (state.shelfPage < state.shelfTotalPages - 1) { state.shelfPage++; render() } })
      root.querySelectorAll('[data-dl-book]').forEach(btn => {
        btn.onclick = async e => {
          e.stopPropagation(); const id = btn.dataset.dlBook; state.downloadingId = id; render()
          try {
            const res = await readerApi.downloadBookOffline(state.settings, id); state.cachedIds.add(id)
            showToast(`已离线（${res.assetsCount} 图）`)
          } catch (err) { showToast(err.message || '下载失败') } finally { state.downloadingId = ''; render() }
        }
      })
      bindSearchHits(root); hydrateShelfCovers()
    }
    bindShelfBody()
    const search = appEl.querySelector('[data-act="search-shelf"]')
    if (search) search.oninput = () => {
      state.searchQuery = search.value; state.shelfPage = 0
      const box = document.getElementById('wr-shelf-results')
      if (box) { box.innerHTML = renderShelfBody(); bindShelfBody(); scheduleSearch() }
      else render()
    }
  } else if (state.tab === 'notes') {
    const paintNotesList = () => {
      const box = document.getElementById('wr-notes-results')
      if (!box) { render(); return }
      box.innerHTML = renderNotesListHtml(state, isEinkMode())
      bindNotesResults(box)
    }
    const bindNotesResults = (root = document.getElementById('wr-notes-results') || appEl) => {
      const prevBtn = root.querySelector('[data-notes-page="prev"]')
      if (prevBtn) prevBtn.onclick = () => { if (state.notesPage > 0) { state.notesPage--; paintNotesList() } }
      const nextBtn = root.querySelector('[data-notes-page="next"]')
      if (nextBtn) nextBtn.onclick = () => { if (state.notesPage < state.notesTotalPages - 1) { state.notesPage++; paintNotesList() } }
      root.querySelectorAll('[data-jump-note]').forEach(btn => {
        btn.onclick = () => {
          const mark = state.bookmarks.find(b => b.id === btn.dataset.jumpNote)
          if (!mark) return
          const taskId = mark.source?.id || state.library.documents?.find(d => d.documentId === mark.documentId)?.id
          if (!taskId) return showToast('未找到书籍')
          openBook(taskId, mark.selector?.startBlockId || '', mark.selector?.view || 'translation')
        }
      })
      root.querySelectorAll('[data-del-note]').forEach(btn => {
        btn.onclick = async () => {
          const id = btn.dataset.delNote
          const mark = state.bookmarks.find(b => b.id === id)
          try {
            await readerApi.postBookmarkAction(state.settings, { remove: id })
          } catch (err) {
            if (err?.status !== 404) { showToast(err?.message || '删除失败'); return }
          }
          state.bookmarks = state.bookmarks.filter(b => b.id !== id)
          await offlineDb.saveBookmarks(state.bookmarks)
          const taskId = mark?.source?.id || state.library.documents?.find(d => d.documentId === mark?.documentId)?.id
          if (taskId) {
            const cached = await offlineDb.getMarks(taskId).catch(() => [])
            if (Array.isArray(cached) && cached.some(m => m.id === id)) {
              await offlineDb.saveMarks(taskId, cached.filter(m => m.id !== id)).catch(() => {})
            }
          }
          showToast('已删除')
          render()
        }
      })
    }
    bindNotesResults()
    const ns = appEl.querySelector('[data-act="search-notes"]')
    if (ns) ns.oninput = () => { state.noteSearch = ns.value; state.notesPage = 0; paintNotesList() }
    const nd = appEl.querySelector('[data-act="filter-note-doc"]')
    if (nd) nd.onchange = () => { state.noteDocFilter = nd.value; state.notesPage = 0; paintNotesList() }
  } else if (state.tab === 'cloud') {
    cloudPanel.bind(appEl)
  } else if (state.tab === 'settings') {
    bindConnectionCard(appEl, {
      state,
      readerApi,
      updateSettings,
      performSync,
      showToast,
      render,
      bindDownloadActions,
      onLanConnected: async () => {
        if (state.syncing || state.settings?.syncIncludePdfs) {
          await performSync(false, { includePdfs: true, preempt: true })
        }
      },
    })
    appEl.querySelectorAll('[data-settings-sec]').forEach(btn => {
      btn.onclick = () => { state.settingsSection = btn.dataset.settingsSec; render() }
    })
    appEl.querySelectorAll('[data-set-theme]').forEach(btn => {
      btn.onclick = async () => {
        const theme = btn.dataset.setTheme
        await updateSettings({
          theme,
          deviceMode: theme === 'eink' ? 'eink' : state.settings.deviceMode === 'eink' ? 'phone' : state.settings.deviceMode,
        })
        render()
      }
    })
    appEl.querySelectorAll('[data-set-font]').forEach(btn => {
      btn.onclick = async () => {
        await updateSettings({ fontFamily: btn.dataset.setFont })
        render()
      }
    })
    appEl.querySelectorAll('[data-set-turn]').forEach(btn => {
      btn.onclick = async () => {
        const m = btn.dataset.setTurn
        if (m === 'scroll') await updateSettings({ pageMode: 'scroll' })
        else await updateSettings({ pageMode: 'paginated', pageTransition: m })
        render()
      }
    })
    appEl.querySelectorAll('[data-devmode]').forEach(btn => {
      btn.onclick = async () => {
        const presets = {
          'eink-stylus': [{ deviceMode: 'eink', theme: 'eink', fontWeight: 500, tapZoneMode: 'keysOnly', showPageTurnBar: true }, 'N10 笔控'],
          eink: [{ deviceMode: 'eink', theme: 'eink', fontWeight: 500, tapZoneMode: 'classic', showPageTurnBar: false }, '墨水屏'],
          phone: [{ deviceMode: 'phone', theme: 'paper', pageTransition: 'curl', tapZoneMode: 'ergonomic', showPageTurnBar: false }, '手机'],
        }
        const [patch, msg] = presets[btn.dataset.devmode] || presets.phone
        await updateSettings({ ...patch, columnLayout: 'auto', bilingualLayout: 'auto' })
        showToast(msg); render()
      }
    })
    appEl.querySelectorAll('[data-set-col]').forEach(btn => { btn.onclick = async () => { await updateSettings({ columnLayout: btn.dataset.setCol }); render() } })
    appEl.querySelectorAll('[data-set-bi]').forEach(btn => { btn.onclick = async () => { await updateSettings({ bilingualLayout: btn.dataset.setBi }); render() } })
    appEl.querySelectorAll('[data-set-tap]').forEach(btn => {
      btn.onclick = async () => {
        await updateSettings({ tapZoneMode: btn.dataset.setTap, showPageTurnBar: btn.dataset.setTap === 'keysOnly' ? true : state.settings.showPageTurnBar })
        render()
      }
    })
    appEl.querySelectorAll('[data-capture]').forEach(btn => {
      btn.onclick = async () => {
        const dir = btn.dataset.capture
        if (state.keyCaptureTarget === dir) {
          state.keyCaptureTarget = null
          await nativeBridge.stopKeyCapture()
        } else {
          state.keyCaptureTarget = dir
          await nativeBridge.startKeyCapture()
        }
        render()
      }
    })
  }
}

async function handleCapturedKey(codeOrName) {
  if (!state.keyCaptureTarget) return
  const targetField = state.keyCaptureTarget === 'prev' ? 'prevKeys' : 'nextKeys'
  const current = state.settings[targetField] ?? []
  if (!current.includes(codeOrName)) {
    await updateSettings({ [targetField]: [...current, codeOrName] })
  }
  state.keyCaptureTarget = null
  await nativeBridge.stopKeyCapture()
  showToast(`已绑定 ${codeOrName}`)
  render()
}

function stepShellPage(dir) {
  if (state.reader) return false
  if (state.tab === 'shelf') {
    if (dir === 'prev' && state.shelfPage > 0) { state.shelfPage--; render(); return true }
    if (dir === 'next' && state.shelfPage < state.shelfTotalPages - 1) { state.shelfPage++; render(); return true }
  } else if (state.tab === 'notes') {
    if (dir === 'prev' && state.notesPage > 0) { state.notesPage--; render(); return true }
    if (dir === 'next' && state.notesPage < state.notesTotalPages - 1) { state.notesPage++; render(); return true }
  }
  return false
}

window.addEventListener('keydown', e => {
  if (state.keyCaptureTarget) {
    e.preventDefault()
    void handleCapturedKey(e.key || e.keyCode)
    return
  }
  if (!state.reader && state.settings) {
    const isPrev = state.settings.prevKeys?.includes(e.key) || state.settings.prevKeys?.includes(e.keyCode)
    const isNext = state.settings.nextKeys?.includes(e.key) || state.settings.nextKeys?.includes(e.keyCode)
    if (isPrev && stepShellPage('prev')) e.preventDefault()
    else if (isNext && stepShellPage('next')) e.preventDefault()
  }
})

window.addEventListener('reader:key-captured', e => {
  if (state.keyCaptureTarget && e.detail?.keyCode != null) {
    void handleCapturedKey(e.detail.keyCode)
  }
})

window.addEventListener('reader:physical-key', e => {
  if (state.reader) return
  if (e.detail?.direction === 'prev' || e.detail?.direction === 'next') {
    stepShellPage(e.detail.direction)
  }
})

window.addEventListener('online', () => {
  if (state.settings) void readerApi.flushOutbox(state.settings).then(() => refreshLocalState()).then(() => render())
})

let lastBackExitAt = 0
nativeBridge.setBackHandler(() => {
  if (state.reader) return state.reader.handleBack()
  if (state.syncSheetOpen) { state.syncSheetOpen = false; render(); return true }
  if (state.openingId) { state.openAbortController?.abort(); return true }
  if (state.tab === 'cloud' && cloudPanel.hasOpenDetail()) { cloudPanel.closeDetail(); render(); return true }
  if (state.tab !== 'shelf') { if (state.tab === 'cloud') cloudPanel.stopStream(); state.tab = 'shelf'; render(); return true }
  if (state.searchQuery || state.selectedFolder !== 'all') {
    state.searchQuery = ''
    state.libSearch = { loading: false, query: '', data: null, timer: null, ctrl: null }
    state.selectedFolder = 'all'
    state.shelfPage = 0
    render()
    return true
  }
  const now = Date.now()
  if (now - lastBackExitAt < 1800) return false
  lastBackExitAt = now
  showToast('再按一次退出')
  return true
})

async function bootstrap() {
  state.settings = await offlineDb.getSettings()
  applyThemeAttributes(state.settings)
  pipelineNotices = startPipelineNoticeWatch({
    getSettings: () => state.settings,
    pull: settings => readerApi.pullPipelineNotices(settings),
    notify: payload => nativeBridge.notify(payload),
    ensurePermission: () => nativeBridge.requestNotifications(),
    isNative: () => nativeBridge.isNative(),
    onUnavailable: () => {},
  })
  await refreshLocalState()
  render()
  if (state.settings.serverUrl || !nativeBridge.isNative()) {
    // Startup silent sync pulls lightweight MD/progress/notes only so slow Cloud PDF never hijacks LAN fast-transfer
    void performSync(true, { includePdfs: false })
    void cloudPanel.refreshTasks({ silent: true })
  }
}

bootstrap()
