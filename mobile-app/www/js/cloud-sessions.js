import { escapeHtml } from './reading-core.js'

const ROLE_LABELS = {
  all: '全部',
  orchestrator: '编排',
  worker: '转写',
  linguagacha: '翻译',
  review: '审校',
}

const STATE_LABELS = {
  running: '运行中',
  idle: '已完成',
  queued: '待启动',
  blocked: '阻断',
  paused: '已暂停',
  interrupted: '待恢复',
}

const KIND_LABELS = {
  book: '整书',
  paper: '论文',
  chapter: '章节',
  collection: '合集',
}

function fmtTime(iso) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleTimeString('zh-CN', { hour12: false })
  } catch {
    return ''
  }
}

const STAGE_LABELS = {
  inspect: '输入检查',
  normalize: '范围布局',
  images: '生成页图',
  prepare: '结构准备',
  transcribe: '视觉转写',
  verify: '章节校验',
  assemble: '整书装配',
  glossary: '术语分析',
  lgProject: '翻译准备',
  translate: '段落翻译',
  translationCheck: '译文校验',
  review: '联合审校',
  publish: '发布',
}

function stageLabel(stage) {
  return STAGE_LABELS[stage] || stage || '—'
}

function progressSummary(t) {
  const parts = []
  if (t.transcriptionProgress?.total) {
    const tp = t.transcriptionProgress
    const pct = tp.percent ?? Math.min(100, Math.round(((tp.completed ?? 0) / tp.total) * 100))
    parts.push(`转写 ${tp.completed ?? 0}/${tp.total} 页(${pct}%)`)
    if (Array.isArray(tp.active) && tp.active.length) {
      parts.push(`正在处理第 ${tp.active.map(p => p.page).join('、')} 页`)
    }
  }
  if (t.glossaryProgress?.stats?.total) {
    parts.push(`术语 ${t.glossaryProgress.stats.completed ?? 0}/${t.glossaryProgress.stats.total}`)
  }
  if (t.translationProgress?.run_progress?.total_line) {
    const rp = t.translationProgress.run_progress
    parts.push(`翻译 ${rp.line ?? 0}/${rp.total_line} 块`)
  }
  if (t.reviewProgress?.totalPackets) {
    parts.push(`审校 ${t.reviewProgress.completedPackets ?? 0}/${t.reviewProgress.totalPackets} 包`)
  }
  return parts.join(' · ')
}

export class CloudSessionsPanel {
  constructor({ readerApi, getSettings, onOpenBook, showToast, onRenderNeeded }) {
    this.readerApi = readerApi
    this.getSettings = getSettings
    this.onOpenBook = onOpenBook
    this.showToast = showToast
    this.onRenderNeeded = onRenderNeeded

    this.tasks = []
    this.activeCount = 0
    this.loadingList = false
    this.listError = ''

    this.selectedId = ''
    this.liveTask = null
    this.events = []
    this.cursor = null
    this.roleFilter = 'all'
    this.autoScroll = true
    this.connState = 'idle' // idle | connecting | live | reconnecting
    this.connError = ''
    this.traces = {} // requestId -> { open, loading, data, error }

    this._streamCtrl = null
    this._retryTimer = null
    this._streamEpoch = 0
    this._hostEl = null
  }

  hasOpenDetail() {
    return Boolean(this.selectedId)
  }

  closeDetail() {
    this.stopStream()
    this.selectedId = ''
    this.liveTask = null
    this.events = []
    this.cursor = null
    this.traces = {}
    this.connState = 'idle'
    this.connError = ''
  }

  stopStream() {
    this._streamEpoch++
    clearTimeout(this._retryTimer)
    this._retryTimer = null
    this._streamCtrl?.abort()
    this._streamCtrl = null
  }

  async refreshTasks({ silent = false } = {}) {
    const settings = this.getSettings?.()
    if (!settings) return
    if (!silent) {
      this.loadingList = true
      this.listError = ''
      this._repaint()
    }
    try {
      const data = await this.readerApi.listCloudLiveTasks(settings)
      this.tasks = Array.isArray(data?.tasks) ? data.tasks : []
      this.activeCount = Number(data?.activeCount ?? 0)
      this.listError = ''
    } catch (err) {
      if (!silent) this.listError = err?.message || '无法读取云端流水线列表'
    } finally {
      this.loadingList = false
      this._repaint()
      if (silent) this.onRenderNeeded?.()
    }
  }

  openTask(taskId) {
    this.stopStream()
    this.selectedId = taskId
    this.liveTask = this.tasks.find(t => t.id === taskId) ?? { id: taskId, name: taskId }
    this.events = []
    this.cursor = null
    this.roleFilter = 'all'
    this.traces = {}
    this.connError = ''
    this._repaint()
    void this._connectStream(this._streamEpoch)
  }

