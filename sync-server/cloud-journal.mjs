import fs from 'node:fs/promises'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { safeText } from '../modules/pipeline/sessions.js'
import { executionEvents } from '../modules/pipeline/execution-feed.js'
import { profileReadiness } from '../modules/pipeline/profile-analysis.js'

const UUID_RE = /^[a-f0-9-]{36}$/i
const MAX_TRACE_TEXT = 24000

const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex')

function sanitizeTraceMessages(messages) {
  if (!Array.isArray(messages)) return []
  return messages.map(m => {
    const blocks = Array.isArray(m.content)
      ? m.content
      : typeof m.content === 'string'
        ? [{ type: 'text', text: m.content }]
        : []
    const textParts = []
    let imageCount = 0
    for (const b of blocks) {
      if (b?.type === 'image') imageCount++
      else if (typeof b?.text === 'string' && b.text) textParts.push(b.text)
    }
    return {
      role: m.role,
      imageCount,
      text: safeText(textParts.join('\n'), 12000),
    }
  })
}

export class CloudSessionJournal {
  constructor(manager) {
    this.manager = manager
    this.queues = new Map()
    this.recordedIds = new Map()
    this.subscribers = new Map()
    this.disposed = false
  }

  _serial(taskId, fn) {
    const next = (this.queues.get(taskId) ?? Promise.resolve()).catch(() => {}).then(fn)
    this.queues.set(taskId, next)
    return next.finally(() => {
      if (this.queues.get(taskId) === next) this.queues.delete(taskId)
    })
  }

  _seenSet(taskId) {
    let set = this.recordedIds.get(taskId)
    if (!set) {
      set = new Set()
      this.recordedIds.set(taskId, set)
    }
    return set
  }

  subscribe(taskId, listener) {
    let set = this.subscribers.get(taskId)
    if (!set) {
      set = new Set()
      this.subscribers.set(taskId, set)
    }
    set.add(listener)
    return () => {
      set.delete(listener)
      if (!set.size) this.subscribers.delete(taskId)
    }
  }

  _broadcast(taskId, payload) {
    const set = this.subscribers.get(taskId)
    if (!set?.size) return
    for (const fn of [...set]) {
      try { fn(payload) } catch {}
    }
  }

  notifyTask(taskId, snapshot) {
    if (this.disposed || !taskId) return
    this._broadcast(taskId, { type: 'task', task: snapshot })
  }

  async record(t, role, key, text, meta = {}) {
    if (this.disposed || !t?.id) return
    const taskId = t.id
    return this._serial(taskId, async () => {
      const eventId = digest([taskId, role, key])
      const seen = this._seenSet(taskId)
      if (seen.has(eventId)) return
      if (seen.size > 4000) seen.clear()
      seen.add(eventId)

      const dir = this.manager.dir(taskId)
      await fs.mkdir(dir, { recursive: true })
      const file = path.join(dir, 'execution-events.jsonl')
      const entry = {
        id: eventId,
        time: new Date().toISOString(),
        role: role || 'orchestrator',
        stage: meta.stage ?? t.stage ?? '',
        ...(meta.requestId ? { requestId: meta.requestId } : {}),
        ...(meta.model ? { model: meta.model } : {}),
        text: safeText(text, 16000),
      }
      await fs.appendFile(file, JSON.stringify(entry) + '\n', { mode: 0o600 })
      const st = await fs.stat(file).catch(() => null)
      this._broadcast(taskId, { type: 'log', event: entry, cursor: st?.size ?? 0 })
    })
  }

  async observe(t) {
    if (this.disposed || !t?.id) return
    const state = {
      state: t.state,
      stage: t.stage,
      message: t.message,
      stages: t.stages,
      profile: t.profileAnalysis
        ? { status: t.profileAnalysis.status, model: t.profileAnalysis.model, ...profileReadiness(t) }
        : null,
      glossary: t.glossaryProgress ?? null,
      translation: t.translationProgress ?? null,
      review: t.reviewProgress
        ? {
            status: t.reviewProgress.status,
            currentPacket: t.reviewProgress.currentPacket,
            completedPackets: t.reviewProgress.completedPackets,
            totalPackets: t.reviewProgress.totalPackets,
            lastEvent: t.reviewProgress.events?.at(-1)?.text ?? '',
          }
        : null,
    }
    await this.record(
      t,
      'orchestrator',
      'state:' + digest({ state: state.state, stage: state.stage, message: state.message }),
      `阶段：${t.stage || 'queued'} · 状态：${t.state}\n${t.message ?? ''}`,
      { stage: t.stage },
    )
    if (state.glossary) {
      const stats = state.glossary.stats
      const desc = stats
        ? `术语${state.glossary.phase === 'consolidation' ? '归并' : '分析'}进度：${stats.completed ?? 0}/${stats.total ?? 0}（待处理 ${stats.pending ?? 0}，失败 ${stats.failed ?? 0}）`
        : `术语状态：${state.glossary.status ?? ''}`
      await this.record(t, 'linguagacha', 'glossary:' + digest(state.glossary), desc, { stage: 'glossary' })
    }
    if (state.translation) {
      const rp = state.translation.run_progress
      const desc = rp
        ? `翻译进度：${rp.line ?? 0}/${rp.total_line ?? 0} 块（异常 ${rp.error_line ?? 0}）`
        : `翻译状态：${state.translation.status ?? ''}`
      await this.record(t, 'linguagacha', 'translation:' + digest(state.translation), desc, { stage: 'translate' })
    }
    if (state.review) {
      const r = state.review
      const desc = `审校分包：${r.completedPackets ?? 0}/${r.totalPackets ?? 0}${r.currentPacket ? ` · 当前包 ${r.currentPacket}` : ''} · ${r.status ?? ''}${r.lastEvent ? `\n${r.lastEvent}` : ''}`
      await this.record(t, 'review', 'review:' + digest(r), desc, { stage: 'review' })
    }
    this.notifyTask(t.id, {
      id: t.id,
      name: t.name,
      kind: t.kind,
      state: t.state,
      stage: t.stage,
      message: t.message,
      stages: t.stages,
      glossaryProgress: t.glossaryProgress ?? null,
      translationProgress: t.translationProgress ?? null,
      reviewProgress: t.reviewProgress ?? null,
      publication: t.publication ? { published: Boolean(t.publication.published), publishedAt: t.publication.publishedAt ?? null } : null,
      updatedAt: t.updatedAt,
    })
  }

