import fs from 'node:fs/promises'
import { existsSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { randomUUID } from 'node:crypto'
import { TaskManager, STAGES, parseModelChoice, resolveFallbacks } from '../modules/pipeline/tasks.js'
import { readHeadlessRequests } from '../modules/pipeline/harness-translation.js'
import { transcriptionProgress } from '../modules/pipeline/progress.js'
import { reviewFeedback } from '../modules/pipeline/review-feedback.js'
import { deliveryState } from '../modules/pipeline/task-list.js'
import { profileReadiness } from '../modules/pipeline/profile-analysis.js'
import { transcriptionComplete } from '../modules/pipeline/phases.js'
import { exportSyncBundle } from '../modules/pipeline/sync.js'
import { hash, markdownBlocks } from '../modules/pipeline/markdown.js'
import { sourceMapPath, writeSourceMap } from '../modules/pipeline/source-map.js'
import { commitPublication } from '../modules/pipeline/publication.js'
import { saveOcrCredential } from '../modules/pipeline/configuration.js'
import { cloneOrCopyFile } from '../modules/pipeline/hygiene.js'
import { BUNDLED_PIPELINE_RUNTIME_DIR } from '../shared/runtime-env.js'
import {
  DirectApiModels,
  maskApiKey,
  normalizeProviderEntry,
  providersFromEnv,
} from './cloud-models.mjs'
import { CloudSessionJournal } from './cloud-journal.mjs'

const CONFIG_FILENAME = 'cloud-pipeline-config.json'
const PDF_REQUIRED_SCRIPTS = [
  'document_pipeline.py',
  '.kimi-code/skills/fnm-ai-convert/scripts/bounded_chapter.py',
  '.kimi-code/skills/fnm-textlayer-convert/scripts/tl_convert.py',
]

async function readJson(file, fallback = null) {
  try {
    return JSON.parse(await fs.readFile(file, 'utf8'))
  } catch (err) {
    if (err?.code === 'ENOENT') return fallback
    throw err
  }
}

async function writeAtomic(file, value) {
  await fs.mkdir(path.dirname(file), { recursive: true })
  const tmp = `${file}.${randomUUID()}.tmp`
  try {
    await fs.writeFile(tmp, JSON.stringify(value, null, 2) + '\n', { mode: 0o600, flag: 'wx' })
    await fs.rename(tmp, file)
  } finally {
    await fs.unlink(tmp).catch(() => {})
  }
}

async function fileExists(p) {
  return fs.access(p).then(() => true).catch(() => false)
}

function safeTaskId(id) {
  const s = String(id ?? '').trim()
  if (!/^[a-f0-9-]{36}$/.test(s)) throw new Error('任务编号无效')
  return s
}

export class CloudPipelineService {
  constructor({
    dataDir,
    store,
    pythonBin = 'python3',
    pipelineRoot = null,
    scriptsDir = null,
    fetchImpl = fetch,
  }) {
    this.dataDir = path.resolve(dataDir)
    this.store = store
    this.pythonBin = pythonBin
    this.configFile = path.join(this.dataDir, CONFIG_FILENAME)
    this.pipelineRoot = path.resolve(
      pipelineRoot ?? process.env.CLOUD_PIPELINE_WORKSPACE ?? path.join(this.dataDir, 'pipeline-workspace'),
    )
    this.scriptsDir = scriptsDir !== undefined && scriptsDir !== null
      ? (scriptsDir === false ? null : scriptsDir)
      : (process.env.CLOUD_PIPELINE_SCRIPTS_DIR?.trim()
        || (existsSync(BUNDLED_PIPELINE_RUNTIME_DIR) ? BUNDLED_PIPELINE_RUNTIME_DIR : null))
    this.fetchImpl = fetchImpl
    this.autoChains = new Map()
    this.journal = null
    this.modelService = new DirectApiModels({
      getConfig: () => this.readConfig(),
      fetchImpl,
      onLeaseEvent: ev => this._handleLeaseEvent(ev),
    })
    this.manager = null
    this._initPromise = null
  }

  async _handleLeaseEvent(ev) {
    if (!this.journal || !this.manager || !ev?.sessionId) return
    const m = String(ev.sessionId).match(/^paper-reader-([a-f0-9-]{36})$/)
    if (!m) return
    const taskId = m[1]
    const t = await this.manager.get(taskId).catch(() => null)
    if (!t) return
    const role = ev.route === '/v1/chat/completions' ? 'linguagacha' : 'worker'
    const modelLabel = ev.provider && ev.model ? `${ev.provider}/${ev.model}` : (ev.model || '')
    let text = ''
    if (ev.event === 'request_started') {
      text = `模型请求已发出 · ${modelLabel}${ev.imageCount ? `（附 ${ev.imageCount} 张页图）` : ''}`
    } else if (ev.event === 'response_received') {
      const tokInfo = ev.usage ? ` · 输入 ${ev.usage.inputTokens ?? 0} / 输出 ${ev.usage.outputTokens ?? 0} tokens` : ''
      text = `模型已返回 · ${modelLabel} · ${ev.responseCharacters ?? 0} 字符${tokInfo}`
    } else if (ev.event === 'request_failed') {
      text = `模型请求失败 · ${modelLabel} · ${ev.errorCode || 'ERROR'}：${ev.errorMessage || ''}`
    } else {
      return
    }
    if (ev.traceRecord) {
      await this.journal.saveTrace(taskId, ev.traceRecord).catch(() => {})
    }
    await this.journal.record(t, role, `lease:${ev.requestId}:${ev.event}`, text, {
      stage: t.stage,
      requestId: ev.requestId,
      model: modelLabel,
    })
  }

  async init() {
    if (this._initPromise) return this._initPromise
    this._initPromise = (async () => {
      await fs.mkdir(this.pipelineRoot, { recursive: true })
      await fs.mkdir(path.join(this.pipelineRoot, 'papers'), { recursive: true })
      await fs.mkdir(path.join(this.pipelineRoot, 'publications'), { recursive: true })
      await fs.mkdir(path.join(this.pipelineRoot, 'Book'), { recursive: true })
      await this._linkScriptsIfProvided()

      const mgr = new TaskManager(this.pipelineRoot, path.join(this.pipelineRoot, 'papers'), {
        publishRoot: path.join(this.pipelineRoot, 'publications'),
        python: this.pythonBin,
        headlessTranslation: true,
        fetch: this.fetchImpl,
      })
      mgr.requireExecutionSessions = false
      mgr.requireHarnessModels = true
      mgr.modelService = this.modelService
      mgr.cliStatus = () => mgr.translationStatus()
      mgr.glossaryRequestLog = () => readHeadlessRequests(this.pipelineRoot)
      mgr.translationRequestLog = () => readHeadlessRequests(this.pipelineRoot)
      mgr.watchGlossaryProviderFailure = async () => () => {}
      mgr.watchTranslationProviderFailure = async () => () => {}
      mgr.notices = {
        list: () => this.store.listPipelineNotices(),
        publish: async notice => {
          await this.store.mergePipelineNotices([notice])
          return notice
        },
      }
      this.journal = new CloudSessionJournal(mgr)
      mgr.sessionMonitor = this.journal
      this.manager = mgr
      await this._syncOcrCredentialsToWorkspace().catch(() => {})
      const initCfg = await this.readConfig().catch(() => null)
      if (initCfg?.translationConcurrency) {
        await this.manager.translationConcurrency(initCfg.translationConcurrency).catch(() => {})
      }
      await this._reconcileOrphanedTasks().catch(() => {})
    })()
    return this._initPromise
  }

  async _reconcileOrphanedTasks() {
    const list = await this.manager.list().catch(() => [])
    for (const item of list) {
      if (item.state !== 'running' || this.manager.active.has(item.id)) continue
      const t = await this.manager.get(item.id).catch(() => null)
      if (!t || t.state !== 'running') continue
      t.state = 'interrupted'
      if (t.stages && typeof t.stages === 'object') {
        for (const st of Object.values(t.stages)) {
          if (st?.state === 'running') st.state = 'interrupted'
        }
      }
      t.message = '云端服务重启或内存不足导致中断，已完成产物已保留，可直接断点续跑'
      await this.manager.save(t)
      await this.journal?.record?.(t, 'orchestrator', `orphan:${t.updatedAt}`, t.message, { stage: t.stage }).catch(() => {})
    }
  }

  async _applyCloudResourceLimits(taskId) {
    if (os.totalmem() > 2 * 1024 ** 3) return
    const t = await this.manager.get(taskId).catch(() => null)
    if (!t) return
    let changed = false
    if ((t.transcriptionConcurrency ?? 2) > 1) {
      t.transcriptionConcurrency = 1
      changed = true
    }
    const curPage = Number(t.pageConcurrency)
    if (!Number.isFinite(curPage) || curPage < 1 || curPage > 16 || curPage <= 8) {
      t.pageConcurrency = 16
      changed = true
    }
    if (changed) await this.manager.save(t)
  }

  async _linkScriptsIfProvided() {
    if (!this.scriptsDir) return
    const srcRoot = path.resolve(this.scriptsDir)
    if (srcRoot === this.pipelineRoot || !existsSync(srcRoot)) return
    const linkEntry = async (src, dst) => {
      if (!existsSync(src) || existsSync(dst)) return
      try {
        await fs.mkdir(path.dirname(dst), { recursive: true })
        const st = await fs.stat(src)
        await fs.symlink(src, dst, st.isDirectory() ? 'dir' : 'file')
      } catch {}
    }
    for (const name of ['document_pipeline.py', 'census_borndigital.py', 'AGENTS.md', 'publish-book', 'lingua', 'book-translation-review']) {
      await linkEntry(path.join(srcRoot, name), path.join(this.pipelineRoot, name))
    }
    // Keep .kimi-code/skills/fnm-ai-convert as a writable directory inside pipelineRoot so OCR config.json
    // is never written back into the bundled read-only pipeline-runtime/ or mounted /pipeline-scripts.
    const kimiSrc = path.join(srcRoot, '.kimi-code')
    if (existsSync(kimiSrc)) {
      const kimiDst = path.join(this.pipelineRoot, '.kimi-code')
      await fs.mkdir(path.join(kimiDst, 'skills', 'fnm-ai-convert'), { recursive: true })
      await linkEntry(path.join(kimiSrc, 'AGENTS.md'), path.join(kimiDst, 'AGENTS.md'))
      await linkEntry(
        path.join(kimiSrc, 'skills', 'fnm-textlayer-convert'),
        path.join(kimiDst, 'skills', 'fnm-textlayer-convert'),
      )
      const aiSrc = path.join(kimiSrc, 'skills', 'fnm-ai-convert')
      const aiDst = path.join(kimiDst, 'skills', 'fnm-ai-convert')
      for (const child of ['SKILL.md', 'AUDIT.md', 'phases', 'scripts', 'config.example.json']) {
        await linkEntry(path.join(aiSrc, child), path.join(aiDst, child))
      }
    }
  }

  async readConfig() {
    const saved = await readJson(this.configFile, null)
    const envProviders = providersFromEnv()
    const envEnabled = process.env.CLOUD_PIPELINE_ENABLED === '1' || envProviders.length > 0
    return {
      schemaVersion: 1,
      enabled: saved?.enabled !== undefined ? Boolean(saved.enabled) : envEnabled,
      providers: Array.isArray(saved?.providers) ? saved.providers : [],
      defaultModel: typeof saved?.defaultModel === 'string' ? saved.defaultModel : '',
      defaultTranscriptionModel: typeof saved?.defaultTranscriptionModel === 'string' && saved.defaultTranscriptionModel.trim()
        ? saved.defaultTranscriptionModel.trim()
        : (typeof saved?.defaultModel === 'string' ? saved.defaultModel : ''),
      defaultTranslationModel: typeof saved?.defaultTranslationModel === 'string' && saved.defaultTranslationModel.trim()
        ? saved.defaultTranslationModel.trim()
        : (typeof saved?.defaultModel === 'string' ? saved.defaultModel : ''),
      translationConcurrency: Number.isInteger(saved?.translationConcurrency)
        ? Math.max(1, Math.min(16, saved.translationConcurrency))
        : 16,
      ocr: {
        paddle: { apiKey: String(saved?.ocr?.paddle?.apiKey ?? '') },
        mineru: { apiKey: String(saved?.ocr?.mineru?.apiKey ?? '') },
      },
      updatedAt: saved?.updatedAt ?? null,
    }
  }

  async publicConfig() {
    const cfg = await this.readConfig()
    const envProviders = providersFromEnv()
    const savedById = new Map(cfg.providers.map(p => [p.id, p]))
    const combined = []
    for (const ep of envProviders) {
      if (savedById.has(ep.id)) continue
      combined.push({
        id: ep.id,
        name: ep.name,
        protocol: ep.protocol,
        baseUrl: ep.baseUrl,
        enabled: ep.enabled,
        models: ep.models,
        hasApiKey: Boolean(ep.apiKey),
        apiKeyHint: maskApiKey(ep.apiKey),
        source: 'env',
      })
    }
    for (const raw of cfg.providers) {
      const p = normalizeProviderEntry(raw)
      if (!p) continue
      combined.push({
        id: p.id,
        name: p.name,
        protocol: p.protocol,
        baseUrl: p.baseUrl,
        enabled: p.enabled,
        models: p.models,
        hasApiKey: Boolean(p.apiKey),
        apiKeyHint: maskApiKey(p.apiKey),
        source: 'config',
      })
    }
    return {
      enabled: cfg.enabled,
      defaultModel: cfg.defaultModel,
      defaultTranscriptionModel: cfg.defaultTranscriptionModel,
      defaultTranslationModel: cfg.defaultTranslationModel,
      translationConcurrency: cfg.translationConcurrency,
      providers: combined,
      ocr: {
        paddle: {
          configured: Boolean(process.env.PADDLEOCR_TOKEN || cfg.ocr.paddle.apiKey),
          source: process.env.PADDLEOCR_TOKEN ? 'env' : cfg.ocr.paddle.apiKey ? 'config' : 'none',
        },
        mineru: {
          configured: Boolean(process.env.MINERU_API_KEY || cfg.ocr.mineru.apiKey),
          source: process.env.MINERU_API_KEY ? 'env' : cfg.ocr.mineru.apiKey ? 'config' : 'none',
        },
      },
      updatedAt: cfg.updatedAt,
    }
  }

  async _syncOcrCredentialsToWorkspace() {
    const cfg = await this.readConfig()
    const skillDir = path.join(this.pipelineRoot, '.kimi-code/skills/fnm-ai-convert')
    if (!existsSync(skillDir)) return
    if (cfg.ocr.paddle.apiKey) {
      await saveOcrCredential(this.pipelineRoot, 'paddle', cfg.ocr.paddle.apiKey).catch(() => {})
    }
    if (cfg.ocr.mineru.apiKey) {
      await saveOcrCredential(this.pipelineRoot, 'mineru', cfg.ocr.mineru.apiKey).catch(() => {})
    }
  }

  async saveConfig(patch = {}) {
    await this.init()
    const prev = await this.readConfig()
    const prevMap = new Map(prev.providers.map(p => [p.id, p]))
    let nextProviders = prev.providers

    if (Array.isArray(patch.providers)) {
      nextProviders = []
      const seen = new Set()
      for (const item of patch.providers) {
        const normalized = normalizeProviderEntry(item)
        if (!normalized || seen.has(normalized.id)) continue
        seen.add(normalized.id)
        if (!normalized.apiKey && item.clearApiKey !== true) {
          const old = prevMap.get(normalized.id)
          if (old?.apiKey) normalized.apiKey = old.apiKey
        }
        nextProviders.push(normalized)
      }
    }

    const nextOcr = {
      paddle: {
        apiKey: patch.ocr?.paddle?.clearApiKey
          ? ''
          : (typeof patch.ocr?.paddle?.apiKey === 'string' && patch.ocr.paddle.apiKey.trim())
            ? patch.ocr.paddle.apiKey.trim()
            : prev.ocr.paddle.apiKey,
      },
      mineru: {
        apiKey: patch.ocr?.mineru?.clearApiKey
          ? ''
          : (typeof patch.ocr?.mineru?.apiKey === 'string' && patch.ocr.mineru.apiKey.trim())
            ? patch.ocr.mineru.apiKey.trim()
            : prev.ocr.mineru.apiKey,
      },
    }

    const nextConcurrency = patch.translationConcurrency !== undefined
      ? Math.max(1, Math.min(16, Number(patch.translationConcurrency) || 16))
      : prev.translationConcurrency

    const nextTxModel = typeof patch.defaultTranscriptionModel === 'string'
      ? patch.defaultTranscriptionModel.trim()
      : (typeof patch.defaultModel === 'string' ? patch.defaultModel.trim() : prev.defaultTranscriptionModel)
    const nextTrModel = typeof patch.defaultTranslationModel === 'string'
      ? patch.defaultTranslationModel.trim()
      : (typeof patch.defaultModel === 'string' && !prev.defaultTranslationModel ? patch.defaultModel.trim() : prev.defaultTranslationModel)
    const next = {
      schemaVersion: 1,
      enabled: patch.enabled !== undefined ? Boolean(patch.enabled) : prev.enabled,
      providers: nextProviders,
      defaultModel: typeof patch.defaultModel === 'string' ? patch.defaultModel.trim() : (nextTxModel || prev.defaultModel),
      defaultTranscriptionModel: nextTxModel,
      defaultTranslationModel: nextTrModel,
      translationConcurrency: nextConcurrency,
      ocr: nextOcr,
      updatedAt: new Date().toISOString(),
    }
    await writeAtomic(this.configFile, next)
    await this.manager.translationConcurrency(nextConcurrency).catch(() => {})
    await this._syncOcrCredentialsToWorkspace().catch(() => {})
    return this.status()
  }

  async testProvider(input = {}) {
    await this.init()
    const cfg = await this.readConfig()
    const candidate = { ...input }
    if (!candidate.apiKey && candidate.id) {
      const saved = cfg.providers.find(p => p.id === candidate.id)
      if (saved?.apiKey) candidate.apiKey = saved.apiKey
    }
    return this.modelService.testProvider(candidate)
  }

  async status() {
    await this.init()
    const pub = await this.publicConfig()
    const catalog = await this.modelService.catalog()
    const modelsCount = (catalog.groups ?? []).reduce((sum, g) => sum + (g.models?.length ?? 0), 0)
    const missingPdfScripts = []
    for (const rel of PDF_REQUIRED_SCRIPTS) {
      if (!await fileExists(path.join(this.pipelineRoot, rel))) {
        missingPdfScripts.push(rel)
      }
    }
    const tasks = await this.manager.list().catch(() => [])
    return {
      ok: true,
      enabled: pub.enabled,
      modelsConfigured: modelsCount > 0,
      modelsCount,
      markdownPipelineReady: pub.enabled && modelsCount > 0,
      pdfPipelineReady: pub.enabled && modelsCount > 0 && missingPdfScripts.length === 0,
      headlessTranslationReady: true,
      missingPdfScripts,
      activeTaskIds: [...this.manager.active.keys()],
      autoChainTaskIds: [...this.autoChains.keys()],
      taskCount: tasks.length,
      modelCatalog: catalog,
      providerQuotas: await this.modelService.allProviderQuotas().catch(() => ({})),
      config: pub,
    }
  }

  async _assertProviderQuotaAvailable(models = {}, phase = 'translation') {
    const pick = phase === 'transcription'
      ? (models.workerId || models.orchestratorModel)
      : phase === 'delivery'
        ? (models.reviewModel || models.orchestratorModel || models.translationModel)
        : (models.translationModel || models.orchestratorModel)
    const raw = String(pick ?? '').trim()
    const sep = raw.includes('/') ? '/' : (raw.includes(':') ? ':' : '')
    const providerId = sep ? raw.slice(0, raw.indexOf(sep)) : ''
    if (!providerId) return
    const q = await this.modelService.providerQuota(providerId, { force: true }).catch(() => null)
    if (!q?.exhausted) return
    const winLabel = q.exhaustedWindow === 'rolling' ? '5 小时滚动' : q.exhaustedWindow === 'weekly' ? '本周' : q.exhaustedWindow === 'monthly' ? '本月' : '当前'
    const resetText = q.resetsAt
      ? `，预计 ${new Date(q.resetsAt).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' })} 重置`
      : ''
    throw Object.assign(
      new Error(`${providerId} ${winLabel}额度已用尽（100%）${resetText}；已阻止盲目派发，请等待额度重置或切换其他供应商模型。`),
      { code: 'PROVIDER_QUOTA_EXHAUSTED', status: 429 },
    )
  }

  async modelCatalog() {
    await this.init()
    return this.modelService.catalog()
  }

  async listTasks() {
    await this.init()
    const list = await this.manager.list()
    return {
      tasks: list.map(t => ({
        ...t,
        deliveryState: deliveryState(t),
        profileReadiness: profileReadiness(t),
        autoChaining: this.autoChains.has(t.id),
      })),
    }
  }

  async getTask(id) {
    await this.init()
    const taskId = safeTaskId(id)
    const t = await this.manager.get(taskId)
    return {
      ...t,
      deliveryState: deliveryState(t),
      profileReadiness: profileReadiness(t),
      transcriptionProgress: await transcriptionProgress(t, this.manager.dir(t.id)),
      stuckPages: t.input?.type === 'pdf' ? await this.manager.listStuckPages(t) : [],
      reviewFeedback: await reviewFeedback(this.manager, t).catch(() => null),
      autoChaining: this.autoChains.has(t.id),
    }
  }

  async createOrSyncTask(body = {}) {
    await this.init()
    const st = await this.status()
    if (!st.enabled) throw new Error('云服务器尚未启用云端流水线执行，请先在云端流水线设置中开启')
    if (!st.modelsConfigured) throw new Error('云服务器尚未配置可用的 LLM API 模型，请先在云端流水线设置中配置')

    const taskId = body.taskId ? safeTaskId(body.taskId) : randomUUID()
    const existing = await this.manager.get(taskId).catch(() => null)
    if (existing) {
      if (this.manager.active.has(taskId)) return this.getTask(taskId)
      if (body.profile && typeof body.profile === 'object' && !existing.stages?.normalize?.state) {
        const mergedProfile = {
          ...existing.profile,
          ...body.profile,
          source_fingerprint: existing.input.fingerprint,
        }
        if (mergedProfile.confirmed === true) {
          await writeAtomic(path.join(this.manager.dir(taskId), 'profile.json'), mergedProfile)
        }
        existing.profile = mergedProfile
        if (mergedProfile.document_type) existing.kind = mergedProfile.document_type
      }
      if (body.name && typeof body.name === 'string' && body.name.trim()) {
        existing.name = body.name.trim().slice(0, 150)
      }
      if (Array.isArray(body.glossaryDomains)) {
        existing.glossaryDomains = body.glossaryDomains
      }
      if (body.handoff && typeof body.handoff === 'object') {
        await this._applyHandoff(existing, body.handoff)
      }
      await this.manager.save(existing)
      if (Array.isArray(body.chapters) && body.chapters.length && existing.stages?.prepare?.state !== 'done') {
        await this.manager.confirmStructure(taskId, { chapters: body.chapters }).catch(() => {})
      }
      return this.getTask(taskId)
    }

    const inputType = body.inputType === 'markdown' ? 'markdown' : 'pdf'
    const kind = ['book', 'paper', 'chapter', 'collection'].includes(body.kind) ? body.kind : 'paper'
    const rawFilename = String(body.sourceFilename || body.name || (inputType === 'markdown' ? 'source.md' : 'source.pdf'))
    const ext = inputType === 'markdown' ? '.md' : '.pdf'
    const safeName = path.basename(rawFilename).replace(/[^\w.\-一-鿿]/g, '_')
    const finalName = safeName.toLowerCase().endsWith(ext) ? safeName : `${safeName}${ext}`
    const uploadDir = path.join(this.manager.base, 'uploads')
    await fs.mkdir(uploadDir, { recursive: true })
    const sourcePath = path.join(uploadDir, `${taskId}-${finalName}`)

    if (inputType === 'markdown') {
      if (typeof body.sourceText !== 'string' || !body.sourceText.trim()) {
        throw new Error('缺少 Markdown 原文内容')
      }
      await fs.writeFile(sourcePath, body.sourceText, { mode: 0o600 })
    } else {
      let cloudPdf = await this.store.pdfPath(taskId).catch(() => null)
      if (!cloudPdf && body.pdfSha256) {
        await this.store.linkPdfBySha(taskId, body.pdfSha256).catch(() => null)
        cloudPdf = await this.store.pdfPath(taskId).catch(() => null)
      }
      if (!cloudPdf) {
        throw new Error('云端尚未收到该任务的原 PDF 文件，请先上传 PDF 后再启动云端流水线')
      }
      await cloneOrCopyFile(cloudPdf, sourcePath, 0o600)
    }

    const sourceBytes = await fs.readFile(sourcePath)
    const fingerprint = hash(sourceBytes)
    const catalog = await this.modelService.catalog()
    let workerChoice
    if (body.workerId) {
      workerChoice = parseModelChoice(body.workerId)
      await this.modelService.validate(workerChoice, inputType === 'pdf' ? { images: true } : {})
    } else if (catalog.default) {
      workerChoice = { provider: catalog.default.provider, model: catalog.default.model }
    } else {
      throw new Error('云服务器缺少默认模型')
    }
    const fallbacks = Array.isArray(body.fallbackIds) && body.fallbackIds.length
      ? resolveFallbacks(`${workerChoice.provider}:${workerChoice.model}`, body.fallbackIds)
      : []
    for (const f of fallbacks) {
      await this.modelService.validate(f, inputType === 'pdf' ? { images: true } : {})
    }

    const now = new Date().toISOString()
    const t = {
      id: taskId,
      name: String(body.name || finalName).slice(0, 150),
      kind,
      input: {
        id: hash(sourcePath),
        name: finalName,
        displayName: path.basename(rawFilename),
        type: inputType,
        bytes: sourceBytes.length,
        path: sourcePath,
        fingerprint,
      },
      path: sourcePath,
      worker: {
        provider: workerChoice.provider,
        model: workerChoice.model,
        timeout: 600,
        ...(fallbacks.length ? { fallbacks } : {}),
      },
      executionTarget: 'cloud',
      state: 'queued',
      stage: 'inspect',
      createdAt: now,
      stages: {},
      bookmarks: [],
      log: [],
      lgUrl: '',
      ...(Array.isArray(body.glossaryDomains) ? { glossaryDomains: body.glossaryDomains } : {}),
    }

    if (inputType === 'markdown') {
      const text = sourceBytes.toString('utf8')
      t.inspection = {
        fingerprint,
        verdict: 'MARKDOWN',
        blocks: markdownBlocks(text).length,
        pages: 0,
      }
      t.stages.inspect = { state: 'done', at: now }
      if (body.profile && typeof body.profile === 'object') {
        t.profile = {
          document_type: kind,
          ...body.profile,
          source_fingerprint: fingerprint,
        }
        if (t.profile.confirmed === true) {
          await writeAtomic(path.join(this.manager.dir(taskId), 'profile.json'), t.profile)
        }
      }
    } else if (body.profile && typeof body.profile === 'object') {
      t.profile = {
        document_type: kind,
        ...body.profile,
        source_fingerprint: fingerprint,
      }
      if (t.profile.confirmed === true) {
        await writeAtomic(path.join(this.manager.dir(taskId), 'profile.json'), t.profile)
      }
    }

    await fs.mkdir(this.manager.dir(taskId), { recursive: true })
    if (body.handoff && typeof body.handoff === 'object') {
      await this._applyHandoff(t, body.handoff)
    }
    await this.manager.save(t)
    if (Array.isArray(body.chapters) && body.chapters.length) {
      await this.manager.confirmStructure(taskId, { chapters: body.chapters }).catch(() => {})
    }
    return this.getTask(taskId)
  }

  async _applyHandoff(t, handoff) {
    const taskDir = this.manager.dir(t.id)
    if (t.input?.type === 'pdf' && typeof handoff.originalMarkdown === 'string') {
      const existingOrig = await this.manager.original(t).catch(() => null)
      if (!existingOrig) {
        const bookDir = path.join(this.manager.aiDir(t), 'book')
        await fs.mkdir(bookDir, { recursive: true })
        const safeBase = String(t.name || t.id).replace(/[\/\\:\0\s]+/g, '_').slice(0, 64)
        const origPath = path.join(bookDir, `${safeBase}-full.md`)
        await fs.writeFile(origPath, handoff.originalMarkdown, { mode: 0o600 })
        if (handoff.originalSourceMap) {
          await writeSourceMap(origPath, {
            ...handoff.originalSourceMap,
            pdf: {
              ...(handoff.originalSourceMap.pdf ?? {}),
              file: path.relative(path.dirname(origPath), t.path),
            },
          })
        }
      }
      if (handoff.inspection) t.inspection = handoff.inspection
      const docDir = this.manager.docDir(t)
      await fs.mkdir(docDir, { recursive: true })
      const docPdf = path.join(docDir, 'source.pdf')
      if (!await fileExists(docPdf)) await cloneOrCopyFile(t.path, docPdf, 0o600)
      if (handoff.scope) {
        const docProfile = path.join(docDir, 'document_profile.json')
        await writeAtomic(docProfile, t.profile ?? { document_type: t.kind, confirmed: true })
        t.scope = {
          ...handoff.scope,
          fingerprint: hash(await fs.readFile(docPdf)),
          profileFingerprint: hash(await fs.readFile(docProfile)),
        }
      }
    }
    if (handoff.glossary && handoff.glossaryReceipt) {
      await writeAtomic(path.join(taskDir, 'glossary.json'), handoff.glossary)
      await writeAtomic(path.join(taskDir, 'glossary/pipeline-receipt.json'), handoff.glossaryReceipt)
      if (handoff.glossaryReport) t.glossaryReport = handoff.glossaryReport
    }
    if (typeof handoff.translatedMarkdown === 'string') {
      const trPath = path.join(taskDir, 'translation/translated.md')
      await fs.mkdir(path.dirname(trPath), { recursive: true })
      await fs.writeFile(trPath, handoff.translatedMarkdown, { mode: 0o600 })
      if (handoff.translationSourceMap) {
        await writeSourceMap(trPath, {
          ...handoff.translationSourceMap,
          ...(t.input?.type === 'pdf'
            ? { pdf: { ...(handoff.translationSourceMap.pdf ?? {}), file: path.relative(path.dirname(trPath), t.path) } }
            : {}),
        })
      }
      if (handoff.alignment) await writeAtomic(path.join(taskDir, 'translation/alignment.json'), handoff.alignment)
      t.translationPath = trPath
      if (handoff.translationReport) {
        t.translationReport = handoff.translationReport
        await writeAtomic(path.join(taskDir, 'translation-report.json'), handoff.translationReport)
      }
    }
    if (handoff.stages && typeof handoff.stages === 'object') {
      for (const [k, v] of Object.entries(handoff.stages)) {
        if (v) t.stages[k] = v
      }
    }
  }

  async _confirmPhaseForCloud(taskId, phase, modelOpts = {}) {
    const catalog = await this.modelService.catalog()
    const def = catalog.default
    if (!def) throw new Error('云服务器尚未配置可用模型')
    const defaultSlash = `${def.provider}/${def.model}`
    const defaultColon = `${def.provider}:${def.model}`

    const toSlash = v => {
      if (!v) return defaultSlash
      if (v.includes('/')) return v
      const i = v.indexOf(':')
      return i > 0 ? `${v.slice(0, i)}/${v.slice(i + 1)}` : defaultSlash
    }
    const toColon = v => {
      if (!v) return defaultColon
      if (v.includes(':')) return v
      const i = v.indexOf('/')
      return i > 0 ? `${v.slice(0, i)}:${v.slice(i + 1)}` : defaultColon
    }

    const t = await this.manager.get(taskId)
    if (phase === 'transcription') {
      const workerId = modelOpts.workerId
        ? toColon(modelOpts.workerId)
        : (t.worker?.provider && t.worker?.model ? `${t.worker.provider}:${t.worker.model}` : defaultColon)
      const orch = toSlash(modelOpts.orchestratorModel || workerId)
      return this.manager.confirmPhase(taskId, {
        phase: 'transcription',
        orchestratorModel: orch,
        workerId,
        ...(Array.isArray(modelOpts.fallbackIds) ? { fallbackIds: modelOpts.fallbackIds } : {}),
      })
    }
    if (phase === 'translation') {
      const transModel = toSlash(modelOpts.translationModel || modelOpts.model || defaultSlash)
      const orch = toSlash(modelOpts.orchestratorModel || transModel)
      return this.manager.confirmPhase(taskId, {
        phase: 'translation',
        orchestratorModel: orch,
        translationProfile: transModel,
        ...(Array.isArray(modelOpts.glossaryDomains) ? { glossaryDomains: modelOpts.glossaryDomains } : {}),
      })
    }
    if (phase === 'delivery') {
      const revModel = toSlash(modelOpts.reviewModel || modelOpts.model || defaultSlash)
      return this.manager.confirmPhase(taskId, {
        phase: 'delivery',
        reviewConfig: {
          orchestratorModel: revModel,
          workerModel: 'inherit',
          orchestratorEffort: '',
        },
        publishAccepted: Boolean(modelOpts.publishAccepted),
      })
    }
    throw new Error('未知处理阶段：' + phase)
  }

  async _publishToCloudLibrary(taskId) {
    const t = await this.manager.get(taskId)
    if (!t.publication?.published) return null
    const bundle = await exportSyncBundle(this.manager, taskId, { includePdfMeta: true })
    const { _pdfPath, ...payload } = bundle
    const pushed = await this.store.pushBundle(payload)
    if (_pdfPath && bundle.pdf?.sha256) {
      const hasCloudPdf = await this.store.pdfPath(taskId).then(() => true).catch(() => false)
      if (!hasCloudPdf) {
        const tmp = path.join(this.store.bookDir(taskId), `source.pdf.${randomUUID()}.tmp`)
        await cloneOrCopyFile(_pdfPath, tmp, 0o600)
        await this.store.savePdfFromFile(taskId, tmp, bundle.pdf.bytes, bundle.pdf.sha256).catch(() => {})
      }
    }
    return pushed
  }

  async runTask(id, body = {}) {
    await this.init()
    const taskId = safeTaskId(id)
    const st = await this.status()
    if (!st.enabled || !st.modelsConfigured) {
      throw new Error('云端流水线尚未启用或未配置模型')
    }
    if (this.manager.active.has(taskId) || this.autoChains.has(taskId)) {
      throw new Error('该云端任务正在运行中')
    }

    const t = await this.manager.get(taskId)
    if (
      t.input?.type === 'pdf'
      && !st.pdfPipelineReady
      && !transcriptionComplete(t)
      && !['glossary', 'lgProject', 'translate', 'translationCheck', 'review', 'publish'].includes(body.stage)
    ) {
      throw new Error(`云端缺少 PDF 转写脚本（${st.missingPdfScripts.join('、')}），请挂载 CLOUD_PIPELINE_SCRIPTS_DIR 或先在本地完成转写`)
    }

    const models = body.models ?? {}
    const options = { ...(body.options ?? {}) }
    await this._applyCloudResourceLimits(taskId)

    const nextPhase = !transcriptionComplete(t)
      ? 'transcription'
      : t.stages?.translationCheck?.state !== 'done'
        ? 'translation'
        : 'delivery'

    if (body.autoChainAll === true) {
      if (nextPhase !== 'delivery' || options.reviewMode === 'cloud') {
        await this._assertProviderQuotaAvailable(models, nextPhase)
      }
      return this._startAutoChain(taskId, models, options)
    }

    const requestedStage = body.stage || (
      !transcriptionComplete(t)
        ? (t.input?.type === 'markdown' ? 'inspect' : 'transcribe')
        : t.stages?.translationCheck?.state !== 'done'
          ? 'glossary'
          : t.stages?.review?.state !== 'done'
            ? 'review'
            : 'publish'
    )

    const phase = ['inspect', 'normalize', 'images', 'paddle', 'mineru', 'prepare', 'transcribe', 'verify', 'assemble', 'transcription'].includes(requestedStage)
      ? 'transcription'
      : ['glossary', 'lgProject', 'translate', 'translationCheck', 'translation'].includes(requestedStage)
        ? 'translation'
        : 'delivery'

    if (['transcribe', 'glossary', 'translate', 'review'].includes(requestedStage)) {
      await this._assertProviderQuotaAvailable(models, phase)
    }

    await this._confirmPhaseForCloud(taskId, phase, {
      ...models,
      publishAccepted: requestedStage === 'publish',
    })

    if (requestedStage === 'publish') {
      const updated = await this.manager.publishPreview(await this.manager.get(taskId))
      const cur = await this.manager.get(taskId)
      cur.publication = updated
      await this.manager.save(cur)
      await this.manager.start(taskId, 'publish', options)
      const active = this.manager.active.get(taskId)
      if (active?.promise) {
        void active.promise.then(() => this._publishToCloudLibrary(taskId)).catch(() => {})
      } else {
        await this._publishToCloudLibrary(taskId).catch(() => {})
      }
      return this.getTask(taskId)
    }

    await this.manager.start(taskId, requestedStage, options)
    return this.getTask(taskId)
  }

  async _startAutoChain(taskId, models = {}, options = {}) {
    const chainState = { cancel: false }
    this.autoChains.set(taskId, chainState)

    const runPromise = (async () => {
      try {
        let t = await this.manager.get(taskId)

        // Phase 1: Transcription (if not complete)
        if (!transcriptionComplete(t)) {
          await this._confirmPhaseForCloud(taskId, 'transcription', models)
          const firstStage = t.input?.type === 'markdown' ? 'inspect' : 'transcribe'
          await this.manager.start(taskId, firstStage, options)
          await this.manager.active.get(taskId)?.promise
          t = await this.manager.get(taskId)
          if (chainState.cancel || t.state !== 'idle' || !transcriptionComplete(t)) return
        }

        // Phase 2: Glossary + Translation + Check
        if (t.stages?.translationCheck?.state !== 'done') {
          await this._confirmPhaseForCloud(taskId, 'translation', models)
          await this.manager.start(taskId, 'glossary', options)
          await this.manager.active.get(taskId)?.promise
          t = await this.manager.get(taskId)
          if (chainState.cancel || t.state !== 'idle' || t.stages?.translationCheck?.state !== 'done') return
        }

        if (options.stopBeforeReview === true || options.reviewMode === 'local-agy') {
          const cur = await this.manager.get(taskId)
          cur.stage = 'translationCheck'
          cur.state = 'idle'
          cur.message = '云端转写与翻译校验已完成，等待拉回本地执行 agy 桥接审校'
          await this.manager.save(cur)
          await this.manager.publishPipelineNotice(cur, { phase: 'translation', phaseComplete: true })
          return
        }

        // Phase 3: Review + Auto-Publish to Cloud Library
        if (t.stages?.review?.state !== 'done' || t.review?.status !== 'pass') {
          await this._confirmPhaseForCloud(taskId, 'delivery', { ...models, publishAccepted: false })
          await this.manager.start(taskId, 'review', options)
          await this.manager.active.get(taskId)?.promise
          t = await this.manager.get(taskId)
          if (chainState.cancel || t.state !== 'idle' || t.review?.status !== 'pass') return
        }

        if (!t.publication?.published) {
          await this._confirmPhaseForCloud(taskId, 'delivery', { ...models, publishAccepted: true })
          const preview = await this.manager.publishPreview(await this.manager.get(taskId))
          const cur = await this.manager.get(taskId)
          cur.publication = preview
          cur.publication = await commitPublication(this.manager, cur, true)
          cur.stages.publish = { state: 'done', at: new Date().toISOString() }
          cur.stage = 'publish'
          cur.state = 'idle'
          cur.message = '云端全自动处理完成并已发布到云书库'
          await this.manager.save(cur)
          await this._publishToCloudLibrary(taskId)
          await this.manager.publishPipelineNotice(cur, { phase: 'delivery', phaseComplete: true })
        }
      } catch (err) {
        try {
          const cur = await this.manager.get(taskId)
          if (cur.state !== 'blocked' && cur.state !== 'paused') {
            cur.state = 'blocked'
            cur.message = `云端流水线中止：${err?.message ?? err}`
            await this.manager.save(cur)
          }
        } catch {}
      } finally {
        this.autoChains.delete(taskId)
      }
    })()

    chainState.promise = runPromise
    // Give the first stage a tick to register `active` state before returning
    await new Promise(r => setTimeout(r, 20))
    return this.getTask(taskId)
  }

  async stopTask(id) {
    await this.init()
    const taskId = safeTaskId(id)
    const chain = this.autoChains.get(taskId)
    if (chain) chain.cancel = true
    await this.manager.stop(taskId)
    if (chain?.promise) await chain.promise.catch(() => {})
    return this.getTask(taskId)
  }

  async updateProfile(id, profile) {
    await this.init()
    const taskId = safeTaskId(id)
    await this.manager.updateProfile(taskId, profile)
    return this.getTask(taskId)
  }

  async getStructure(id) {
    await this.init()
    return this.manager.structureCandidates(safeTaskId(id))
  }

  async confirmStructure(id, body) {
    await this.init()
    await this.manager.confirmStructure(safeTaskId(id), body)
    return this.getTask(id)
  }

  async deleteTask(id) {
    await this.init()
    const taskId = safeTaskId(id)
    if (this.autoChains.has(taskId)) throw new Error('云端任务正在运行，请先停止后再删除')
    return this.manager.deleteTask(taskId)
  }

  async exportTaskResult(id) {
    await this.init()
    const taskId = safeTaskId(id)
    const t = await this.manager.get(taskId)
    const taskDir = this.manager.dir(taskId)

    let originalMarkdown = null
    let originalSourceMap = null
    try {
      const origPath = await this.manager.original(t)
      originalMarkdown = await fs.readFile(origPath, 'utf8')
      originalSourceMap = await readJson(sourceMapPath(origPath), null)
    } catch {}

    let translatedMarkdown = null
    let translationSourceMap = null
    const transPath = t.translationPath ?? path.join(taskDir, 'translation/translated.md')
    if (await fileExists(transPath)) {
      translatedMarkdown = await fs.readFile(transPath, 'utf8')
      translationSourceMap = await readJson(sourceMapPath(transPath), null)
    }

    const alignment = await readJson(path.join(taskDir, 'translation/alignment.json'), null)
    const typography = await readJson(path.join(taskDir, 'translation/typography.json'), null)
    const glossary = await readJson(path.join(taskDir, 'glossary.json'), null)
    const glossaryReceipt = await readJson(path.join(taskDir, 'glossary/pipeline-receipt.json'), null)
    const glossaryReviewIssues = await readJson(path.join(taskDir, 'glossary/review-issues.json'), null)
    const reviewReport = await fs.readFile(path.join(taskDir, 'review/report.md'), 'utf8').catch(() => null)

    return {
      schemaVersion: 1,
      exportedAt: new Date().toISOString(),
      task: {
        id: t.id,
        name: t.name,
        kind: t.kind,
        state: t.state,
        stage: t.stage,
        message: t.message,
        stages: t.stages,
        inspection: t.inspection ?? null,
        profile: t.profile ?? null,
        profileAnalysis: t.profileAnalysis ?? null,
        scope: t.scope ?? null,
        glossaryDomains: t.glossaryDomains ?? [],
        glossaryReport: t.glossaryReport ?? null,
        translationReport: t.translationReport ?? null,
        review: t.review ?? null,
        publication: t.publication
          ? {
              published: Boolean(t.publication.published),
              publishedAt: t.publication.publishedAt ?? null,
              validated: Boolean(t.publication.validated),
            }
          : null,
        updatedAt: t.updatedAt,
      },
      artifacts: {
        originalMarkdown,
        originalSourceMap,
        translatedMarkdown,
        translationSourceMap,
        alignment,
        typography,
        glossary,
        glossaryReceipt,
        glossaryReviewIssues,
        reviewReport,
      },
    }
  }

  async _liveSummary(t) {
    return {
      id: t.id,
      name: t.name,
      kind: t.kind,
      inputType: t.input?.type ?? 'pdf',
      state: t.state,
      stage: t.stage,
      message: t.message ?? '',
      stages: t.stages ?? {},
      autoChaining: this.autoChains.has(t.id),
      publishedOnCloud: Boolean(t.publication?.published),
      translationPassed: Boolean(t.translationReport?.passed),
      reviewStatus: t.review?.status ?? null,
      transcriptionProgress: await transcriptionProgress(t, this.manager.dir(t.id)).catch(() => null),
      glossaryProgress: t.glossaryProgress ?? null,
      translationProgress: t.translationProgress ?? null,
      reviewProgress: t.reviewProgress ?? null,
      reviewFeedback: await reviewFeedback(this.manager, t).catch(() => null),
      createdAt: t.createdAt,
      updatedAt: t.updatedAt,
    }
  }

  async listLiveTasks() {
    await this.init()
    const list = await this.manager.list()
    const tasks = await Promise.all(list.map(t => this._liveSummary(t)))
    tasks.sort((a, b) => {
      const aRun = a.state === 'running' || a.autoChaining ? 0 : 1
      const bRun = b.state === 'running' || b.autoChaining ? 0 : 1
      if (aRun !== bRun) return aRun - bRun
      return Date.parse(b.updatedAt || 0) - Date.parse(a.updatedAt || 0)
    })
    return {
      tasks,
      activeCount: tasks.filter(t => t.state === 'running' || t.autoChaining).length,
    }
  }

  async getTaskEvents(id, { cursor = null, role = '' } = {}) {
    await this.init()
    const taskId = safeTaskId(id)
    const t = await this.manager.get(taskId)
    const feed = await this.journal.readEvents(taskId, { cursor, role })
    return {
      task: await this._liveSummary(t),
      ...feed,
    }
  }

  async getTaskTrace(id, requestId) {
    await this.init()
    const taskId = safeTaskId(id)
    await this.manager.get(taskId)
    return this.journal.readTrace(taskId, requestId)
  }

  async streamTaskEvents(id, req, res, { cursor = null } = {}) {
    await this.init()
    const taskId = safeTaskId(id)
    const initial = await this.getTaskEvents(taskId, { cursor })

    res.writeHead(200, {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-store, no-transform',
      connection: 'keep-alive',
      'x-accel-buffering': 'no',
    })
    res.flushHeaders?.()

    const writeFrame = (eventName, payload) => {
      if (res.writableEnded || res.destroyed) return
      res.write(`event: ${eventName}\ndata: ${JSON.stringify(payload)}\n\n`)
    }

    writeFrame('snapshot', initial)

    let lastProgressSig = JSON.stringify(initial.task ?? null)
    const pushLiveSummary = async () => {
      if (res.writableEnded || res.destroyed) return
      const fresh = await this.manager.get(taskId).catch(() => null)
      if (!fresh || res.writableEnded || res.destroyed) return
      const summary = await this._liveSummary(fresh)
      const sig = JSON.stringify(summary)
      if (sig !== lastProgressSig) {
        lastProgressSig = sig
        writeFrame('task', { task: summary })
      }
    }

    const unsubscribe = this.journal.subscribe(taskId, msg => {
      if (msg.type === 'log') {
        writeFrame('log', { event: msg.event, cursor: msg.cursor })
      } else if (msg.type === 'task') {
        void pushLiveSummary()
      }
    })

    const progressTimer = setInterval(() => {
      void pushLiveSummary()
    }, 4000)
    progressTimer.unref?.()

    const keepalive = setInterval(() => {
      if (!res.writableEnded && !res.destroyed) res.write(': keepalive\n\n')
    }, 15_000)
    keepalive.unref?.()

    const cleanup = () => {
      clearInterval(progressTimer)
      clearInterval(keepalive)
      unsubscribe()
    }
    req.on('close', cleanup)
    res.on('close', cleanup)
    res.on('error', cleanup)
  }

  async close() {
    for (const [id] of this.autoChains) {
      await this.stopTask(id).catch(() => {})
    }
    this.journal?.close()
    await this.modelService.close()
    await this.manager?.index?.close?.()
  }
}
