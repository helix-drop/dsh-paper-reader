import fs from 'node:fs/promises'
import { createReadStream } from 'node:fs'
import path from 'node:path'
import { createHash, randomUUID } from 'node:crypto'
import { hash, imageReferences, markdownBlocks } from './markdown.js'
import { replaceBlock } from './reader.js'
import { checkMarkdownPair } from './markdown.js'
import { resolveWorkspaceAsset } from '../../shared/workspace.js'
import { taskSourcePdf } from './source-map.js'
import { atomic, exists, json } from './tasks/shared.js'
import { collectCoverAsset, taskCoverMeta } from './cover.js'

const SYNC_CONFIG_FILE = '.pipeline/cloud-sync.json'
const PDF_CHUNK_BYTES = 2 * 1024 * 1024
const MIN_PDF_CHUNK_BYTES = 512 * 1024
const PDF_CHUNK_TIMEOUT_MS = 60_000
const PDF_CHUNK_MAX_RETRIES = 5
const PDF_UPLOAD_CONCURRENCY = 2
const pdfHashCache = new Map()

async function hashFileStream(filePath, size, mtimeMs) {
  const cacheKey = `${filePath}:${size}:${mtimeMs}`
  const cached = pdfHashCache.get(cacheKey)
  if (cached) return cached
  const digest = await new Promise((resolve, reject) => {
    const hasher = createHash('sha256')
    const stream = createReadStream(filePath)
    stream.on('data', chunk => hasher.update(chunk))
    stream.on('end', () => resolve(hasher.digest('hex')))
    stream.on('error', reject)
  })
  if (pdfHashCache.size > 200) pdfHashCache.clear()
  pdfHashCache.set(cacheKey, digest)
  return digest
}

function assetMime(filePath) {
  if (/\.png$/i.test(filePath)) return 'image/png'
  if (/\.gif$/i.test(filePath)) return 'image/gif'
  if (/\.webp$/i.test(filePath)) return 'image/webp'
  return 'image/jpeg'
}

export function normalizeCloudUrl(url) {
  const raw = String(url ?? '').trim().replace(/\/+$/, '')
  if (!raw) return ''
  let parsed
  try {
    parsed = new URL(raw)
  } catch {
    throw new Error('云服务器地址格式无效，请填写完整 http(s):// 地址')
  }
  if (!['http:', 'https:'].includes(parsed.protocol)) {
    throw new Error('云服务器地址必须以 http:// 或 https:// 开头')
  }
  return parsed.toString().replace(/\/+$/, '')
}

export async function readCloudSyncConfig(root, index = null) {
  const file = path.join(root, SYNC_CONFIG_FILE)
  const saved = await json(file, {})
  let dbVault = null
  if (index?.getSyncVault) {
    dbVault = await index.getSyncVault('primary').catch(() => null)
  }
  const cloudUrl = String(saved.cloudUrl ?? dbVault?.cloudUrl ?? '')
  const token = String(saved.token ?? dbVault?.rootKey ?? '')
  const vaultName = String(saved.vaultName ?? dbVault?.vaultName ?? '').trim().slice(0, 80)
  const autoSyncExplicit = Boolean(saved.autoSyncExplicit)
  const cfg = {
    cloudUrl,
    token,
    vaultName,
    deviceName: String(saved.deviceName ?? dbVault?.deviceName ?? 'PC DSH 主机'),
    includePdf: saved.includePdf !== undefined ? Boolean(saved.includePdf) : true,
    autoSync: autoSyncExplicit
      ? Boolean(saved.autoSync)
      : (saved.autoSync === true || Boolean(cloudUrl && token)),
    autoSyncExplicit,
    dbBacked: Boolean(dbVault?.rootKey || (index?.setSyncVault && token)),
    lastSyncAt: saved.lastSyncAt ?? null,
    lastResult: saved.lastResult ?? null,
    lastError: saved.lastError ?? null,
  }
  if (index?.setSyncVault && (cfg.cloudUrl || cfg.token || cfg.vaultName) && !dbVault?.rootKey && cfg.token) {
    await index.setSyncVault({
      cloudUrl: cfg.cloudUrl,
      vaultName: cfg.vaultName,
      rootKey: cfg.token,
      deviceName: cfg.deviceName,
    }, 'primary').catch(() => {})
  }
  return cfg
}

