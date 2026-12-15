import http from 'node:http'
import fs from 'node:fs/promises'
import path from 'node:path'
import { randomUUID, randomBytes, timingSafeEqual } from 'node:crypto'
import {
  splitModel,
  modelKey,
  modelFailure,
  expectedJsonlineIds,
  expectedGlossaryContracts,
  validateGlossaryJsonlinePass,
  expectedTranslationBlockContracts,
  validateTranslationJsonlinePass,
  extractFinalJsonlinePass,
  isRetryableLeaseError,
  DEFAULT_REQUEST_TIMEOUT_SECONDS,
  DEFAULT_FIRST_HEADER_TIMEOUT_MS,
  DEFAULT_STREAM_IDLE_TIMEOUT_MS,
  DEFAULT_LEASE_MAX_ATTEMPTS,
  DEFAULT_LEASE_RETRY_DELAY_MS,
} from '../modules/pipeline/harness-models.js'

const SSE_HEADER_FLUSH_MS = 5000
const SSE_KEEPALIVE_MS = 15_000
const ALLOWED_PROTOCOLS = new Set(['openai', 'anthropic', 'gemini'])

const DEFAULT_BASE_URLS = {
  openai: 'https://api.openai.com/v1',
  anthropic: 'https://api.anthropic.com/v1',
  gemini: 'https://generativelanguage.googleapis.com/v1beta',
}