  async _connectStream(epoch) {
    if (epoch !== this._streamEpoch || !this.selectedId) return
    const settings = this.getSettings?.()
    if (!settings) return
    this.connState = 'connecting'
    this.connError = ''
    this._repaintLiveHeader()

    const ctrl = new AbortController()
    this._streamCtrl = ctrl
    try {
      const res = await this.readerApi.openCloudTaskStream(settings, this.selectedId, {
        cursor: this.cursor,
        signal: ctrl.signal,
      })
      if (epoch !== this._streamEpoch) return
      if (!res.ok) {
        let msg = `实时会话连接失败 (${res.status})`
        try { const j = await res.json(); if (j?.error) msg = j.error } catch {}
        throw new Error(msg)
      }
      this.connState = 'live'
      this._repaintLiveHeader()

      const reader = res.body?.getReader()
      if (!reader) throw new Error('当前环境不支持 SSE 流式读取')
      const decoder = new TextDecoder()
      let buf = ''
      let evName = 'message'
      let dataLines = []

      const flush = () => {
        if (!dataLines.length) return
        const raw = dataLines.join('\n')
        dataLines = []
        let parsed
        try { parsed = JSON.parse(raw) } catch { return }
        if (evName === 'snapshot') {
          if (parsed.task) this.liveTask = parsed.task
          if (typeof parsed.cursor === 'number') this.cursor = parsed.cursor
          if (Array.isArray(parsed.events)) {
            if (parsed.reset || !this.events.length) {
              this.events = parsed.events.slice(-400)
            } else {
              const seen = new Set(this.events.map(x => x.id))
              for (const item of parsed.events) {
                if (item?.id && !seen.has(item.id)) {
                  seen.add(item.id)
                  this.events.push(item)
                }
              }
              if (this.events.length > 400) this.events = this.events.slice(-400)
            }
          }
          this._repaint()
        } else if (evName === 'log') {
          if (typeof parsed.cursor === 'number') this.cursor = parsed.cursor
          if (parsed.event?.id && !this.events.some(x => x.id === parsed.event.id)) {
            this.events.push(parsed.event)
            if (this.events.length > 400) this.events = this.events.slice(-400)
            this._repaintFeed()
          }
        } else if (evName === 'task' && parsed.task) {
          this.liveTask = { ...(this.liveTask ?? {}), ...parsed.task }
          this._repaintLiveHeader()
        }
        evName = 'message'
      }

      while (epoch === this._streamEpoch) {
        const { value, done } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        let nl
        while ((nl = buf.indexOf('\n')) !== -1) {
          const line = buf.slice(0, nl).replace(/\r$/, '')
          buf = buf.slice(nl + 1)
          if (!line) flush()
          else if (line.startsWith('event:')) evName = line.slice(6).trim()
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
        }
      }
    } catch (err) {
      if (epoch !== this._streamEpoch) return
      this.connState = 'reconnecting'
      this.connError = err?.message || '连接已断开，正在重连...'
      this._repaintLiveHeader()
    }
    if (epoch === this._streamEpoch && this.selectedId) {
      this._retryTimer = setTimeout(() => { void this._connectStream(epoch) }, 3000)
    }
  }

  async toggleTrace(requestId) {
    if (!requestId || !this.selectedId) return
    const cur = this.traces[requestId]
    if (cur?.open) {
      this.traces[requestId] = { ...cur, open: false }
      this._repaintFeed()
      return
    }
    if (cur?.data) {
      this.traces[requestId] = { ...cur, open: true }
      this._repaintFeed()
      return
    }
    this.traces[requestId] = { open: true, loading: true }
    this._repaintFeed()
    try {
      const data = await this.readerApi.getCloudTaskTrace(this.getSettings(), this.selectedId, requestId)
      this.traces[requestId] = { open: true, loading: false, data }
    } catch (err) {
      this.traces[requestId] = { open: true, loading: false, error: err?.message || '读取请求详情失败' }
    }
    this._repaintFeed()
  }

  renderHtml() {
    return `<div id="wr-cloud-host">${this._innerHtml()}</div>`
  }

  _innerHtml() {
    if (this.selectedId) return this._renderDetailHtml()
    return this._renderListHtml()
  }