  async ensure(t) {
    return { taskId: t?.id ?? '', sessions: {} }
  }

  async scan() {}

  async attempt(fn) {
    try {
      return await fn()
    } catch {
      return null
    }
  }

  async status(id) {
    const dir = this.manager.dir(id)
    const feed = await executionEvents(dir, null)
    return {
      sessions: {},
      recent: feed.events.slice(-12),
      cursor: feed.cursor,
      error: null,
    }
  }

  async readEvents(taskId, { cursor = null, role = '' } = {}) {
    const dir = this.manager.dir(taskId)
    const feed = await executionEvents(dir, cursor)
    const cleanRole = String(role ?? '').trim()
    const events = cleanRole && cleanRole !== 'all'
      ? feed.events.filter(e => e.role === cleanRole)
      : feed.events
    return {
      events,
      cursor: feed.cursor,
      reset: feed.reset,
    }
  }

  async saveTrace(taskId, record) {
    if (this.disposed || !taskId || !record?.requestId || !UUID_RE.test(String(record.requestId))) return
    const traceDir = path.join(this.manager.dir(taskId), 'cloud-traces')
    await fs.mkdir(traceDir, { recursive: true })
    const sanitized = {
      requestId: record.requestId,
      provider: record.provider ?? '',
      model: record.model ?? record.requested_model ?? '',
      startedAt: record.startedAt ?? null,
      completedAt: record.completedAt ?? null,
      usage: record.usage ?? null,
      attempts: record.attempts ?? [],
      error: record.error ?? null,
      system: record.system ? safeText(record.system, 6000) : '',
      prompt: record.prompt ? safeText(record.prompt, 12000) : '',
      messages: sanitizeTraceMessages(record.messages),
      images: Array.isArray(record.images) ? record.images : [],
      response: record.response ? safeText(record.response, MAX_TRACE_TEXT) : '',
    }
    const file = path.join(traceDir, `${record.requestId}.json`)
    await fs.writeFile(file, JSON.stringify(sanitized) + '\n', { mode: 0o600 })
  }

  async readTrace(taskId, requestId) {
    const rid = String(requestId ?? '').trim()
    if (!UUID_RE.test(rid)) throw new Error('请求追踪编号无效')
    const taskDir = this.manager.dir(taskId)
    const candidates = [
      path.join(taskDir, 'cloud-traces', `${rid}.json`),
      path.join(taskDir, 'harness-requests', `cloud-${rid}.json`),
      path.join(taskDir, 'harness-requests', `harness-${rid}.json`),
    ]
    let raw = null
    for (const candidate of candidates) {
      try {
        raw = JSON.parse(await fs.readFile(candidate, 'utf8'))
        break
      } catch (err) {
        if (err?.code !== 'ENOENT') throw err
      }
    }
    if (!raw) throw Object.assign(new Error('未找到该次模型请求的详细追踪记录'), { status: 404 })
    return {
      requestId: raw.requestId ?? rid,
      provider: raw.provider ?? '',
      model: raw.model ?? raw.requested_model ?? '',
      startedAt: raw.startedAt ?? null,
      completedAt: raw.completedAt ?? null,
      usage: raw.usage ?? null,
      attempts: raw.attempts ?? [],
      error: raw.error ?? null,
      system: raw.system ? safeText(raw.system, 6000) : '',
      prompt: raw.prompt ? safeText(raw.prompt, 12000) : '',
      messages: Array.isArray(raw.messages) && raw.messages[0]?.imageCount !== undefined
        ? raw.messages
        : sanitizeTraceMessages(raw.messages),
      images: Array.isArray(raw.images) ? raw.images : [],
      response: raw.response ? safeText(raw.response, MAX_TRACE_TEXT) : '',
    }
  }

  close() {
    this.disposed = true
    this.subscribers.clear()
  }
}