function sleepAbortable(ms, signal) {
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(Object.assign(new Error('Request aborted'), { code: 'ABORTED' }))
    let done = false
    const onAbort = () => {
      if (done) return
      done = true
      clearTimeout(timer)
      reject(Object.assign(new Error('Request aborted'), { code: 'ABORTED' }))
    }
    const timer = setTimeout(() => {
      if (done) return
      done = true
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    timer.unref?.()
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

export function maskApiKey(key) {
  const s = String(key ?? '').trim()
  if (!s) return ''
  if (s.length <= 10) return `${s.slice(0, 2)}***${s.slice(-2)}`
  return `${s.slice(0, 4)}····${s.slice(-4)}`
}

export function normalizeProviderEntry(raw, fallbackId = '') {
  if (!raw || typeof raw !== 'object') return null
  const id = String(raw.id ?? fallbackId).trim().replace(/[^a-zA-Z0-9._-]/g, '').slice(0, 60)
  if (!id || id === 'agy') return null
  const protocol = ALLOWED_PROTOCOLS.has(String(raw.protocol ?? 'openai').toLowerCase())
    ? String(raw.protocol ?? 'openai').toLowerCase()
    : 'openai'
  const name = String(raw.name ?? id).trim().slice(0, 80) || id
  const baseUrl = String(raw.baseUrl ?? raw.base_url ?? DEFAULT_BASE_URLS[protocol] ?? '')
    .trim()
    .replace(/\/+$/, '')
  const apiKey = String(raw.apiKey ?? raw.api_key ?? '').trim()
  const rawModels = Array.isArray(raw.models)
    ? raw.models
    : typeof raw.models === 'string'
      ? raw.models.split(/[\n,]+/).map(s => s.trim()).filter(Boolean)
      : []

  const seenModels = new Set()
  const models = []
  for (const item of rawModels) {
    const obj = typeof item === 'string' ? { id: item } : item
    if (!obj || typeof obj !== 'object') continue
    const mid = String(obj.id ?? '').trim().slice(0, 120)
    if (!mid || mid.includes(':') || seenModels.has(mid)) continue
    seenModels.add(mid)
    const vision = obj.vision !== undefined
      ? Boolean(obj.vision)
      : Array.isArray(obj.inputModalities)
        ? obj.inputModalities.includes('image')
        : true
    const pdf = obj.pdf !== undefined
      ? Boolean(obj.pdf)
      : Array.isArray(obj.inputModalities)
        ? obj.inputModalities.some(m => m === 'pdf' || m === 'application/pdf')
        : false
    const inputModalities = ['text']
    if (vision) inputModalities.push('image')
    if (pdf) inputModalities.push('pdf')
    models.push({
      id: mid,
      name: String(obj.name ?? mid).trim().slice(0, 120) || mid,
      inputModalities,
      defaultMaxTokens: Number.isFinite(Number(obj.defaultMaxTokens)) && Number(obj.defaultMaxTokens) > 0
        ? Number(obj.defaultMaxTokens)
        : 32768,
      context: {
        contextWindow: Number.isFinite(Number(obj.contextWindow)) && Number(obj.contextWindow) > 0
          ? Number(obj.contextWindow)
          : 200000,
      },
      reasoning: obj.reasoning ?? null,
    })
  }
  return {
    id,
    name,
    protocol,
    baseUrl,
    apiKey,
    enabled: raw.enabled !== false,
    models,
  }
}

export function providersFromEnv(env = process.env) {
  const out = []
  if (env.CLOUD_LLM_PROVIDERS_JSON) {
    try {
      const parsed = JSON.parse(env.CLOUD_LLM_PROVIDERS_JSON)
      if (Array.isArray(parsed)) {
        for (const p of parsed) {
          const norm = normalizeProviderEntry(p)
          if (norm) out.push(norm)
        }
      }
    } catch {}
  }
  if (env.CLOUD_OPENAI_API_KEY) {
    const norm = normalizeProviderEntry({
      id: 'openai',
      name: env.CLOUD_OPENAI_NAME || 'OpenAI Compatible',
      protocol: 'openai',
      baseUrl: env.CLOUD_OPENAI_BASE_URL || DEFAULT_BASE_URLS.openai,
      apiKey: env.CLOUD_OPENAI_API_KEY,
      models: env.CLOUD_OPENAI_MODELS || 'gpt-4.1,gpt-4o',
    })
    if (norm && !out.some(x => x.id === norm.id)) out.push(norm)
  }
  if (env.CLOUD_ANTHROPIC_API_KEY) {
    const norm = normalizeProviderEntry({
      id: 'anthropic',
      name: env.CLOUD_ANTHROPIC_NAME || 'Anthropic',
      protocol: 'anthropic',
      baseUrl: env.CLOUD_ANTHROPIC_BASE_URL || DEFAULT_BASE_URLS.anthropic,
      apiKey: env.CLOUD_ANTHROPIC_API_KEY,
      models: env.CLOUD_ANTHROPIC_MODELS || 'claude-sonnet-4-20250514',
    })
    if (norm && !out.some(x => x.id === norm.id)) out.push(norm)
  }
  if (env.CLOUD_GEMINI_API_KEY) {
    const norm = normalizeProviderEntry({
      id: 'gemini',
      name: env.CLOUD_GEMINI_NAME || 'Google Gemini',
      protocol: 'gemini',
      baseUrl: env.CLOUD_GEMINI_BASE_URL || DEFAULT_BASE_URLS.gemini,
      apiKey: env.CLOUD_GEMINI_API_KEY,
      models: env.CLOUD_GEMINI_MODELS || 'gemini-2.5-pro,gemini-2.5-flash',
    })
    if (norm && !out.some(x => x.id === norm.id)) out.push(norm)
  }
  return out
}

function buildGlossaryRetryHint(contracts, check) {
  const details = check.issues.map(i => `- ${i.detail}`).join('\n')
  const examples = [...contracts.values()]
    .slice(0, 3)
    .map(c => JSON.stringify({ id: c.id, text: JSON.stringify({ unitId: c.unitId, [c.requiredKey]: [] }) }))
    .join('\n')
  return [
    'Your previous response violated the required terminology JSONLINE schema:',
    details,
    'Do NOT copy or echo the input "passages" or "entries" fields.',
    'Return ONLY the required outer JSONLINE line(s) with the exact outer "id" and inner "unitId", where the inner JSON contains the required "terms" (for analysis) or "groups" (for consolidation) array.',
    examples,
  ].join('\n')
}

function buildTranslationBlockRetryHint(check) {
  const details = check.issues.slice(0, 8).map(i => `- ${i.detail}`).join('\n')
  return [
    'Your previous JSONLINE translation violated block-marker alignment:',
    details,
    'Keep every JSONLINE item strictly aligned 1:1 with its own input id. Preserve the EXACT <!--dsh-block:...--> comment(s) that appear in each input item.',
  ].join('\n')
}

function normalizeMessageBlocks(content) {
  if (typeof content === 'string') return [{ type: 'text', text: content }]
  if (!Array.isArray(content)) return [{ type: 'text', text: String(content ?? '') }]
  return content.filter(Boolean).map(b => (
    b.type === 'pdf'
      ? { type: 'file', mediaType: b.mediaType || 'application/pdf', data: b.data, name: b.name }
      : b
  ))
}

function isPdfBlock(b) {
  return Boolean(b && (b.type === 'file' || b.type === 'pdf') && (!b.mediaType || /pdf/i.test(b.mediaType)))
}

function toOpenAiMessages(messages, system) {
  const out = []
  if (system && String(system).trim()) {
    out.push({ role: 'system', content: String(system) })
  }
  for (const m of messages ?? []) {
    const blocks = normalizeMessageBlocks(m.content)
    const hasMedia = blocks.some(b => b.type === 'image' || b.type === 'file')
    if (!hasMedia) {
      out.push({
        role: m.role,
        content: blocks.filter(b => b.type === 'text').map(b => b.text ?? '').join('\n'),
      })
    } else {
      out.push({
        role: m.role,
        content: blocks.map(b => {
          if (b.type === 'image') {
            return {
              type: 'image_url',
              image_url: { url: `data:${b.mediaType || 'image/png'};base64,${b.data}` },
            }
          }
          if (b.type === 'file') {
            return {
              type: 'file',
              file: {
                filename: b.name || 'document.pdf',
                file_data: `data:${b.mediaType || 'application/pdf'};base64,${b.data}`,
              },
            }
          }
          return { type: 'text', text: String(b.text ?? '') }
        }),
      })
    }
  }
  return out
}

function toOpenAiResponsesInput(messages) {
  return (messages ?? []).map(m => {
    const role = m.role === 'assistant' ? 'assistant' : 'user'
    const textType = role === 'assistant' ? 'output_text' : 'input_text'
    return {
      role,
      content: normalizeMessageBlocks(m.content).map(b => {
        if (b.type === 'image') {
          return {
            type: 'input_image',
            image_url: `data:${b.mediaType || 'image/png'};base64,${b.data}`,
          }
        }
        if (b.type === 'file') {
          return {
            type: 'input_file',
            filename: b.name || 'document.pdf',
            file_data: `data:${b.mediaType || 'application/pdf'};base64,${b.data}`,
          }
        }
        return { type: textType, text: String(b.text ?? '') }
      }),
    }
  })
}

function toAnthropicMessages(messages) {
  return (messages ?? []).map(m => ({
    role: m.role === 'assistant' ? 'assistant' : 'user',
    content: normalizeMessageBlocks(m.content).map(b => {
      if (b.type === 'image') {
        return {
          type: 'image',
          source: {
            type: 'base64',
            media_type: b.mediaType || 'image/png',
            data: b.data,
          },
        }
      }
      if (b.type === 'file') {
        return {
          type: 'document',
          source: {
            type: 'base64',
            media_type: b.mediaType || 'application/pdf',
            data: b.data,
          },
        }
      }
      return { type: 'text', text: String(b.text ?? '') }
    }),
  }))
}

function toGeminiContents(messages) {
  return (messages ?? []).map(m => ({
    role: m.role === 'assistant' ? 'model' : 'user',
    parts: normalizeMessageBlocks(m.content).map(b => {
      if (b.type === 'image') {
        return {
          inlineData: {
            mimeType: b.mediaType || 'image/png',
            data: b.data,
          },
        }
      }
      if (b.type === 'file') {
        return {
          inlineData: {
            mimeType: b.mediaType || 'application/pdf',
            data: b.data,
          },
        }
      }
      return { text: String(b.text ?? '') }
    }),
  }))
}

async function readSseStream(body, onData, resetIdle) {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      resetIdle()
      buf += decoder.decode(value, { stream: true })
      let nl
      while ((nl = buf.indexOf('\n')) !== -1) {
        const line = buf.slice(0, nl).replace(/\r$/, '')
        buf = buf.slice(nl + 1)
        if (!line || line.startsWith(':')) continue
        if (line.startsWith('data:')) {
          const data = line.slice(5).trim()
          if (!data || data === '[DONE]') continue
          onData(data)
        }
      }
    }
    const tail = buf.trim()
    if (tail.startsWith('data:')) {
      const data = tail.slice(5).trim()
      if (data && data !== '[DONE]') onData(data)
    }
  } finally {
    try { await reader.cancel() } catch {}
  }
}

function classifyHttpError(status, bodyText) {
  const msg = String(bodyText ?? '').slice(0, 1000)
  let code = 'HARNESS_REQUEST_FAILED'
  if (status === 401 || status === 403) code = 'UNAUTHORIZED'
  else if (status === 404) code = 'NOT_FOUND'
  else if (status === 429) code = 'RATE_LIMIT'
  else if (status === 400 && /context|token|length/i.test(msg)) code = 'CONTEXT_WINDOW_EXCEEDED'
  else if (status >= 500 || status === 408) code = 'TRANSPORT'
  return Object.assign(new Error(`Cloud LLM API error (${status}): ${msg || 'request failed'}`), {
    code,
    status,
  })
}

function extraProviderHeaders(provider, sessionId) {
  const headers = {}
  let isOpencode = String(provider?.id ?? '').toLowerCase().startsWith('opencode')
  if (!isOpencode && provider?.baseUrl) {
    try {
      const host = new URL(provider.baseUrl).hostname.toLowerCase()
      if (host === 'opencode.ai' || host.endsWith('.opencode.ai')) isOpencode = true
    } catch {}
  }
  if (isOpencode) {
    const raw = String(sessionId ?? '').trim().replace(/[^a-zA-Z0-9._-]/g, '_')
    headers['x-opencode-session'] = raw || `ses_${randomUUID().replace(/-/g, '')}`
  }
  return headers
}

export class DirectApiModels {
  constructor({ getConfig, fetchImpl = fetch, onLeaseEvent = null } = {}) {
    this.getConfig = getConfig
    this.fetchImpl = fetchImpl
    this.onLeaseEvent = onLeaseEvent
    this.leases = new Set()
    this._quotaCache = new Map()
  }

  async providerQuota(providerId, { force = false } = {}) {
    const id = String(providerId ?? '').trim()
    if (!id) return null
    const cached = this._quotaCache.get(id)
    if (!force && cached && Date.now() - cached.ts < 30_000) return cached.value
    const { providers } = await this._activeProviders()
    const provider = providers.find(p => p.id === id)
    if (!provider || !provider.apiKey) return null
    const isOpencodeGo =
      provider.id.toLowerCase() === 'opencode-go'
      || /opencode\.ai\/inference\/go/i.test(String(provider.baseUrl ?? ''))
    if (!isOpencodeGo) return null
    try {
      const res = await this.fetchImpl('https://opencode.ai/inference/go/v1/usage', {
        method: 'GET',
        headers: {
          authorization: `Bearer ${provider.apiKey}`,
          accept: 'application/json',
          'user-agent': 'opencode/1.0',
        },
        signal: AbortSignal.timeout(8000),
      })
      if (!res.ok) return null
      const data = await res.json().catch(() => null)
      const u = data?.usage
      if (!u || typeof u !== 'object') return null
      const norm = w => w && typeof w === 'object'
        ? { status: String(w.status ?? 'ok'), percent: Number(w.percent ?? 0), resetsAt: w.resetsAt ?? null }
        : null
      const rolling = norm(u.rolling)
      const weekly = norm(u.weekly)
      const monthly = norm(u.monthly)
      const windows = [
        ['rolling', rolling],
        ['weekly', weekly],
        ['monthly', monthly],
      ]
      const hit = windows.find(([, w]) => w && (w.status === 'rate-limited' || w.percent >= 100))
      const value = {
        provider: provider.id,
        supported: true,
        exhausted: Boolean(hit),
        exhaustedWindow: hit ? hit[0] : null,
        resetsAt: hit?.[1]?.resetsAt ?? null,
        rolling,
        weekly,
        monthly,
        fetchedAt: new Date().toISOString(),
      }
      this._quotaCache.set(id, { ts: Date.now(), value })
      return value
    } catch {
      return cached?.value ?? null
    }
  }

  async allProviderQuotas({ force = false } = {}) {
    const { providers } = await this._activeProviders()
    const result = {}
    await Promise.all(
      providers.map(async p => {
        const q = await this.providerQuota(p.id, { force }).catch(() => null)
        if (q) result[p.id] = q
      }),
    )
    return result
  }

  async _activeProviders() {
    const cfg = (await this.getConfig?.()) ?? {}
    const fromConfig = Array.isArray(cfg.providers)
      ? cfg.providers.map(p => normalizeProviderEntry(p)).filter(Boolean)
      : []
    const envList = providersFromEnv()
    const merged = new Map()
    for (const p of envList) merged.set(p.id, p)
    for (const p of fromConfig) merged.set(p.id, p)
    return {
      cfg,
      providers: [...merged.values()].filter(p => p.enabled && p.apiKey && p.models.length > 0),
    }
  }

  async admitContent(content) {
    return normalizeMessageBlocks(content)
  }

  async catalog() {
    const { cfg, providers } = await this._activeProviders()
    const groups = providers.map(p => ({
      id: p.id,
      name: p.name,
      protocol: p.protocol,
      models: p.models.map(m => ({
        id: m.id,
        name: m.name,
        inputModalities: m.inputModalities,
        defaultMaxTokens: m.defaultMaxTokens,
        context: m.context,
        reasoning: m.reasoning,
      })),
    }))
    let def = null
    if (cfg.defaultModel && typeof cfg.defaultModel === 'string') {
      try {
        const parsed = cfg.defaultModel.includes('/')
          ? splitModel(cfg.defaultModel)
          : (() => {
              const i = cfg.defaultModel.indexOf(':')
              return i > 0 ? { provider: cfg.defaultModel.slice(0, i), model: cfg.defaultModel.slice(i + 1) } : null
            })()
        if (parsed && groups.some(g => g.id === parsed.provider && g.models.some(m => m.id === parsed.model))) {
          def = parsed
        }
      } catch {}
    }
    if (!def && groups[0]?.models?.[0]) {
      def = { provider: groups[0].id, model: groups[0].models[0].id }
    }
    return { default: def, groups }
  }

  async workers() {
    const c = await this.catalog()
    return (c.groups ?? []).flatMap(g => g.models.map(m => ({
      id: `${g.id}:${m.id}`,
      provider: g.id,
      model: m.id,
      name: `${g.name} · ${m.name}`,
      reasoning: m.reasoning,
      default: g.id === c.default?.provider && m.id === c.default?.model,
      selectable: true,
      credential: '由云服务器配置',
      timeout: DEFAULT_REQUEST_TIMEOUT_SECONDS,
      connectionVerified: false,
    })))
  }

  async validate(selection, { images = false, pdfs = false } = {}) {
    if (!selection?.provider || !selection?.model) {
      throw Object.assign(new Error('请选择云服务器可用模型'), { code: 'MODEL_NOT_AVAILABLE' })
    }
    const { providers } = await this._activeProviders()
    const provider = providers.find(p => p.id === selection.provider)
    const model = provider?.models.find(m => m.id === selection.model)
    if (!provider || !model) {
      throw Object.assign(
        new Error(`模型 ${selection.provider}/${selection.model} 不在云服务器可用目录中，请先在云端配置`),
        { code: 'MODEL_NOT_AVAILABLE' },
      )
    }
    if (images && model.inputModalities && !model.inputModalities.includes('image')) {
      throw Object.assign(new Error('所选云端模型不支持图像输入'), { code: 'UNSUPPORTED_CONTENT' })
    }
    if (pdfs && (!model.inputModalities || !model.inputModalities.some(m => m === 'pdf' || m === 'application/pdf'))) {
      throw Object.assign(new Error('所选云端模型不支持 PDF 输入'), { code: 'UNSUPPORTED_CONTENT' })
    }
    return {
      provider: provider.id,
      model: model.id,
      inputModalities: model.inputModalities,
      defaultMaxTokens: model.defaultMaxTokens,
      context: model.context,
      reasoning: model.reasoning,
      _providerConfig: provider,
    }
  }

  async _callOpenAiResponses(provider, modelId, { messages, system, maxTokens, reasoningEffort, sessionId, signal, onDelta, onActivity, resetIdle }) {
    const base = provider.baseUrl || DEFAULT_BASE_URLS.openai
    const endpoint = base.endsWith('/responses')
      ? base
      : base.replace(/\/chat\/completions$/, '') + '/responses'
    const payload = {
      model: modelId,
      input: toOpenAiResponsesInput(messages),
      stream: true,
      ...(system && String(system).trim() ? { instructions: String(system) } : {}),
      ...(maxTokens ? { max_output_tokens: maxTokens } : {}),
      ...(reasoningEffort ? { reasoning: { effort: reasoningEffort } } : {}),
    }
    const res = await this.fetchImpl(endpoint, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${provider.apiKey}`,
        ...extraProviderHeaders(provider, sessionId),
      },
      body: JSON.stringify(payload),
      signal,
    })
    if (!res.ok) {
      const errText = await res.text().catch(() => '')
      throw classifyHttpError(res.status, errText)
    }
    const ct = String(res.headers.get('content-type') ?? '').toLowerCase()
    let text = ''
    let usage = null
    let stopReason = null

    if (ct.includes('text/event-stream') && res.body) {
      await readSseStream(res.body, data => {
        let ev
        try { ev = JSON.parse(data) } catch { return }
        if (ev.type === 'error' || ev.error) {
          const err = ev.error ?? ev
          throw Object.assign(new Error(err.message || 'OpenAI Responses stream error'), { code: err.code || 'HARNESS_REQUEST_FAILED' })
        }
        if (ev.type === 'response.output_text.delta' && typeof ev.delta === 'string') {
          text += ev.delta
          onDelta?.(ev.delta)
          if (ev.delta.trim()) onActivity?.({ kind: 'text' })
        } else if ((ev.type === 'response.reasoning_summary_text.delta' || ev.type === 'response.reasoning_text.delta') && typeof ev.delta === 'string') {
          if (ev.delta.trim()) onActivity?.({ kind: 'reasoning' })
        } else if (ev.type === 'response.completed' || ev.type === 'response.incomplete') {
          const resp = ev.response ?? {}
          if (!text && typeof resp.output_text === 'string' && resp.output_text) {
            text = resp.output_text
            onDelta?.(text)
            onActivity?.({ kind: 'text' })
          }
          if (ev.type === 'response.incomplete') {
            stopReason = resp.incomplete_details?.reason || 'incomplete'
          }
          if (resp.usage) {
            usage = {
              inputTokens: resp.usage.input_tokens ?? 0,
              outputTokens: resp.usage.output_tokens ?? 0,
            }
          }
        } else if (ev.type === 'response.failed') {
          const err = ev.response?.error ?? {}
          throw Object.assign(new Error(err.message || 'OpenAI Responses request failed'), { code: err.code || 'HARNESS_REQUEST_FAILED' })
        }
      }, resetIdle)
    } else {
      const data = await res.json()
      resetIdle()
      if (typeof data.output_text === 'string') {
        text = data.output_text
      } else if (Array.isArray(data.output)) {
        text = data.output
          .flatMap(item => Array.isArray(item?.content) ? item.content : [])
          .filter(c => c?.type === 'output_text' && typeof c.text === 'string')
          .map(c => c.text)
          .join('')
      }
      if (text) {
        onDelta?.(text)
        onActivity?.({ kind: 'text' })
      }
      if (data.status === 'incomplete') {
        stopReason = data.incomplete_details?.reason || 'incomplete'
      }
      if (data.usage) {
        usage = {
          inputTokens: data.usage.input_tokens ?? 0,
          outputTokens: data.usage.output_tokens ?? 0,
        }
      }
    }

    if (stopReason === 'max_output_tokens') {
      throw Object.assign(new Error('Upstream output reached max_tokens limit'), { code: 'OUTPUT_LIMIT' })
    }
    if (!text.trim()) {
      throw Object.assign(new Error('Upstream returned an empty response'), { code: 'EMPTY_RESPONSE' })
    }
    return { text, usage }
  }

  async _callOpenAi(provider, modelId, opts) {
    const { messages, system, maxTokens, reasoningEffort, sessionId, signal, onDelta, onActivity, resetIdle, hasPdfs } = opts
    const base = provider.baseUrl || DEFAULT_BASE_URLS.openai
    if (base.endsWith('/responses') || (hasPdfs && !base.endsWith('/chat/completions'))) {
      return this._callOpenAiResponses(provider, modelId, opts)
    }
    const endpoint = base.endsWith('/chat/completions')
      ? base
      : `${base}/chat/completions`
    const payload = {
      model: modelId,
      messages: toOpenAiMessages(messages, system),
      stream: true,
      ...(maxTokens ? { max_tokens: maxTokens } : {}),
      ...(reasoningEffort ? { reasoning_effort: reasoningEffort } : {}),
    }
    const res = await this.fetchImpl(endpoint, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${provider.apiKey}`,
        ...extraProviderHeaders(provider, sessionId),
      },
      body: JSON.stringify(payload),
      signal,
    })
    if (!res.ok) {
      const errText = await res.text().catch(() => '')
      throw classifyHttpError(res.status, errText)
    }
    const ct = String(res.headers.get('content-type') ?? '').toLowerCase()
    let text = ''
    let usage = null
    let finishReason = null

    if (ct.includes('text/event-stream') && res.body) {
      await readSseStream(res.body, data => {
        let parsed
        try { parsed = JSON.parse(data) } catch { return }
        if (parsed.error) {
          throw Object.assign(
            new Error(parsed.error.message || 'Upstream stream error'),
            { code: parsed.error.code || 'HARNESS_REQUEST_FAILED' },
          )
        }
        const choice = parsed.choices?.[0]
        const delta = choice?.delta
        if (typeof delta?.content === 'string' && delta.content) {
          text += delta.content
          onDelta?.(delta.content)
          if (delta.content.trim()) onActivity?.({ kind: 'text' })
        } else if (typeof delta?.reasoning_content === 'string' && delta.reasoning_content) {
          if (delta.reasoning_content.trim()) onActivity?.({ kind: 'reasoning' })
        }
        if (choice?.finish_reason) finishReason = choice.finish_reason
        if (parsed.usage) {
          usage = {
            inputTokens: parsed.usage.prompt_tokens ?? 0,
            outputTokens: parsed.usage.completion_tokens ?? 0,
          }
        }
      }, resetIdle)
    } else {
      const data = await res.json()
      resetIdle()
      const choice = data.choices?.[0]
      const msgContent = choice?.message?.content
      text = typeof msgContent === 'string'
        ? msgContent
        : Array.isArray(msgContent)
          ? msgContent.filter(p => p?.type === 'text').map(p => p.text ?? '').join('')
          : ''
      if (text) {
        onDelta?.(text)
        onActivity?.({ kind: 'text' })
      }
      finishReason = choice?.finish_reason ?? 'stop'
      if (data.usage) {
        usage = {
          inputTokens: data.usage.prompt_tokens ?? 0,
          outputTokens: data.usage.completion_tokens ?? 0,
        }
      }
    }

    if (finishReason === 'length') {
      throw Object.assign(new Error('Upstream output reached max_tokens limit'), { code: 'OUTPUT_LIMIT' })
    }
    if (finishReason === 'content_filter') {
      throw Object.assign(new Error('Provider finish_reason: content_filter'), { code: 'HARNESS_REQUEST_FAILED' })
    }
    if (!text.trim()) {
      throw Object.assign(new Error('Upstream returned an empty response'), { code: 'EMPTY_RESPONSE' })
    }
    return { text, usage }
  }

  async _callAnthropic(provider, modelId, { messages, system, maxTokens, sessionId, signal, onDelta, onActivity, resetIdle }) {
    const base = provider.baseUrl || DEFAULT_BASE_URLS.anthropic
    const endpoint = base.endsWith('/messages')
      ? base
      : base.endsWith('/v1')
        ? `${base}/messages`
        : `${base}/v1/messages`
    const payload = {
      model: modelId,
      max_tokens: maxTokens || 8192,
      stream: true,
      ...(system ? { system: String(system) } : {}),
      messages: toAnthropicMessages(messages),
    }
    const res = await this.fetchImpl(endpoint, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'x-api-key': provider.apiKey,
        'anthropic-version': '2023-06-01',
        ...extraProviderHeaders(provider, sessionId),
      },
      body: JSON.stringify(payload),
      signal,
    })
    if (!res.ok) {
      const errText = await res.text().catch(() => '')
      throw classifyHttpError(res.status, errText)
    }
    const ct = String(res.headers.get('content-type') ?? '').toLowerCase()
    let text = ''
    let usage = { inputTokens: 0, outputTokens: 0 }
    let stopReason = null

    if (ct.includes('text/event-stream') && res.body) {
      await readSseStream(res.body, data => {
        let ev
        try { ev = JSON.parse(data) } catch { return }
        if (ev.type === 'content_block_delta') {
          if (ev.delta?.type === 'text_delta' && typeof ev.delta.text === 'string') {
            text += ev.delta.text
            onDelta?.(ev.delta.text)
            if (ev.delta.text.trim()) onActivity?.({ kind: 'text' })
          } else if (ev.delta?.type === 'thinking_delta') {
            onActivity?.({ kind: 'reasoning' })
          }
        } else if (ev.type === 'message_start' && ev.message?.usage) {
          usage.inputTokens = ev.message.usage.input_tokens ?? usage.inputTokens
        } else if (ev.type === 'message_delta') {
          if (ev.delta?.stop_reason) stopReason = ev.delta.stop_reason
          if (ev.usage?.output_tokens) usage.outputTokens = ev.usage.output_tokens
        } else if (ev.type === 'error') {
          throw Object.assign(new Error(ev.error?.message || 'Anthropic stream error'), { code: 'HARNESS_REQUEST_FAILED' })
        }
      }, resetIdle)
    } else {
      const data = await res.json()
      resetIdle()
      text = (data.content ?? []).filter(b => b.type === 'text').map(b => b.text ?? '').join('')
      if (text) {
        onDelta?.(text)
        onActivity?.({ kind: 'text' })
      }
      stopReason = data.stop_reason ?? 'end_turn'
      if (data.usage) {
        usage = { inputTokens: data.usage.input_tokens ?? 0, outputTokens: data.usage.output_tokens ?? 0 }
      }
    }

    if (stopReason === 'max_tokens') {
      throw Object.assign(new Error('Upstream output reached max_tokens limit'), { code: 'OUTPUT_LIMIT' })
    }
    if (!text.trim()) {
      throw Object.assign(new Error('Upstream returned an empty response'), { code: 'EMPTY_RESPONSE' })
    }
    return { text, usage }
  }

  async _callGemini(provider, modelId, { messages, system, maxTokens, sessionId, signal, onDelta, onActivity, resetIdle }) {
    const base = provider.baseUrl || DEFAULT_BASE_URLS.gemini
    const endpoint = `${base}/models/${encodeURIComponent(modelId)}:streamGenerateContent?alt=sse`
    const payload = {
      contents: toGeminiContents(messages),
      ...(system ? { systemInstruction: { parts: [{ text: String(system) }] } } : {}),
      ...(maxTokens ? { generationConfig: { maxOutputTokens: maxTokens } } : {}),
    }
    const res = await this.fetchImpl(endpoint, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'x-goog-api-key': provider.apiKey,
        ...extraProviderHeaders(provider, sessionId),
      },
      body: JSON.stringify(payload),
      signal,
    })
    if (!res.ok) {
      const errText = await res.text().catch(() => '')
      throw classifyHttpError(res.status, errText)
    }
    const ct = String(res.headers.get('content-type') ?? '').toLowerCase()
    let text = ''
    let usage = null
    let finishReason = null

    const consumeCandidate = obj => {
      const cand = obj?.candidates?.[0]
      for (const part of cand?.content?.parts ?? []) {
        if (part.thought) {
          onActivity?.({ kind: 'reasoning' })
        } else if (typeof part.text === 'string' && part.text) {
          text += part.text
          onDelta?.(part.text)
          if (part.text.trim()) onActivity?.({ kind: 'text' })
        }
      }
      if (cand?.finishReason) finishReason = cand.finishReason
      if (obj?.usageMetadata) {
        usage = {
          inputTokens: obj.usageMetadata.promptTokenCount ?? 0,
          outputTokens: obj.usageMetadata.candidatesTokenCount ?? 0,
        }
      }
    }

    if (ct.includes('text/event-stream') && res.body) {
      await readSseStream(res.body, data => {
        let ev
        try { ev = JSON.parse(data) } catch { return }
        consumeCandidate(ev)
      }, resetIdle)
    } else {
      const data = await res.json()
      resetIdle()
      if (Array.isArray(data)) {
        for (const chunk of data) consumeCandidate(chunk)
      } else {
        consumeCandidate(data)
      }
    }

    if (finishReason === 'MAX_TOKENS') {
      throw Object.assign(new Error('Upstream output reached max_tokens limit'), { code: 'OUTPUT_LIMIT' })
    }
    if (!text.trim()) {
      throw Object.assign(new Error('Upstream returned an empty response'), { code: 'EMPTY_RESPONSE' })
    }
    return { text, usage }
  }

  async generate(selection, {
    messages,
    system,
    maxTokens,
    sessionId,
    signal,
    onDelta,
    onActivity,
    streamIdleTimeoutMs = DEFAULT_STREAM_IDLE_TIMEOUT_MS,
  } = {}) {
    if (signal?.aborted) throw Object.assign(new Error('Request aborted by caller'), { code: 'ABORTED' })
    const hasImages = messages?.some(m => normalizeMessageBlocks(m.content).some(b => b.type === 'image'))
    const hasPdfs = messages?.some(m => normalizeMessageBlocks(m.content).some(isPdfBlock))
    const info = await this.validate(selection, { images: hasImages, pdfs: hasPdfs })
    const provider = info._providerConfig
    const idleMs = streamIdleTimeoutMs === 0 || streamIdleTimeoutMs === null
      ? 0
      : Math.max(1, Number(streamIdleTimeoutMs) || DEFAULT_STREAM_IDLE_TIMEOUT_MS)

    const attemptController = new AbortController()
    const onOuterAbort = () => attemptController.abort(signal?.reason)
    signal?.addEventListener('abort', onOuterAbort, { once: true })

    let idleTimedOut = false
    let idleTimer = null
    let idleError = null
    const resetIdle = () => {
      if (!idleMs || idleTimedOut || signal?.aborted) return
      clearTimeout(idleTimer)
      idleTimer = setTimeout(() => {
        if (signal?.aborted) return
        idleTimedOut = true
        idleError = Object.assign(
          new Error(`Cloud LLM stream idle timeout after ${idleMs}ms`),
          { code: 'STREAM_IDLE_TIMEOUT' },
        )
        attemptController.abort(idleError)
      }, idleMs)
      idleTimer.unref?.()
    }

    try {
      resetIdle()
      const callOpts = {
        messages,
        system,
        maxTokens: maxTokens ?? info.defaultMaxTokens,
        reasoningEffort: selection.reasoningEffort,
        sessionId,
        signal: attemptController.signal,
        onDelta,
        onActivity,
        resetIdle,
        hasPdfs,
      }
      const result = provider.protocol === 'anthropic'
        ? await this._callAnthropic(provider, info.model, callOpts)
        : provider.protocol === 'gemini'
          ? await this._callGemini(provider, info.model, callOpts)
          : await this._callOpenAi(provider, info.model, callOpts)
      return { text: result.text, usage: result.usage, model: modelKey(selection) }
    } catch (error) {
      if (idleTimedOut && !signal?.aborted) throw idleError
      if (signal?.aborted && !error?.code) {
        throw Object.assign(new Error('Request aborted by caller'), { code: 'ABORTED' })
      }
      throw error
    } finally {
      clearTimeout(idleTimer)
      signal?.removeEventListener('abort', onOuterAbort)
    }
  }

  async testProvider(rawProvider) {
    const provider = normalizeProviderEntry(rawProvider)
    if (!provider || !provider.apiKey || !provider.models.length) {
      throw new Error('请填写有效的 Base URL、API Key 及至少一个模型 ID')
    }
    const targetModel = provider.models[0].id
    const started = Date.now()
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 30000)
    timer.unref?.()
    try {
      const callOpts = {
        messages: [{ role: 'user', content: [{ type: 'text', text: 'Reply with OK.' }] }],
        system: 'You are a connectivity test. Reply with OK.',
        maxTokens: 512,
        sessionId: `ses_test_${randomUUID().replace(/-/g, '')}`,
        signal: controller.signal,
        resetIdle: () => {},
      }
      const res = provider.protocol === 'anthropic'
        ? await this._callAnthropic(provider, targetModel, callOpts)
        : provider.protocol === 'gemini'
          ? await this._callGemini(provider, targetModel, callOpts)
          : await this._callOpenAi(provider, targetModel, callOpts)
      return {
        ok: true,
        provider: provider.id,
        model: targetModel,
        latencyMs: Date.now() - started,
        sample: res.text.slice(0, 60),
      }
    } finally {
      clearTimeout(timer)
    }
  }

  async openLease(selections, {
    directory,
    onEvent,
    sessionId = `cloud-paper-reader-${randomUUID()}`,
    headerFlushMs = SSE_HEADER_FLUSH_MS,
    keepaliveMs = SSE_KEEPALIVE_MS,
    streamIdleTimeoutMs = DEFAULT_STREAM_IDLE_TIMEOUT_MS,
    maxAttempts = DEFAULT_LEASE_MAX_ATTEMPTS,
    retryDelayMs = DEFAULT_LEASE_RETRY_DELAY_MS,
  } = {}) {
    const allowed = new Set(selections.map(modelKey))
    for (const s of selections) await this.validate(s)
    const attemptLimit = Math.min(5, Math.max(1, Number(maxAttempts ?? DEFAULT_LEASE_MAX_ATTEMPTS) || DEFAULT_LEASE_MAX_ATTEMPTS))
    const baseRetryDelayMs = Math.max(0, Number(retryDelayMs ?? DEFAULT_LEASE_RETRY_DELAY_MS) || 0)
    const token = randomBytes(32).toString('hex')
    const controllers = new Set()

    const server = http.createServer(async (req, res) => {
      const provided = Buffer.from(String(req.headers.authorization ?? ''))
      const expected = Buffer.from('Bearer ' + token)
      const send = (code, value) => {
        res.writeHead(code, { 'content-type': 'application/json', 'cache-control': 'no-store' })
        res.end(JSON.stringify(value))
      }
      if (provided.length !== expected.length || !timingSafeEqual(provided, expected)) {
        return send(401, { error: { code: 'UNAUTHORIZED' } })
      }
      if (req.method === 'GET' && req.url === '/catalog') {
        try { return send(200, await this.catalog()) } catch { return send(503, { error: { code: 'CATALOG_UNAVAILABLE' } }) }
      }
      if (req.method !== 'POST' || !['/call', '/v1/chat/completions'].includes(req.url)) {
        return send(404, { error: { code: 'NOT_FOUND' } })
      }

      const controller = new AbortController()
      controllers.add(controller)
      res.on('close', () => { if (!res.writableEnded) controller.abort() })
      let timer
      let flushTimer
      let keepaliveTimer
      let record
      let trace
      let sseStarted = false

      const startSse = () => {
        if (sseStarted || res.headersSent || res.writableEnded || controller.signal.aborted) return
        sseStarted = true
        res.writeHead(200, {
          'content-type': 'text/event-stream',
          'cache-control': 'no-store',
          connection: 'keep-alive',
        })
        res.flushHeaders?.()
        res.write(': keepalive\n\n')
        keepaliveTimer = setInterval(() => { if (!res.writableEnded) res.write(': keepalive\n\n') }, keepaliveMs)
        keepaliveTimer.unref?.()
      }

      try {
        let size = 0
        const chunks = []
        for await (const b of req) {
          size += b.length
          if (size > 64 * 1024 * 1024) throw new Error('request too large')
          chunks.push(b)
        }
        const body = JSON.parse(Buffer.concat(chunks).toString())
        const selection = body.provider ? { provider: body.provider, model: body.model } : splitModel(body.model)
        if (!allowed.has(modelKey(selection))) {
          throw Object.assign(new Error('模型不在当前任务授权范围'), { code: 'MODEL_NOT_APPROVED' })
        }
        const approved = selections.find(s => modelKey(s) === modelKey(selection))
        Object.assign(selection, approved)
        const timeout = Math.min(1800, Math.max(1, Number(body.timeout) || DEFAULT_REQUEST_TIMEOUT_SECONDS)) * 1000
        const deadline = Date.now() + timeout
        timer = setTimeout(() => controller.abort(), timeout)

        let messages
        let system
        if (req.url === '/call') {
          const content = [
            { type: 'text', text: String(body.prompt ?? '') },
            ...(body.images ?? []).map(i => ({ type: 'image', mediaType: i.mediaType, data: i.data, name: i.name })),
            ...(body.files ?? body.pdfs ?? []).map(f => ({
              type: 'file',
              mediaType: f.mediaType || 'application/pdf',
              data: f.data,
              name: f.name,
            })),
          ]
          messages = [{ role: 'user', content: await this.admitContent(content) }]
        } else {
          system = body.messages?.filter(m => m.role === 'system' || m.role === 'developer').map(m => m.content).join('\n')
          messages = (body.messages ?? [])
            .filter(m => !['system', 'developer'].includes(m.role))
            .map(m => ({
              role: m.role,
              content: typeof m.content === 'string' ? [{ type: 'text', text: m.content }] : m.content,
            }))
        }

        const expectedIds = req.url === '/v1/chat/completions' ? expectedJsonlineIds(messages) : []
        const glossaryContracts = req.url === '/v1/chat/completions' ? expectedGlossaryContracts(messages) : new Map()
        const translationContracts = req.url === '/v1/chat/completions' && !glossaryContracts.size
          ? expectedTranslationBlockContracts(messages)
          : new Map()

        const safeRecordMessages = (messages ?? []).map(m => ({
          role: m.role,
          content: normalizeMessageBlocks(m.content).map(b => (
            b.type === 'image'
              ? { type: 'image', name: b.name || 'image', mediaType: b.mediaType || 'image/png' }
              : b.type === 'file'
                ? { type: 'file', name: b.name || 'document.pdf', mediaType: b.mediaType || 'application/pdf' }
                : { type: 'text', text: String(b.text ?? '').slice(0, 12000) }
          )),
        }))
        const rawFiles = body.files ?? body.pdfs ?? []
        record = {
          requestId: randomUUID(),
          sessionId,
          route: req.url,
          provider: selection.provider,
          requested_model: selection.model,
          model: modelKey(selection),
          startedAt: new Date().toISOString(),
          prompt: body.prompt ? String(body.prompt).slice(0, 12000) : undefined,
          system: system ? String(system).slice(0, 6000) : undefined,
          messages: safeRecordMessages,
          images: (body.images ?? []).map(({ name, mediaType }) => ({ name, mediaType })),
          ...(rawFiles.length ? { files: rawFiles.map(({ name, mediaType }) => ({ name, mediaType: mediaType || 'application/pdf' })) } : {}),
          attempts: [],
          response: null,
          error: null,
        }
        if (directory) {
          await fs.mkdir(directory, { recursive: true })
          trace = path.join(directory, `cloud-${record.requestId}.json`)
          await fs.writeFile(trace, JSON.stringify(record), { mode: 0o600 })
        }
        const startPayload = {
          event: 'request_started',
          sessionId,
          route: req.url,
          ...selection,
          requestId: record.requestId,
          imageCount: record.images.length,
          fileCount: record.files?.length ?? 0,
          traceRecord: record,
        }
        await onEvent?.(startPayload)
        await this.onLeaseEvent?.(startPayload)

        const isSse = req.url === '/v1/chat/completions' && Boolean(body.stream)
        if (isSse) {
          flushTimer = setTimeout(startSse, headerFlushMs)
          flushTimer.unref?.()
        }
        const maxTokens = body.max_tokens ?? body.max_completion_tokens
        let result
        let wireText = ''
        let requestMessages = messages

        for (let attempt = 1; ; attempt++) {
          if (controller.signal.aborted) {
            throw Object.assign(new Error('Client disconnected or lease closed'), { code: 'ABORTED' })
          }
          const attemptStartMs = Date.now()
          const attemptStartedAt = new Date(attemptStartMs).toISOString()
          try {
            const candidate = await this.generate(selection, {
              messages: requestMessages,
              system,
              ...(maxTokens ? { maxTokens } : {}),
              signal: controller.signal,
              sessionId,
              streamIdleTimeoutMs,
              ...(isSse ? { onActivity: () => startSse() } : {}),
            })
            if (expectedIds.length) {
              const extracted = extractFinalJsonlinePass(candidate.text, expectedIds)
              if (!extracted.complete && attempt < attemptLimit && !controller.signal.aborted && (deadline - Date.now()) > 2000) {
                const invalidErr = Object.assign(new Error('Upstream returned incomplete JSONLINE output'), { code: 'INVALID_JSONLINE_RESPONSE' })
                record.attempts.push({ attempt, startedAt: attemptStartedAt, completedAt: new Date().toISOString(), durationMs: Date.now() - attemptStartMs, ok: false, error: modelFailure(invalidErr) })
                await sleepAbortable(Math.min(baseRetryDelayMs * attempt, Math.max(0, deadline - Date.now() - 2000)), controller.signal)
                continue
              }
              const candidateWireText = extracted.recovered ? extracted.text : candidate.text
              if (glossaryContracts.size) {
                const glossaryCheck = validateGlossaryJsonlinePass(candidateWireText, glossaryContracts)
                if (!glossaryCheck.ok && attempt < attemptLimit && !controller.signal.aborted && (deadline - Date.now()) > 2000) {
                  const invalidErr = Object.assign(new Error(glossaryCheck.issues.map(i => i.detail).join('; ')), { code: 'INVALID_GLOSSARY_RESPONSE' })
                  record.attempts.push({ attempt, startedAt: attemptStartedAt, completedAt: new Date().toISOString(), durationMs: Date.now() - attemptStartMs, ok: false, error: modelFailure(invalidErr) })
                  requestMessages = [
                    ...messages,
                    { role: 'assistant', content: [{ type: 'text', text: candidateWireText.slice(0, 600) }] },
                    { role: 'user', content: [{ type: 'text', text: buildGlossaryRetryHint(glossaryContracts, glossaryCheck) }] },
                  ]
                  await sleepAbortable(Math.min(baseRetryDelayMs * attempt, Math.max(0, deadline - Date.now() - 2000)), controller.signal)
                  continue
                }
              } else if (translationContracts.size) {
                const transCheck = validateTranslationJsonlinePass(candidateWireText, translationContracts)
                if (!transCheck.ok && attempt < attemptLimit && !controller.signal.aborted && (deadline - Date.now()) > 2000) {
                  const invalidErr = Object.assign(new Error(transCheck.issues.map(i => i.detail).join('; ')), { code: 'INVALID_TRANSLATION_BLOCK_IDS' })
                  record.attempts.push({ attempt, startedAt: attemptStartedAt, completedAt: new Date().toISOString(), durationMs: Date.now() - attemptStartMs, ok: false, error: modelFailure(invalidErr) })
                  requestMessages = [
                    ...messages,
                    { role: 'assistant', content: [{ type: 'text', text: candidateWireText.slice(0, 1200) }] },
                    { role: 'user', content: [{ type: 'text', text: buildTranslationBlockRetryHint(transCheck) }] },
                  ]
                  await sleepAbortable(Math.min(baseRetryDelayMs * attempt, Math.max(0, deadline - Date.now() - 2000)), controller.signal)
                  continue
                }
              }
              wireText = candidateWireText
            } else {
              wireText = candidate.text
            }
            result = candidate
            record.attempts.push({ attempt, startedAt: attemptStartedAt, completedAt: new Date().toISOString(), durationMs: Date.now() - attemptStartMs, ok: true })
            break
          } catch (attemptError) {
            record.attempts.push({ attempt, startedAt: attemptStartedAt, completedAt: new Date().toISOString(), durationMs: Date.now() - attemptStartMs, ok: false, error: modelFailure(attemptError) })
            const remainingMs = deadline - Date.now()
            const canRetry = !controller.signal.aborted && attempt < attemptLimit && remainingMs > 2000 && isRetryableLeaseError(attemptError, controller.signal.aborted)
            if (!canRetry) throw attemptError
            await sleepAbortable(Math.min(baseRetryDelayMs * attempt, Math.max(0, remainingMs - 2000)), controller.signal)
          }
        }

        record.response = result.text
        record.usage = result.usage
        record.completedAt = new Date().toISOString()
        if (trace) await fs.writeFile(trace, JSON.stringify(record), { mode: 0o600 })
        const donePayload = { event: 'response_received', sessionId, route: req.url, ...selection, requestId: record.requestId, responseCharacters: result.text.length, usage: result.usage, sample: result.text.slice(0, 240), traceRecord: record }
        await onEvent?.(donePayload)
        await this.onLeaseEvent?.(donePayload)

        if (req.url === '/call') return send(200, result)
        const completion = {
          id: record.requestId,
          object: 'chat.completion',
          created: Math.floor(Date.now() / 1000),
          model: body.model,
          choices: [{ index: 0, message: { role: 'assistant', content: wireText }, finish_reason: 'stop' }],
          usage: {
            prompt_tokens: result.usage?.inputTokens ?? 0,
            completion_tokens: result.usage?.outputTokens ?? 0,
          },
        }
        if (isSse) {
          startSse()
          res.end(
            'data: ' + JSON.stringify({ ...completion, object: 'chat.completion.chunk', choices: [{ index: 0, delta: { content: wireText }, finish_reason: null }] })
            + '\n\ndata: ' + JSON.stringify({ ...completion, object: 'chat.completion.chunk', choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] })
            + '\n\ndata: [DONE]\n\n',
          )
        } else {
          send(200, completion)
        }
      } catch (e) {
        const error = modelFailure(e)
        if (record) {
          record.error = error
          record.completedAt = new Date().toISOString()
          if (trace) await fs.writeFile(trace, JSON.stringify(record), { mode: 0o600 }).catch(() => {})
          const failPayload = { event: 'request_failed', sessionId, route: req.url, requestId: record.requestId, provider: record.provider, model: record.requested_model, errorCode: error.code, errorMessage: error.message, traceRecord: record }
          await onEvent?.(failPayload)
          await this.onLeaseEvent?.(failPayload)
        }
        if (!res.headersSent) send(502, { error })
        else if (sseStarted && !res.writableEnded) {
          res.end('data: ' + JSON.stringify({ error: { message: error.message, type: error.code, code: error.code } }) + '\n\n')
        }
      } finally {
        clearTimeout(timer)
        clearTimeout(flushTimer)
        clearInterval(keepaliveTimer)
        controllers.delete(controller)
      }
    })

    server.keepAliveTimeout = 60_000
    server.requestTimeout = DEFAULT_FIRST_HEADER_TIMEOUT_MS
    server.headersTimeout = DEFAULT_FIRST_HEADER_TIMEOUT_MS + 5000
    await new Promise((resolve, reject) => {
      server.once('error', reject)
      server.listen(0, '127.0.0.1', resolve)
    })
    const url = `http://127.0.0.1:${server.address().port}`
    const lease = {
      url,
      token,
      serverTimeoutMs: DEFAULT_FIRST_HEADER_TIMEOUT_MS,
      env: { DSH_MODEL_GATEWAY: url, DSH_MODEL_TOKEN: token },
      close: async () => {
        for (const c of controllers) c.abort()
        server.closeAllConnections()
        await new Promise(r => server.close(r))
        this.leases.delete(lease)
      },
    }
    this.leases.add(lease)
    return lease
  }

  async close() {
    await Promise.all([...this.leases].map(l => l.close()))
  }
}