  _renderListHtml() {
    const cards = this.tasks.length
      ? this.tasks.map(t => {
          const isRunning = t.state === 'running' || t.autoChaining
          const prog = progressSummary(t)
          const badgeCls = isRunning ? 'is-running' : t.publishedOnCloud ? 'is-ok' : t.state === 'blocked' ? 'is-err' : ''
          const badgeText = isRunning ? '● 运行中' : t.publishedOnCloud ? '✓ 已发布' : (STATE_LABELS[t.state] || t.state || '空闲')
          return `
            <div class="wr-card wr-cloudTaskCard">
              <div class="wr-cloudCardHead">
                <div class="wr-cloudCardTitle">${escapeHtml(t.name || t.id)}</div>
                <span class="wr-cloudBadge ${badgeCls}">${escapeHtml(badgeText)}</span>
              </div>
              <div class="wr-cloudCardMeta">
                ${escapeHtml(KIND_LABELS[t.kind] || t.kind || '')} · 阶段：${escapeHtml(stageLabel(t.stage))}${prog ? ` · ${escapeHtml(prog)}` : ''}
              </div>
              ${t.message ? `<div class="wr-cloudCardMsg">${escapeHtml(t.message)}</div>` : ''}
              <div class="wr-cloudCardActions">
                <button type="button" class="wr-btnPrimary" data-cloud-open="${escapeHtml(t.id)}">⚡ 查看实时会话</button>
                ${t.publishedOnCloud ? `<button type="button" class="wr-btnGhost" data-cloud-read="${escapeHtml(t.id)}">立即阅读</button>` : ''}
              </div>
            </div>
          `
        }).join('')
      : `<div class="wr-empty">${this.loadingList ? '正在加载云端任务...' : '云服务器暂无流水线任务。<br/>在电脑端新建或切换任务为「☁ 云服务端」后，可在此实时查看执行会话。'}</div>`

    return `
      <div class="wr-card" style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <div>
          <h3 class="wr-cardTitle" style="margin-bottom:2px;">☁ 云端流水线会话</h3>
          <div style="font-size:12px;color:var(--fg-muted);">只读实时查看云端转写、翻译与审校进度</div>
        </div>
        <button type="button" class="wr-btnGhost" data-cloud-refresh>${this.loadingList ? '刷新中...' : '↻ 刷新'}</button>
      </div>
      ${this.listError ? `<div class="wr-card" style="border-color:#ef4444;color:#dc2626;font-size:13px;">${escapeHtml(this.listError)}</div>` : ''}
      ${cards}
    `
  }

  _renderLiveHeaderHtml() {
    const t = this.liveTask ?? {}
    const connText = this.connState === 'live' ? '● 实时连接' : this.connState === 'reconnecting' ? '↻ 重连中' : '连接中...'
    const connCls = this.connState === 'live' ? 'is-running' : 'is-warn'
    const prog = progressSummary(t)
    return `
      <div class="wr-cloudCardHead" style="margin-bottom:6px;">
        <button type="button" class="wr-btnGhost" data-cloud-back style="padding:4px 10px;font-size:12px;">← 返回列表</button>
        <span class="wr-cloudBadge ${connCls}">${connText}</span>
      </div>
      <div style="font-weight:700;font-size:15px;margin-bottom:4px;">${escapeHtml(t.name || this.selectedId)}</div>
      <div class="wr-cloudCardMeta">
        状态：${escapeHtml(STATE_LABELS[t.state] || t.state || '—')} · 阶段：${escapeHtml(stageLabel(t.stage))}${prog ? ` · ${escapeHtml(prog)}` : ''}
      </div>
      ${t.message ? `<div class="wr-cloudCardMsg" style="margin-top:4px;">${escapeHtml(t.message)}</div>` : ''}
      ${this.connError ? `<div style="margin-top:6px;font-size:12px;color:#dc2626;">${escapeHtml(this.connError)}</div>` : ''}
    `
  }

  _renderFeedItemsHtml() {
    const filtered = this.roleFilter === 'all' ? this.events : this.events.filter(e => e.role === this.roleFilter)
    if (!filtered.length) {
      return '<div class="wr-empty" style="padding:28px 12px;">等待云端输出执行日志...</div>'
    }
    return filtered.map(ev => {
      const tr = ev.requestId ? this.traces[ev.requestId] : null
      let traceHtml = ''
      if (tr?.open) {
        if (tr.loading) {
          traceHtml = '<div class="wr-cloudTrace">正在加载请求证据...</div>'
        } else if (tr.error) {
          traceHtml = `<div class="wr-cloudTrace" style="color:#dc2626;">${escapeHtml(tr.error)}</div>`
        } else if (tr.data) {
          const d = tr.data
          const promptText = d.prompt || (d.messages ?? []).map(m => `[${m.role}${m.imageCount ? ` +${m.imageCount}图` : ''}]\n${m.text}`).join('\n---\n')
          traceHtml = `
            <div class="wr-cloudTrace">
              <div style="font-size:11px;color:var(--fg-muted);margin-bottom:4px;">模型：${escapeHtml(d.model || '—')} · 尝试 ${d.attempts?.length ?? 0} 次${d.usage ? ` · Tokens ${d.usage.inputTokens ?? 0}/${d.usage.outputTokens ?? 0}` : ''}</div>
              ${d.error ? `<div style="color:#dc2626;font-size:12px;margin-bottom:4px;">${escapeHtml(d.error.code || 'ERROR')}: ${escapeHtml(d.error.message || '')}</div>` : ''}
              ${promptText ? `<details><summary>输入提示</summary><pre class="wr-cloudTracePre">${escapeHtml(promptText)}</pre></details>` : ''}
              ${d.response ? `<details open><summary>模型返回</summary><pre class="wr-cloudTracePre">${escapeHtml(d.response)}</pre></details>` : ''}
            </div>
          `
        }
      }
      return `
        <div class="wr-cloudLogItem role-${escapeHtml(ev.role || 'orchestrator')}">
          <div class="wr-cloudLogMeta">
            <strong>${escapeHtml(ROLE_LABELS[ev.role] || ev.role || '系统')}</strong>
            ${ev.stage ? `<span class="wr-syncBadge">${escapeHtml(ev.stage)}</span>` : ''}
            <span>${escapeHtml(fmtTime(ev.time))}</span>
            ${ev.requestId ? `<button type="button" class="wr-cloudTraceBtn" data-cloud-trace="${escapeHtml(ev.requestId)}">${tr?.open ? '收起详情' : '请求详情'}</button>` : ''}
          </div>
          <pre class="wr-cloudLogText">${escapeHtml(ev.text || '')}</pre>
          ${traceHtml}
        </div>
      `
    }).join('')
  }