export async function saveCloudSyncConfig(root, patch = {}, index = null) {
  const prev = await readCloudSyncConfig(root, index)
  const cloudUrl = patch.cloudUrl !== undefined
    ? normalizeCloudUrl(patch.cloudUrl)
    : prev.cloudUrl
  let token = prev.token
  if (patch.clearToken === true) token = ''
  else if (typeof patch.token === 'string' && patch.token.trim()) token = patch.token.trim()

  const vaultName = patch.vaultName !== undefined
    ? String(patch.vaultName ?? '').replace(/[\r\n\0]+/g, ' ').trim().slice(0, 80)
    : prev.vaultName

  const autoSyncExplicit = patch.autoSync !== undefined ? true : prev.autoSyncExplicit
  const autoSync = patch.autoSync !== undefined
    ? Boolean(patch.autoSync)
    : (autoSyncExplicit ? prev.autoSync : (prev.autoSync || Boolean(cloudUrl && token)))

  const next = {
    cloudUrl,
    token,
    vaultName,
    deviceName: typeof patch.deviceName === 'string' && patch.deviceName.trim()
      ? patch.deviceName.trim().slice(0, 80)
      : prev.deviceName,
    includePdf: patch.includePdf !== undefined ? Boolean(patch.includePdf) : prev.includePdf,
    autoSync,
    autoSyncExplicit,
    lastSyncAt: patch.lastSyncAt !== undefined ? patch.lastSyncAt : prev.lastSyncAt,
    lastResult: patch.lastResult !== undefined ? patch.lastResult : prev.lastResult,
    lastError: patch.lastError !== undefined ? patch.lastError : prev.lastError,
  }
  await atomic(path.join(root, SYNC_CONFIG_FILE), next)
  if (index?.setSyncVault && (next.cloudUrl || next.token || next.vaultName)) {
    await index.setSyncVault({
      cloudUrl: next.cloudUrl,
      vaultName: next.vaultName,
      rootKey: next.token,
      deviceName: next.deviceName,
    }, 'primary').catch(() => {})
  }
  return publicSyncStatus({ ...next, dbBacked: Boolean(index?.setSyncVault && next.token) })
}

function maskSecretHint(secret) {
  const s = String(secret ?? '').trim()
  if (!s) return ''
  if (s.length <= 10) return `${s.slice(0, 2)}***${s.slice(-2)}`
  return `${s.slice(0, 4)}····${s.slice(-4)}`
}

export function publicSyncStatus(config) {
  return {
    cloudUrl: config.cloudUrl,
    vaultName: config.vaultName ?? '',
    hasToken: Boolean(config.token),
    rootKeyHint: maskSecretHint(config.token),
    dbBacked: Boolean(config.dbBacked),
    deviceName: config.deviceName,
    includePdf: config.includePdf,
    autoSync: config.autoSync,
    configured: Boolean(config.cloudUrl && config.token),
    lastSyncAt: config.lastSyncAt,
    lastResult: config.lastResult,
    lastError: config.lastError,
  }
}

export async function readCloudRecoveryRecord(root, index = null) {
  const cfg = await readCloudSyncConfig(root, index)
  return {
    cloudUrl: cfg.cloudUrl,
    vaultName: cfg.vaultName ?? '',
    rootKey: cfg.token,
    dbBacked: Boolean(cfg.dbBacked),
  }
}

async function collectReadingAssets(manager, t, reading) {
  const refs = new Set()
  const scan = text => {
    if (typeof text !== 'string' || !text.includes('![')) return
    for (const m of imageReferences(text)) {
      const ref = m.reference
      if (!ref || /^(?:https?:|data:|blob:)/i.test(ref)) continue
      refs.add(ref)
    }
  }
  for (const b of reading.blocks ?? []) {
    scan(b.text)
    scan(b.translation)
    scan(b.sourceText)
  }
  for (const b of reading.originalBlocks ?? []) scan(b.text)
  if (!refs.size) return []

  const original = t.legacy
    ? (t.legacy.artifacts.readingPath ?? t.legacy.artifacts.original)
    : await manager.original(t).catch(() => null)
  if (!original) return []
  const base = await fs.realpath(path.dirname(original)).catch(() => null)
  if (!base) return []

  const allowedRoots = (await Promise.all(
    [manager.root, manager.readingRoot, manager.publishRoot]
      .filter(Boolean)
      .map(r => fs.realpath(r).catch(() => null)),
  )).filter(Boolean)
  const assets = []
  for (const ref of refs) {
    try {
      const wanted = resolveWorkspaceAsset(manager.root, base, ref)
      const real = await fs.realpath(wanted)
      if (!allowedRoots.some(r => real.startsWith(r + path.sep))) continue
      if (!/\.(png|jpe?g|gif|webp)$/i.test(real)) continue
      const bytes = await fs.readFile(real)
      assets.push({
        ref,
        mimeType: assetMime(real),
        sha256: hash(bytes),
        dataBase64: bytes.toString('base64'),
      })
    } catch { /* 缺失的局部图片不阻断整书推送 */ }
  }
  return assets
}

