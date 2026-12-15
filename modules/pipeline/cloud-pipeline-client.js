import fs from 'node:fs/promises'
import path from 'node:path'
import { createReadStream } from 'node:fs'
import { createHash } from 'node:crypto'
import {
  readCloudSyncConfig,
  requireCloudRoot,
  cloudFetch,
  uploadPdfToCloud,
} from './sync.js'
import { atomic, exists, json } from './tasks/shared.js'
import { sourceMapPath, writeSourceMap } from './source-map.js'
import { hash } from './markdown.js'

async function sha256File(filePath) {
  return new Promise((resolve, reject) => {
    const h = createHash('sha256')
    const s = createReadStream(filePath)
    s.on('data', chunk => h.update(chunk))
    s.on('end', () => resolve(h.digest('hex')))
    s.on('error', reject)
  })
}

async function callCloudRoot(manager, route, opts = {}) {
  const { cfg, cloudUrl, token, fetchImpl } = await requireCloudRoot(manager.root, {
    index: manager.index,
    fetch: manager.fetch,
  })
  const data = await cloudFetch(fetchImpl, cloudUrl, token, route, {
    vaultName: cfg.vaultName,
    ...opts,
  })
  return { data, cfg, cloudUrl, token, fetchImpl }
}

export async function cloudPipelineStatus(manager) {
  const cfg = await readCloudSyncConfig(manager.root, manager.index)
  if (!cfg.cloudUrl || !cfg.token) {
    return {
      configured: false,
      reachable: false,
      enabled: false,
      modelsConfigured: false,
      markdownPipelineReady: false,
      pdfPipelineReady: false,
      headlessTranslationReady: false,
      modelCatalog: { default: null, groups: [] },
      config: null,
    }
  }
  try {
    const { data } = await callCloudRoot(manager, '/api/paper-reader/cloud-pipeline/status')
    return {
      configured: true,
      reachable: true,
      cloudUrl: cfg.cloudUrl,
      ...data,
    }
  } catch (err) {
    return {
      configured: true,
      reachable: false,
      cloudUrl: cfg.cloudUrl,
      enabled: false,
      modelsConfigured: false,
      markdownPipelineReady: false,
      pdfPipelineReady: false,
      error: String(err?.message ?? err),
      modelCatalog: { default: null, groups: [] },
      config: null,
    }
  }
}

export async function saveCloudPipelineConfig(manager, patch) {
  const { data } = await callCloudRoot(manager, '/api/paper-reader/cloud-pipeline/config', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(patch ?? {}),
  })
  return { configured: true, reachable: true, ...data }
}

export async function testCloudPipelineProvider(manager, provider) {
  const { data } = await callCloudRoot(manager, '/api/paper-reader/cloud-pipeline/test-provider', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(provider ?? {}),
  })
  return data
}

export async function setTaskExecutionTarget(manager, taskId, target) {
  const normalized = target === 'cloud' ? 'cloud' : 'local'
  return manager.locked(taskId, async () => {
    const t = await manager.get(taskId)
    if (t.legacy) throw new Error('历史只读项目不能切换执行位置')
    if (manager.active.has(taskId)) throw new Error('任务正在本地运行，请先停止后再切换执行位置')
    if (t.cloudExecution?.state === 'running' && normalized === 'local') {
      throw new Error('任务正在云端运行，请先停止云端任务后再切换回本地')
    }
    t.executionTarget = normalized
    t.message = normalized === 'cloud'
      ? '已切换为云服务端执行模式，可在面板选择云端模型并派发执行'
      : '已切换为本地 DSH 执行模式'
    return manager.save(t)
  })
}

function buildCloudSnapshot(remote, cloudUrl, prev = {}) {
  return {
    ...prev,
    cloudTaskId: remote.id,
    cloudUrl,
    state: remote.state,
    stage: remote.stage,
    message: remote.message ?? '',
    stages: remote.stages ?? {},
    autoChaining: Boolean(remote.autoChaining),
    transcriptionProgress: remote.transcriptionProgress ?? null,
    glossaryProgress: remote.glossaryProgress ?? null,
    translationProgress: remote.translationProgress ?? null,
    reviewProgress: remote.reviewProgress ?? null,
    reviewFeedback: remote.reviewFeedback ?? null,
    publishedOnCloud: Boolean(remote.publication?.published),
    translationPassed: Boolean(remote.translationReport?.passed),
    reviewStatus: remote.review?.status ?? null,
    updatedAt: remote.updatedAt ?? new Date().toISOString(),
    lastSyncedAt: new Date().toISOString(),
  }
}