  _renderDetailHtml() {
    const roleBtns = Object.entries(ROLE_LABELS).map(([k, label]) => (
      `<button type="button" class="wr-segBtn ${this.roleFilter === k ? 'active' : ''}" data-cloud-role="${k}">${label}</button>`
    )).join('')
    return `
      <div class="wr-card" id="wr-cloud-live-head">${this._renderLiveHeaderHtml()}</div>
      <div class="wr-cloudToolbar">
        <div class="wr-segGroup" style="flex-wrap:wrap;">${roleBtns}</div>
        <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;color:var(--fg-muted);">
          <input type="checkbox" data-cloud-autoscroll ${this.autoScroll ? 'checked' : ''} />自动滚底
        </label>
      </div>
      <div class="wr-cloudFeed" id="wr-cloud-feed">${this._renderFeedItemsHtml()}</div>
    `
  }

  bind(root) {
    this._hostEl = root?.querySelector('#wr-cloud-host') ?? null
    if (!this._hostEl) return
    this._bindEvents()
  }

  _repaint() {
    if (!this._hostEl || !this._hostEl.isConnected) return
    this._hostEl.innerHTML = this._innerHtml()
    this._bindEvents()
    this._scrollToBottom()
  }

  _repaintLiveHeader() {
    const head = this._hostEl?.querySelector('#wr-cloud-live-head')
    if (!head) return
    head.innerHTML = this._renderLiveHeaderHtml()
    head.querySelector('[data-cloud-back]')?.addEventListener('click', () => {
      this.closeDetail()
      this._repaint()
      void this.refreshTasks()
    })
  }

  _repaintFeed() {
    const feed = this._hostEl?.querySelector('#wr-cloud-feed')
    if (!feed) return
    feed.innerHTML = this._renderFeedItemsHtml()
    this._bindTraceButtons(feed)
    this._scrollToBottom()
  }

  _scrollToBottom() {
    if (!this.autoScroll) return
    const feed = this._hostEl?.querySelector('#wr-cloud-feed')
    if (feed) feed.scrollTop = feed.scrollHeight
  }

  _bindTraceButtons(scope) {
    scope?.querySelectorAll('[data-cloud-trace]').forEach(btn => {
      btn.onclick = () => { void this.toggleTrace(btn.dataset.cloudTrace) }
    })
  }

  _bindEvents() {
    const host = this._hostEl
    if (!host) return
    host.querySelector('[data-cloud-refresh]')?.addEventListener('click', () => { void this.refreshTasks() })
    host.querySelectorAll('[data-cloud-open]').forEach(btn => {
      btn.onclick = () => this.openTask(btn.dataset.cloudOpen)
    })
    host.querySelectorAll('[data-cloud-read]').forEach(btn => {
      btn.onclick = () => {
        this.stopStream()
        this.onOpenBook?.(btn.dataset.cloudRead)
      }
    })
    host.querySelector('[data-cloud-back]')?.addEventListener('click', () => {
      this.closeDetail()
      this._repaint()
      void this.refreshTasks()
    })
    host.querySelectorAll('[data-cloud-role]').forEach(btn => {
      btn.onclick = () => {
        this.roleFilter = btn.dataset.cloudRole
        this._repaint()
      }
    })
    const autoBox = host.querySelector('[data-cloud-autoscroll]')
    if (autoBox) {
      autoBox.onchange = () => {
        this.autoScroll = autoBox.checked
        this._scrollToBottom()
      }
    }
    this._bindTraceButtons(host)
  }
}