export async function exportSyncBundle(manager, taskId, { includePdfMeta = true } = {}) {
  const t = await manager.get(taskId)
  const reading = await manager.reading(taskId)
  const assets = await collectReadingAssets(manager, t, reading)
  const coverAsset = await collectCoverAsset(manager, t, { backfillIfMissing: true })
  if (coverAsset) assets.push(coverAsset)
  let pdfMeta = { available: false, sha256: null, bytes: 0, filePath: null }
  if (includePdfMeta) {
    const pdfFile = await taskSourcePdf(manager, t).catch(() => null)
    if (pdfFile && await exists(pdfFile)) {
      const st = await fs.stat(pdfFile).catch(() => null)
      if (st?.isFile()) {
        const digest = await hashFileStream(pdfFile, st.size, st.mtimeMs)
        pdfMeta = {
          available: true,
          sha256: digest,
          bytes: st.size,
          filePath: pdfFile,
        }
      }
    }
  }
  const ctx = await manager.correctionContext(t).catch(() => null)
  return {
    schemaVersion: 1,
    exportedAt: new Date().toISOString(),
    libraryEntry: {
      id: t.id,
      documentId: t.documentId,
      name: t.documentTitle ?? t.name,
      kind: t.kind,
      ready: true,
      ...taskCoverMeta(t),
      updatedAt: t.updatedAt ?? new Date().toISOString(),
      ...(t.paperImport
        ? {
          author: t.paperImport.metadata?.author?.zh ?? t.paperImport.metadata?.author?.source,
          titleSource: t.paperImport.metadata?.title?.source,
          legacyPaperFile: t.paperImport.file,
        }
        : {}),
    },
    reading,
    assets,
    revisions: ctx?.record?.revisions ?? [],
    pdf: {
      available: pdfMeta.available,
      sha256: pdfMeta.sha256,
      bytes: pdfMeta.bytes,
    },
    _pdfPath: pdfMeta.filePath,
  }
}

export async function applyRemoteCorrections(manager, remoteItems = []) {
  if (!Array.isArray(remoteItems) || !remoteItems.length) return { applied: 0, skipped: 0 }
  const tasks = await manager.library()
  const byDoc = new Map()
  for (const item of tasks) {
    if (item.documentId) byDoc.set(item.documentId, item.id)
    byDoc.set(item.id, item.id)
  }

  let applied = 0
  let skipped = 0
  for (const rev of remoteItems) {
    if (!rev?.id || !rev?.documentId || !['original', 'translation'].includes(rev.view)) {
      skipped++
      continue
    }
    const taskId = byDoc.get(rev.documentId) ?? byDoc.get(rev.taskId)
    if (!taskId) {
      skipped++
      continue
    }
    try {
      await manager.locked('correction:' + rev.documentId, async () => {
        const t = await manager.get(taskId)
        const ctx = await manager.correctionContext(t)
        const existing = new Set((ctx.record?.revisions ?? []).map(r => r.id))
        if (existing.has(rev.id)) {
          skipped++
          return
        }
        const key = rev.view === 'original' ? 'source' : 'translation'
        const text = ctx.texts[key]
        if (typeof text !== 'string') {
          skipped++
          return
        }
        let targetBlockId = rev.blockId
        const current = await manager.reading(taskId)
        if (!current.standaloneView && rev.view === 'translation') {
          const idx = current.blocks.findIndex(b => b.id === rev.blockId)
          targetBlockId = idx >= 0 ? markdownBlocks(text)[idx]?.id : rev.blockId
        }
        const blocks = markdownBlocks(text)
        const block = blocks.find(b => b.id === targetBlockId)
        if (!block) {
          skipped++
          return
        }
        // Only apply if current text still matches beforeText or hasn't diverged
        if (rev.beforeText && block.text !== rev.beforeText && block.text !== rev.afterText) {
          skipped++
          return
        }
        if (block.text === rev.afterText) {
          skipped++
          return
        }
        const next = replaceBlock(text, targetBlockId, rev.afterText)
        await fs.mkdir(ctx.directory, { recursive: true })
        const files = { ...ctx.record?.files }
        const baseFile = `${ctx.baseVersion}-${rev.view}-base.md`
        if (!await exists(path.join(ctx.directory, baseFile))) {
          await fs.writeFile(path.join(ctx.directory, baseFile), text, { flag: 'wx', mode: 0o600 })
        }
        files[rev.view] = baseFile
        ctx.texts[key] = next
        const record = {
          schemaVersion: 1,
          storageVersion: 2,
          documentId: t.documentId,
          baseVersion: ctx.baseVersion,
          files,
          texts: {
            ...ctx.record?.texts,
            ...Object.fromEntries(
              ['original', 'translation']
                .filter(v => v === rev.view || ctx.record?.files?.[v])
                .map(v => [v, ctx.texts[v === 'original' ? 'source' : 'translation']]),
            ),
          },
          revisions: [
            ...(ctx.record?.revisions ?? []),
            {
              id: rev.id,
              view: rev.view,
              blockId: rev.blockId,
              at: rev.at ?? new Date().toISOString(),
              beforeText: block.text,
              afterText: rev.afterText,
              beforeFingerprint: hash(text),
              afterFingerprint: hash(next),
              reason: String(rev.reason ?? '来自云端移动设备修订').slice(0, 2000),
              sourceDevice: rev.deviceName ?? 'mobile',
            },
          ],
          structuralCheck: ctx.texts.source && ctx.texts.translation
            ? checkMarkdownPair(ctx.texts.source, ctx.texts.translation)
            : null,
          semanticVerified: false,
        }
        await atomic(ctx.manifest, record)
        applied++
      })
    } catch {
      skipped++
    }
  }
  return { applied, skipped }
}