export async function dispatchTaskToCloud(manager, taskId, opts = {}) {
  const t = await manager.get(taskId)
  if (t.legacy) throw new Error('历史只读项目不能派发到云端执行')
  if (manager.active.has(taskId)) throw new Error('任务正在本地运行，请先停止后再派发到云端')

  const { cfg, cloudUrl, token, fetchImpl } = await requireCloudRoot(manager.root, {
    index: manager.index,
    fetch: manager.fetch,
  })
  const call = (route, fetchOpts = {}) => cloudFetch(fetchImpl, cloudUrl, token, route, {
    vaultName: cfg.vaultName,
    ...fetchOpts,
  })

  // 1. Ensure source file is available on cloud server
  const createPayload = {
    taskId: t.id,
    name: t.name,
    kind: t.kind,
    inputType: t.input?.type === 'markdown' ? 'markdown' : 'pdf',
    sourceFilename: t.input?.displayName || t.input?.name || path.basename(t.path),
    ...(opts.models?.workerId ? { workerId: opts.models.workerId } : {}),
    ...(Array.isArray(opts.models?.fallbackIds) ? { fallbackIds: opts.models.fallbackIds } : {}),
    ...(t.profile ? { profile: t.profile } : {}),
    ...(Array.isArray(t.glossaryDomains) ? { glossaryDomains: t.glossaryDomains } : {}),
  }

  if (t.input?.type === 'markdown') {
    createPayload.sourceText = await fs.readFile(t.path, 'utf8')
  } else {
    const stat = await fs.stat(t.path)
    const digest = await sha256File(t.path)
    createPayload.pdfSha256 = digest
    let linked = false
    try {
      await call(`/api/paper-reader/sync/link-pdf/${encodeURIComponent(t.id)}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ sha256: digest }),
      })
      linked = true
    } catch (err) {
      if (err?.status !== 404) throw err
    }
    if (!linked) {
      await uploadPdfToCloud(fetchImpl, cloudUrl, token, t.id, t.path, digest, stat.size, null, { vaultName: cfg.vaultName })
    }
  }

  const localChapters = await json(path.join(manager.aiDir(t), 'chapters.json'), null)
  if (Array.isArray(localChapters) && localChapters.length) {
    createPayload.chapters = localChapters
  }

  // Carry over already-completed local artifacts (e.g., locally transcribed PDF -> cloud translation/review)
  const handoff = {}
  if (t.input?.type === 'pdf' && t.stages?.assemble?.state === 'done') {
    const origPath = await manager.original(t).catch(() => null)
    if (origPath && await exists(origPath)) {
      handoff.originalMarkdown = await fs.readFile(origPath, 'utf8')
      handoff.originalSourceMap = await json(sourceMapPath(origPath), null)
      handoff.inspection = t.inspection ?? null
      handoff.scope = t.scope ?? null
      handoff.stages = { ...(handoff.stages ?? {}), inspect: t.stages.inspect, normalize: t.stages.normalize, images: t.stages.images, prepare: t.stages.prepare, transcribe: t.stages.transcribe, verify: t.stages.verify, assemble: t.stages.assemble }
    }
  }
  if (t.stages?.glossary?.state === 'done' && t.glossaryReport?.schemaVersion === 4) {
    const gPath = path.join(manager.dir(t.id), 'glossary.json')
    const rPath = path.join(manager.dir(t.id), 'glossary/pipeline-receipt.json')
    if (await exists(gPath) && await exists(rPath)) {
      handoff.glossary = await json(gPath, null)
      handoff.glossaryReceipt = await json(rPath, null)
      handoff.glossaryReport = t.glossaryReport
      handoff.stages = { ...(handoff.stages ?? {}), glossary: t.stages.glossary }
    }
  }
  if (t.stages?.translationCheck?.state === 'done' && t.translationReport?.passed) {
    const trPath = t.translationPath ?? path.join(manager.dir(t.id), 'translation/translated.md')
    if (await exists(trPath)) {
      handoff.translatedMarkdown = await fs.readFile(trPath, 'utf8')
      handoff.translationSourceMap = await json(sourceMapPath(trPath), null)
      handoff.alignment = await json(path.join(manager.dir(t.id), 'translation/alignment.json'), null)
      handoff.translationReport = t.translationReport
      handoff.stages = { ...(handoff.stages ?? {}), lgProject: t.stages.lgProject, translate: t.stages.translate, translationCheck: t.stages.translationCheck }
    }
  }
  if (Object.keys(handoff).length) {
    createPayload.handoff = handoff
  }

  // 2. Create or sync task metadata on cloud
  await call('/api/paper-reader/cloud-pipeline/tasks', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(createPayload),
  })

  // 3. Start cloud execution (unless syncOnly === true)
  const remote = opts.syncOnly === true
    ? await call(`/api/paper-reader/cloud-pipeline/tasks/${encodeURIComponent(t.id)}`)
    : await call(`/api/paper-reader/cloud-pipeline/tasks/${encodeURIComponent(t.id)}/run`, {
        method: 'POST',
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify({
          stage: opts.stage,
          autoChainAll: opts.autoChainAll === true,
          models: opts.models ?? {},
          options: opts.options ?? {},
        }),
      })

  return manager.locked(taskId, async () => {
    const cur = await manager.get(taskId)
    cur.executionTarget = 'cloud'
    cur.cloudExecution = {
      ...buildCloudSnapshot(remote, cloudUrl, cur.cloudExecution),
      dispatchedAt: cur.cloudExecution?.dispatchedAt ?? new Date().toISOString(),
      models: opts.models ?? cur.cloudExecution?.models ?? {},
    }
    cur.state = remote.state
    cur.stage = remote.stage
    cur.message = `☁ 云端：${remote.message || '已派发到云服务端执行'}`
    return manager.save(cur)
  })
}

export async function syncCloudTaskStatus(manager, taskId, { autoPull = false } = {}) {
  const t = await manager.get(taskId)
  if (t.executionTarget !== 'cloud' && !t.cloudExecution?.cloudTaskId) {
    return t
  }
  const { data: remote, cloudUrl } = await callCloudRoot(
    manager,
    `/api/paper-reader/cloud-pipeline/tasks/${encodeURIComponent(taskId)}`,
  )

  const updated = await manager.locked(taskId, async () => {
    const cur = await manager.get(taskId)
    cur.cloudExecution = buildCloudSnapshot(remote, cloudUrl, cur.cloudExecution)
    if (!manager.active.has(taskId) && cur.executionTarget === 'cloud') {
      cur.state = remote.state
      cur.stage = remote.stage
      cur.message = remote.message ? `☁ 云端：${remote.message}` : cur.message
      if (remote.inspection && !cur.inspection) cur.inspection = remote.inspection
      if (remote.profileAnalysis) cur.profileAnalysis = remote.profileAnalysis
      if (remote.profile && !cur.profile?.confirmed) {
        cur.profile = { ...remote.profile, source_fingerprint: cur.input?.fingerprint ?? remote.profile.source_fingerprint }
      }
      if (remote.stages && typeof remote.stages === 'object') {
        cur.stages = { ...(cur.stages ?? {}), ...remote.stages }
      }
      if (remote.glossaryProgress) cur.glossaryProgress = remote.glossaryProgress
      if (remote.translationProgress) cur.translationProgress = remote.translationProgress
      if (remote.reviewProgress) cur.reviewProgress = remote.reviewProgress
    }
    return manager.save(cur)
  })

  const shouldPull = autoPull
    && remote.state === 'idle'
    && (remote.translationReport?.passed || remote.publication?.published)
    && updated.cloudExecution?.lastPulledUpdatedAt !== remote.updatedAt
  if (shouldPull) {
    return pullCloudTaskResult(manager, taskId)
  }
  return updated
}

export async function stopCloudTask(manager, taskId) {
  const { data: remote, cloudUrl } = await callCloudRoot(
    manager,
    `/api/paper-reader/cloud-pipeline/tasks/${encodeURIComponent(taskId)}/stop`,
    { method: 'POST' },
  )
  return manager.locked(taskId, async () => {
    const cur = await manager.get(taskId)
    cur.cloudExecution = buildCloudSnapshot(remote, cloudUrl, cur.cloudExecution)
    if (!manager.active.has(taskId) && cur.executionTarget === 'cloud') {
      cur.state = remote.state
      cur.stage = remote.stage
      cur.message = `☁ 云端：${remote.message || '云端任务已停止'}`
    }
    return manager.save(cur)
  })
}

export async function pullCloudTaskResult(manager, taskId, { switchToLocal = false } = {}) {
  const { data: exported, cloudUrl } = await callCloudRoot(
    manager,
    `/api/paper-reader/cloud-pipeline/tasks/${encodeURIComponent(taskId)}/export-result`,
  )
  const remote = exported?.task
  const art = exported?.artifacts ?? {}
  if (!remote) throw new Error('云端返回的任务导出数据无效')

  return manager.locked(taskId, async () => {
    const t = await manager.get(taskId)
    if (manager.active.has(taskId)) throw new Error('任务正在本地运行，不能拉取覆盖')
    const taskDir = manager.dir(taskId)

    // 1. Original markdown (for PDF tasks transcribed in the cloud)
    let localOrigPath = t.input?.type === 'markdown' ? t.path : null
    if (t.input?.type === 'pdf' && typeof art.originalMarkdown === 'string') {
      const bookDir = path.join(manager.aiDir(t), 'book')
      await fs.mkdir(bookDir, { recursive: true })
      const safeBase = String(t.name || taskId).replace(/[\/\\:\0\s]+/g, '_').slice(0, 64)
      localOrigPath = path.join(bookDir, `${safeBase}-full.md`)
      await fs.writeFile(localOrigPath, art.originalMarkdown, { mode: 0o600 })
      if (art.originalSourceMap) {
        const mapData = {
          ...art.originalSourceMap,
          pdf: {
            ...(art.originalSourceMap.pdf ?? {}),
            file: path.relative(path.dirname(localOrigPath), t.path),
          },
        }
        await writeSourceMap(localOrigPath, mapData)
      }
    }

    // 2. Glossary
    if (art.glossary !== null && art.glossary !== undefined) {
      await atomic(path.join(taskDir, 'glossary.json'), art.glossary)
    }
    if (art.glossaryReceipt) {
      await atomic(path.join(taskDir, 'glossary/pipeline-receipt.json'), art.glossaryReceipt)
    }
    if (art.glossaryReviewIssues !== null && art.glossaryReviewIssues !== undefined) {
      await atomic(path.join(taskDir, 'glossary/review-issues.json'), art.glossaryReviewIssues)
    }

    // 3. Translated markdown & alignment
    let localTransPath = null
    if (typeof art.translatedMarkdown === 'string') {
      localTransPath = path.join(taskDir, 'translation/translated.md')
      await fs.mkdir(path.dirname(localTransPath), { recursive: true })
      await fs.writeFile(localTransPath, art.translatedMarkdown, { mode: 0o600 })
      if (art.translationSourceMap) {
        const pdfRel = t.input?.type === 'pdf' ? path.relative(path.dirname(localTransPath), t.path) : art.translationSourceMap.pdf?.file
        await writeSourceMap(localTransPath, {
          ...art.translationSourceMap,
          ...(pdfRel ? { pdf: { ...(art.translationSourceMap.pdf ?? {}), file: pdfRel } } : {}),
        })
      }
      if (art.alignment) await atomic(path.join(taskDir, 'translation/alignment.json'), art.alignment)
      if (art.typography) await atomic(path.join(taskDir, 'translation/typography.json'), art.typography)
      t.translationPath = localTransPath
    }

    // 4. Review report
    let localReviewPath = null
    if (typeof art.reviewReport === 'string') {
      localReviewPath = path.join(taskDir, 'review/report.md')
      await fs.mkdir(path.dirname(localReviewPath), { recursive: true })
      await fs.writeFile(localReviewPath, art.reviewReport, { mode: 0o600 })
    }

    // 5. Merge metadata & stages
    t.stages = { ...(t.stages ?? {}), ...(remote.stages ?? {}) }
    if (remote.inspection) t.inspection = remote.inspection
    if (remote.profile) {
      t.profile = { ...remote.profile, source_fingerprint: t.input?.fingerprint ?? remote.profile.source_fingerprint }
      await atomic(path.join(taskDir, 'profile.json'), t.profile)
    }
    if (remote.profileAnalysis) t.profileAnalysis = remote.profileAnalysis
    if (remote.scope) t.scope = remote.scope
    if (remote.glossaryReport) t.glossaryReport = remote.glossaryReport
    if (remote.translationReport) {
      t.translationReport = remote.translationReport
      await atomic(path.join(taskDir, 'translation-report.json'), remote.translationReport)
    }
    if (remote.review) {
      t.review = {
        ...remote.review,
        ...(localReviewPath ? { report: localReviewPath, reportFingerprint: hash(art.reviewReport) } : {}),
      }
    }
    if (remote.publication?.published) {
      t.publication = {
        published: true,
        validated: true,
        publishedAt: remote.publication.publishedAt ?? new Date().toISOString(),
        source: 'cloud-pipeline',
      }
    }
    t.state = remote.state
    t.stage = remote.stage
    if (switchToLocal) {
      t.executionTarget = 'local'
      if (t.stages?.translationCheck?.state === 'done' && t.stages?.review?.state !== 'done') {
        delete t.stages.review
        t.stage = 'translationCheck'
        t.state = 'idle'
      }
    }
    t.cloudExecution = {
      ...buildCloudSnapshot(remote, cloudUrl, t.cloudExecution),
      lastPulledAt: new Date().toISOString(),
      lastPulledUpdatedAt: remote.updatedAt ?? new Date().toISOString(),
    }
    t.message = remote.publication?.published
      ? '已从云端拉回全部成品，文献已入库可阅读'
      : switchToLocal
        ? '已拉回本地并切换为「本地 DSH」模式，可直接点击下一步启动本地 agy 审校与发布'
        : '已从云端拉回当前阶段产物到本地工作区'
    const saved = await manager.save(t)
    if (saved?.zotero?.itemKey) {
      void manager.syncTaskToZotero?.(saved.id, { silent: true })
    }
    return saved
  })
}

export async function fetchCloudTaskEvents(manager, taskId, { cursor = null, role = '' } = {}) {
  const qs = new URLSearchParams()
  if (cursor !== null && cursor !== undefined && cursor !== '') qs.set('cursor', String(cursor))
  if (role) qs.set('role', String(role))
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const { data } = await callCloudRoot(
    manager,
    `/api/paper-reader/cloud-pipeline/live/tasks/${encodeURIComponent(taskId)}/events${suffix}`,
  )
  return data
}

export async function fetchCloudTaskTrace(manager, taskId, requestId) {
  const { data } = await callCloudRoot(
    manager,
    `/api/paper-reader/cloud-pipeline/live/tasks/${encodeURIComponent(taskId)}/traces/${encodeURIComponent(requestId)}`,
  )
  return data
}

export async function proxyCloudTaskStream(manager, taskId, req, res, { cursor = null } = {}) {
  const { cfg, cloudUrl, token, fetchImpl } = await requireCloudRoot(manager.root, {
    index: manager.index,
    fetch: manager.fetch,
  })
  const qs = cursor !== null && cursor !== undefined && cursor !== ''
    ? `?cursor=${encodeURIComponent(String(cursor))}`
    : ''
  const targetUrl = `${cloudUrl}/api/paper-reader/cloud-pipeline/live/tasks/${encodeURIComponent(taskId)}/stream${qs}`
  const controller = new AbortController()
  const onClose = () => controller.abort()
  req.on('close', onClose)
  res.on('close', onClose)

  try {
    const upstream = await fetchImpl(targetUrl, {
      method: 'GET',
      headers: {
        authorization: `Bearer ${token}`,
        ...(cfg.vaultName ? { 'x-dsh-vault': encodeURIComponent(cfg.vaultName) } : {}),
      },
      signal: controller.signal,
    })
    if (!upstream.ok) {
      const errText = await upstream.text().catch(() => '')
      res.writeHead(upstream.status, { 'content-type': 'application/json; charset=utf-8' })
      res.end(errText || JSON.stringify({ error: `云端实时会话连接失败 (${upstream.status})` }))
      return
    }
    res.writeHead(200, {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-store, no-transform',
      connection: 'keep-alive',
      'x-accel-buffering': 'no',
    })
    res.flushHeaders?.()
    if (!upstream.body) {
      res.end()
      return
    }
    const reader = upstream.body.getReader()
    try {
      while (!controller.signal.aborted && !res.writableEnded && !res.destroyed) {
        const { value, done } = await reader.read()
        if (done) break
        if (value?.length) res.write(Buffer.from(value))
      }
    } finally {
      try { await reader.cancel() } catch {}
    }
    if (!res.writableEnded) res.end()
  } catch (err) {
    if (!controller.signal.aborted && !res.headersSent) {
      res.writeHead(502, { 'content-type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify({ error: String(err?.message ?? err) }))
    } else if (!res.writableEnded) {
      res.end()
    }
  } finally {
    req.off('close', onClose)
    res.off('close', onClose)
  }
}