export async function cloudFetch(fetchImpl, cloudUrl, token, route, options = {}) {
  const { vaultName = '', timeoutMs = 0, signal: outerSignal, ...fetchOpts } = options
  const headers = {
    ...(fetchOpts.headers ?? {}),
    authorization: `Bearer ${token}`,
    ...(vaultName ? { 'x-dsh-vault': encodeURIComponent(vaultName) } : {}),
  }
  let ctrl = null
  let timer = null
  let onOuterAbort = null
  let timedOut = false
  if (timeoutMs > 0 || outerSignal) {
    ctrl = new AbortController()
    if (outerSignal) {
      if (outerSignal.aborted) ctrl.abort()
      else {
        onOuterAbort = () => ctrl.abort()
        outerSignal.addEventListener('abort', onOuterAbort, { once: true })
      }
    }
    if (timeoutMs > 0) {
      timer = setTimeout(() => {
        timedOut = true
        ctrl.abort()
      }, timeoutMs)
    }
  }
  let res
  try {
    res = await fetchImpl(`${cloudUrl}${route}`, { ...fetchOpts, headers, ...(ctrl ? { signal: ctrl.signal } : {}) })
  } catch (err) {
    if (timedOut) {
      const te = new Error(`云端同步请求超时 (${Math.round(timeoutMs / 1000)}s)`)
      te.code = 'ETIMEDOUT'
      te.retryable = true
      throw te
    }
    throw err
  } finally {
    if (timer) clearTimeout(timer)
    if (outerSignal && onOuterAbort) outerSignal.removeEventListener('abort', onOuterAbort)
  }
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    data = { error: text }
  }
  if (!res.ok) {
    let message = String(data?.error || '').trim()
    if (/^\s*</.test(message)) {
      const titleMatch = message.match(/<title[^>]*>([\s\S]*?)<\/title>/i)
      message = (titleMatch ? titleMatch[1] : message.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim()
    }
    const err = new Error(message || `云端同步请求失败 (${res.status})`)
    err.status = res.status
    throw err
  }
  return data
}

export async function requireCloudRoot(root, options = {}) {
  const cfg = await readCloudSyncConfig(root, options.index ?? null)
  const cloudUrl = options.cloudUrl ? normalizeCloudUrl(options.cloudUrl) : cfg.cloudUrl
  const token = options.token || cfg.token
  if (!cloudUrl || !token) {
    throw new Error('请先配置云服务器地址与本机恢复密钥 (Root Key)')
  }
  return { cfg, cloudUrl, token, fetchImpl: options.fetch ?? fetch }
}

export async function cloudAuthStatus(root, options = {}) {
  const { cfg, cloudUrl, token, fetchImpl } = await requireCloudRoot(root, options)
  const remote = await cloudFetch(fetchImpl, cloudUrl, token, '/api/paper-reader/sync/auth/status')
  if (remote.vaultName && !cfg.vaultName) {
    await saveCloudSyncConfig(root, { vaultName: remote.vaultName }, options.index ?? null).catch(() => {})
  }
  return {
    ...remote,
    vaultName: remote.vaultName || cfg.vaultName || '',
    dbBacked: cfg.dbBacked,
    rootKeyHint: maskSecretHint(token),
  }
}

export async function bindCloudVault(root, vaultName, options = {}) {
  const clean = String(vaultName ?? '').replace(/[\r\n\0]+/g, ' ').trim().slice(0, 80)
  if (!clean) throw new Error('请输入要绑定的书库名称')
  const { cloudUrl, token, fetchImpl } = await requireCloudRoot(root, options)
  const remote = await cloudFetch(fetchImpl, cloudUrl, token, '/api/paper-reader/sync/auth/bind-vault', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ vaultName: clean, force: options.force === true }),
  })
  await saveCloudSyncConfig(root, { vaultName: remote.vaultName || clean }, options.index ?? null)
  return remote
}

export async function generateCloudPairingCode(root, options = {}) {
  const { cfg, cloudUrl, token, fetchImpl } = await requireCloudRoot(root, options)
  const res = await cloudFetch(fetchImpl, cloudUrl, token, '/api/paper-reader/sync/auth/pair-code', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ deviceHint: options.deviceHint ?? '' }),
  })
  return { ...res, cloudUrl, vaultName: res.vaultName || cfg.vaultName || '' }
}

export async function revokeCloudDevice(root, deviceId, options = {}) {
  const { cloudUrl, token, fetchImpl } = await requireCloudRoot(root, options)
  return cloudFetch(fetchImpl, cloudUrl, token, '/api/paper-reader/sync/auth/revoke-device', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ deviceId }),
  })
}

export async function setCloudPairingEnabled(root, enabled, options = {}) {
  const { cloudUrl, token, fetchImpl } = await requireCloudRoot(root, options)
  return cloudFetch(fetchImpl, cloudUrl, token, '/api/paper-reader/sync/auth/pairing-toggle', {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ enabled: Boolean(enabled) }),
  })
}

function computeMissingPdfChunks(totalBytes, receivedRanges = [], chunkBytes = PDF_CHUNK_BYTES) {
  const sorted = (Array.isArray(receivedRanges) ? receivedRanges : [])
    .filter(r => Array.isArray(r) && r.length === 2 && r[1] > r[0])
    .sort((a, b) => a[0] - b[0])
  const gaps = []
  let cursor = 0
  for (const [s, e] of sorted) {
    if (s > cursor) gaps.push([cursor, Math.min(s, totalBytes)])
    if (e > cursor) cursor = Math.min(e, totalBytes)
  }
  if (cursor < totalBytes) gaps.push([cursor, totalBytes])
  const chunks = []
  const size = Math.max(MIN_PDF_CHUNK_BYTES, Number(chunkBytes) || PDF_CHUNK_BYTES)
  for (const [gs, ge] of gaps) {
    for (let off = gs; off < ge; off += size) {
      chunks.push({ offset: off, length: Math.min(size, ge - off) })
    }
  }
  return chunks
}

function isRetryableChunkError(err) {
  if (!err) return false
  if (err.retryable || err.code === 'ETIMEDOUT') return true
  const st = Number(err.status || 0)
  if (st === 408 || st === 429 || st >= 500) return true
  if (st === 400 && /分片校验失败/.test(String(err.message || ''))) return true
  if (!st) return true // network socket reset / fetch failed
  return false
}

const waitMs = ms => new Promise(resolve => setTimeout(resolve, ms))

export async function uploadPdfToCloud(fetchImpl, cloudUrl, token, taskId, pdfPath, sha256, bytesTotal, onProgress, options = {}) {
  const encodedId = encodeURIComponent(taskId)
  const vaultName = options.vaultName || ''
  let activeChunkBytes = Math.max(MIN_PDF_CHUNK_BYTES, Number(options.chunkBytes) || PDF_CHUNK_BYTES)
  const timeoutMs = Number(options.timeoutMs) || PDF_CHUNK_TIMEOUT_MS
  const maxRetries = options.maxRetries ?? PDF_CHUNK_MAX_RETRIES
  const retryBaseMs = options.retryBaseMs ?? 1000
  const signal = options.signal

  if (bytesTotal <= activeChunkBytes) {
    const pdfBytes = await fs.readFile(pdfPath)
    let lastErr = null
    for (let attempt = 0; attempt <= 2; attempt++) {
      try {
        return await cloudFetch(
          fetchImpl,
          cloudUrl,
          token,
          `/api/paper-reader/sync/push-pdf/${encodedId}?sha256=${encodeURIComponent(sha256)}`,
          {
            method: 'POST',
            headers: { 'content-type': 'application/pdf' },
            body: pdfBytes,
            vaultName,
            timeoutMs,
            signal,
          },
        )
      } catch (err) {
        lastErr = err
        if (signal?.aborted || !isRetryableChunkError(err) || attempt === 2) throw err
        await waitMs(Math.min(8000, retryBaseMs * (2 ** attempt)))
      }
    }
    throw lastErr
  }

  const cleanSha = String(sha256 || '').trim().toLowerCase()
  const uploadId = cleanSha ? `pdf-${cleanSha.slice(0, 32)}` : randomUUID()
  let resumableServer = false
  let receivedRanges = []
  let uploadedBytes = 0
  let resumed = false

  try {
    const st = await cloudFetch(
      fetchImpl,
      cloudUrl,
      token,
      `/api/paper-reader/sync/pdf-upload-status/${encodedId}?uploadId=${encodeURIComponent(uploadId)}&total=${bytesTotal}&sha256=${encodeURIComponent(cleanSha)}`,
      { vaultName, timeoutMs: 15_000, signal },
    )
    resumableServer = true
    if (st?.exists && st?.matchesExpected && Array.isArray(st.ranges) && st.receivedBytes > 0) {
      receivedRanges = st.ranges
      uploadedBytes = Math.min(bytesTotal, Number(st.receivedBytes) || 0)
      resumed = true
    }
  } catch (err) {
    if (err?.status !== 404) {
      // Transient status probe failure falls back safely to sequential start
      resumableServer = false
    }
  }

  const queue = computeMissingPdfChunks(bytesTotal, receivedRanges, activeChunkBytes)
  let effectiveConcurrency = resumableServer ? Math.max(1, Math.min(4, Number(options.concurrency) || PDF_UPLOAD_CONCURRENCY)) : 1
  const startedAt = Date.now()
  let newlyUploadedBytes = 0
  let fallbackToStream = false
  let fatalErr = null

  if (resumed && uploadedBytes > 0) {
    const pct = Math.min(100, Math.round((uploadedBytes / bytesTotal) * 100))
    onProgress?.({
      detail: `断点续传 PDF ${pct}% (${Math.round(uploadedBytes / 1048576)}/${Math.max(1, Math.round(bytesTotal / 1048576))} MB)`,
      resumed: true,
    })
  }

  const fh = await fs.open(pdfPath, 'r')
  try {
    const runWorker = async workerIdx => {
      while (!fatalErr && !fallbackToStream && !signal?.aborted) {
        if (workerIdx >= effectiveConcurrency) return
        const item = queue.shift()
        if (!item) return

        const buf = Buffer.allocUnsafe(item.length)
        const { bytesRead } = await fh.read(buf, 0, item.length, item.offset)
        if (!bytesRead) continue
        const slice = buf.subarray(0, bytesRead)
        const chunkSha = createHash('sha256').update(slice).digest('hex')

        let chunkOk = false
        let splitDone = false
        for (let attempt = 0; attempt <= maxRetries; attempt++) {
          if (signal?.aborted) throw new Error('上传已取消')
          try {
            await cloudFetch(
              fetchImpl,
              cloudUrl,
              token,
              `/api/paper-reader/sync/push-pdf-chunk/${encodedId}?uploadId=${encodeURIComponent(uploadId)}&offset=${item.offset}&total=${bytesTotal}&sha256=${encodeURIComponent(cleanSha)}`,
              {
                method: 'POST',
                headers: {
                  'content-type': 'application/octet-stream',
                  'x-chunk-sha256': chunkSha,
                },
                body: slice,
                vaultName,
                timeoutMs,
                signal,
              },
            )
            chunkOk = true
            break
          } catch (err) {
            if (item.offset === 0 && err?.status === 404) {
              fallbackToStream = true
              return
            }
            if (err?.status === 413 && bytesRead > MIN_PDF_CHUNK_BYTES) {
              const half = Math.max(MIN_PDF_CHUNK_BYTES, Math.floor(bytesRead / 2))
              activeChunkBytes = Math.min(activeChunkBytes, half)
              effectiveConcurrency = 1
              queue.unshift(
                { offset: item.offset, length: half },
                { offset: item.offset + half, length: bytesRead - half },
              )
              splitDone = true
              break
            }
            if (!isRetryableChunkError(err) || attempt === maxRetries) {
              fatalErr = err
              return
            }
            effectiveConcurrency = 1
            const delay = Math.min(12_000, retryBaseMs * (2 ** attempt))
            onProgress?.({
              detail: `PDF 分片重试 (${attempt + 1}/${maxRetries}) · ${Math.round(uploadedBytes / 1048576)}/${Math.max(1, Math.round(bytesTotal / 1048576))} MB`,
            })
            await waitMs(delay)
          }
        }
        if (splitDone) continue
        if (!chunkOk) return

        uploadedBytes = Math.min(bytesTotal, uploadedBytes + bytesRead)
        newlyUploadedBytes += bytesRead
        const elapsedSec = Math.max(0.2, (Date.now() - startedAt) / 1000)
        const mbPerSec = (newlyUploadedBytes / 1048576 / elapsedSec).toFixed(1)
        const pct = Math.min(100, Math.round((uploadedBytes / bytesTotal) * 100))
        const verb = resumed ? '续传 PDF 分片' : '上传 PDF 分片'
        onProgress?.({
          detail: `${verb} ${pct}% (${Math.round(uploadedBytes / 1048576)}/${Math.max(1, Math.round(bytesTotal / 1048576))} MB · ${mbPerSec} MB/s)`,
        })
      }
    }

    const workers = Array.from({ length: effectiveConcurrency }, (_, idx) => runWorker(idx))
    await Promise.all(workers)
  } finally {
    await fh.close()
  }

  if (fatalErr) throw fatalErr

  if (fallbackToStream) {
    return cloudFetch(
      fetchImpl,
      cloudUrl,
      token,
      `/api/paper-reader/sync/push-pdf/${encodedId}?sha256=${encodeURIComponent(sha256)}`,
      {
        method: 'POST',
        headers: {
          'content-type': 'application/pdf',
          'content-length': String(bytesTotal),
        },
        body: createReadStream(pdfPath),
        duplex: 'half',
        vaultName,
        signal,
      },
    )
  }

  onProgress?.({ detail: '校验并合并 PDF 分片...' })
  let commitErr = null
  for (let attempt = 0; attempt <= 2; attempt++) {
    try {
      return await cloudFetch(fetchImpl, cloudUrl, token, `/api/paper-reader/sync/commit-pdf/${encodedId}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ uploadId, sha256: cleanSha, totalBytes: bytesTotal }),
        vaultName,
        timeoutMs: 180_000,
        signal,
      })
    } catch (err) {
      commitErr = err
      if (signal?.aborted || !isRetryableChunkError(err) || attempt === 2) throw err
      await waitMs(Math.min(8000, retryBaseMs * (2 ** attempt)))
    }
  }
  throw commitErr
}

export async function syncWithCloud(manager, options = {}) {
  const index = options.index ?? manager.index ?? null
  const config = await readCloudSyncConfig(manager.root, index)
  const cloudUrl = options.cloudUrl ? normalizeCloudUrl(options.cloudUrl) : config.cloudUrl
  const token = options.token || config.token
  if (!cloudUrl || !token) {
    throw new Error('请先配置轻量云服务器地址与同步密钥 (Token)')
  }

  const fetchImpl = options.fetch ?? manager.fetch ?? fetch
  const includePdf = options.includePdf !== undefined ? Boolean(options.includePdf) : config.includePdf
  const callCloud = (route, opts = {}) => cloudFetch(fetchImpl, cloudUrl, token, route, {
    vaultName: config.vaultName,
    ...opts,
  })
  const report = patch => {
    try { options.onProgress?.(patch) } catch {}
  }

  try {
    if (config.lastError) {
      await saveCloudSyncConfig(manager.root, { lastError: null }, index).catch(() => {})
    }
    // 1. Pull remote state (progress, bookmarks, corrections, manifest)
    report({ phase: 'pull', detail: '拉取云端进度、书签与勘误...' })
    const remote = await callCloud('/api/paper-reader/sync/pull-state')
    const progressRes = await manager.progressStore.merge(remote.progress ?? {})
    const bookmarkRes = await manager.bookmarkStore.mergeState(remote.bookmarksState ?? {})
    const correctionRes = await applyRemoteCorrections(manager, remote.revisions ?? [])

    // 2. Push local ready library text bundles first
    const library = await manager.library()
    const remoteManifest = remote.manifest ?? {}
    let pushedBooks = 0
    let pushedPdfs = 0

    const targetIds = Array.isArray(options.taskIds) && options.taskIds.length
      ? new Set(options.taskIds)
      : null
    const items = targetIds ? library.filter(item => targetIds.has(item.id)) : library
    report({ phase: 'bundles', totalBooks: items.length, completedBooks: 0, detail: '同步文献正文与附件...' })

    const pdfQueue = []
    for (let i = 0; i < items.length; i++) {
      const item = items[i]
      report({ phase: 'bundles', currentBook: item.name ?? item.id, completedBooks: i, totalBooks: items.length })
      const bundle = await exportSyncBundle(manager, item.id, { includePdfMeta: includePdf })
      const remoteEntry = remoteManifest[item.id]
      const missingCloudCoverAsset = Boolean(bundle.libraryEntry.hasCover) && remoteEntry?.hasCoverAsset === false
      const coverChanged = !remoteEntry
        || !('hasCover' in remoteEntry)
        || Boolean(remoteEntry.hasCover) !== Boolean(bundle.libraryEntry.hasCover)
        || (remoteEntry.coverSha256 ?? null) !== (bundle.libraryEntry.coverSha256 ?? null)
        || (remoteEntry.coverPage ?? null) !== (bundle.libraryEntry.coverPage ?? null)
        || missingCloudCoverAsset
      const versionChanged = !remoteEntry || remoteEntry.version !== bundle.reading.version || coverChanged || options.force === true

      if (versionChanged) {
        const { _pdfPath, ...payload } = bundle
        await callCloud('/api/paper-reader/sync/push-bundle', {
          method: 'POST',
          headers: { 'content-type': 'application/json; charset=utf-8' },
          body: JSON.stringify(payload),
        })
        pushedBooks++
      }

      if (includePdf && bundle._pdfPath && bundle.pdf.sha256) {
        const needPdf = !remoteEntry?.pdfSha256 || remoteEntry.pdfSha256 !== bundle.pdf.sha256 || options.force === true
        if (needPdf) {
          pdfQueue.push({
            id: item.id,
            name: item.name ?? item.id,
            pdfPath: bundle._pdfPath,
            sha256: bundle.pdf.sha256,
            bytes: bundle.pdf.bytes,
          })
        }
      }
    }

    // 3. Push merged progress, bookmarksState, folders, itemMeta, and pending deletions
    report({ phase: 'state', currentBook: '', completedBooks: items.length, totalBooks: items.length, detail: '同步进度、书签、分类与删除状态...' })
    const pendingDeleteIds = manager.deletedTasks
      ? await manager.deletedTasks.pendingCloudDeletions()
      : []
    const [folders, itemMeta, progress, bookmarksState, latestLibrary, pipelineNotices] = await Promise.all([
      manager.folders(),
      manager.itemMeta(),
      manager.progressStore.list(),
      manager.bookmarkStore.exportState(),
      pushedBooks > 0 ? manager.library() : Promise.resolve(library),
      manager.notices?.list?.() ?? Promise.resolve(null),
    ])
    const pushStateRes = await callCloud('/api/paper-reader/sync/push-state', {
      method: 'POST',
      headers: { 'content-type': 'application/json; charset=utf-8' },
      body: JSON.stringify({
        deviceName: config.deviceName,
        folders,
        itemMeta,
        progress,
        bookmarksState,
        documentsMeta: latestLibrary.map(item => ({
          id: item.id,
          documentId: item.documentId,
          name: item.name,
          author: item.author,
          titleSource: item.titleSource,
          kind: item.kind,
          legacyPaperFile: item.legacyPaperFile,
          hasCover: Boolean(item.hasCover),
          coverPage: item.coverPage ?? null,
          coverSha256: item.coverSha256 ?? null,
        })),
        ...(pendingDeleteIds.length ? { deleteTaskIds: pendingDeleteIds } : {}),
        ...(Array.isArray(pipelineNotices) ? { pipelineNotices } : {}),
      }),
    })
    if (pendingDeleteIds.length && Array.isArray(pushStateRes?.deletedTaskIds)) {
      await manager.deletedTasks.ackCloudDeletions(pushStateRes.deletedTaskIds)
    }

    // 4. Upload needed PDFs (deduplicating via server-side SHA-256 link when available)
    const pdfErrors = []
    let deduplicatedPdfs = 0
    const knownPdfHashes = new Set(
      (Array.isArray(remote.knownPdfSha256) ? remote.knownPdfSha256 : [])
        .map(s => String(s).toLowerCase()),
    )
    for (let i = 0; i < pdfQueue.length; i++) {
      const pdfJob = pdfQueue[i]
      const digest = String(pdfJob.sha256 || '').toLowerCase()
      if (digest && knownPdfHashes.has(digest)) {
        try {
          report({
            phase: 'pdfs',
            currentBook: pdfJob.name,
            completedBooks: i,
            totalBooks: pdfQueue.length,
            detail: '云端已有同指纹 PDF，秒传关联...',
          })
          await callCloud(
            `/api/paper-reader/sync/link-pdf/${encodeURIComponent(pdfJob.id)}`,
            {
              method: 'POST',
              headers: { 'content-type': 'application/json; charset=utf-8' },
              body: JSON.stringify({ sha256: digest }),
            },
          )
          pushedPdfs++
          deduplicatedPdfs++
          continue
        } catch (err) {
          if (err?.status !== 404) {
            pdfErrors.push(`${pdfJob.name}: ${String(err?.message ?? err)}`)
            continue
          }
        }
      }
      report({
        phase: 'pdfs',
        currentBook: pdfJob.name,
        completedBooks: i,
        totalBooks: pdfQueue.length,
        detail: `准备上传原 PDF (${Math.max(1, Math.round(pdfJob.bytes / 1048576))} MB)...`,
      })
      try {
        await uploadPdfToCloud(
          fetchImpl,
          cloudUrl,
          token,
          pdfJob.id,
          pdfJob.pdfPath,
          pdfJob.sha256,
          pdfJob.bytes,
          p => report({ phase: 'pdfs', currentBook: pdfJob.name, completedBooks: i, totalBooks: pdfQueue.length, ...p }),
          { vaultName: config.vaultName },
        )
        pushedPdfs++
        if (digest) knownPdfHashes.add(digest)
      } catch (err) {
        pdfErrors.push(`${pdfJob.name}: ${String(err?.message ?? err)}`)
      }
    }

    const summary = {
      ok: pdfErrors.length === 0,
      syncedAt: new Date().toISOString(),
      libraryCount: library.length,
      pushedBooks,
      pushedPdfs,
      deduplicatedPdfs,
      renamedBooks: pushStateRes?.renamedBooks ?? 0,
      deletedCloudBooks: Array.isArray(pushStateRes?.deletedTaskIds) ? pushStateRes.deletedTaskIds.length : 0,
      pulledProgress: progressRes.merged,
      pulledBookmarks: bookmarkRes.merged,
      appliedCorrections: correctionRes.applied,
      ...(pdfErrors.length ? { pdfErrors } : {}),
    }
    const errText = pdfErrors.length ? `部分 PDF 上传失败：${pdfErrors.join('；')}` : null
    await saveCloudSyncConfig(manager.root, {
      lastSyncAt: summary.syncedAt,
      lastResult: summary,
      lastError: errText,
    }, index)
    if (pdfErrors.length) {
      throw new Error(errText)
    }
    return summary
  } catch (err) {
    await saveCloudSyncConfig(manager.root, {
      lastError: String(err?.message ?? err),
    }, index).catch(() => {})
    throw err
  }
}
