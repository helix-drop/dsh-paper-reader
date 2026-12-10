import { offlineDb } from './offline-db.js'

export const PDF_DOWNLOAD_CHUNK_BYTES = 2 * 1024 * 1024

function parseContentRangeTotal(headerVal) {
  const m = /bytes\s+\d+-\d+\/(\d+)/i.exec(String(headerVal || ''))
  return m ? Number(m[1]) : 0
}

export function normalizeLanConfig(settings) {
  const raw = String(settings?.lanUrl || '').trim()
  let url = ''
  let pin = String(settings?.lanPin || '').trim()
  if (raw) {
    try {
      const u = new URL(raw)
      const qPin = u.searchParams.get('pin')
      if (qPin && !pin) pin = qPin.trim()
      u.searchParams.delete('pin')
      url = u.toString().replace(/\/+$/, '')
    } catch {
      url = raw.replace(/\/+$/, '')
    }
  }
  return { url, pin }
}

export function formatTransferRate(bytesPerSec) {
  if (!bytesPerSec || bytesPerSec <= 0) return ''
  if (bytesPerSec >= 1048576) return `${(bytesPerSec / 1048576).toFixed(1)} MB/s`
  return `${Math.max(1, Math.round(bytesPerSec / 1024))} KB/s`
}

export async function fetchUrlWithTimeout(url, { headers = {}, timeoutMs = 45000, signal: outerSignal } = {}) {
  const ctrl = new AbortController()
  let timer = null
  let onOuterAbort = null
  let timedOut = false
  if (outerSignal) {
    if (outerSignal.aborted) ctrl.abort()
    else {
      onOuterAbort = () => ctrl.abort()
      outerSignal.addEventListener('abort', onOuterAbort, { once: true })
    }
  }
  if (timeoutMs > 0) timer = setTimeout(() => { timedOut = true; ctrl.abort() }, timeoutMs)
  try {
    return await fetch(url, { headers, signal: ctrl.signal })
  } catch {
    if (outerSignal?.aborted) throw Object.assign(new Error('已取消同步'), { cancelled: true })
    throw new Error(timedOut ? '请求超时' : '网络连接中断，请检查网络或点击「同步」重试')
  } finally {
    if (timer) clearTimeout(timer)
    if (outerSignal && onOuterAbort) outerSignal.removeEventListener('abort', onOuterAbort)
  }
}

async function probeLanUrls(urls, pin, { signal, timeoutMs = 3500 } = {}) {
  const cleanUrls = [...new Set((urls || []).map(u => String(u || '').trim().replace(/\/+$/, '')).filter(Boolean))]
  if (!cleanUrls.length) return { ok: false, authFailed: false }
  const headers = pin ? { 'x-lan-pin': pin } : {}
  const results = await Promise.all(cleanUrls.map(async u => {
    try {
      const res = await fetchUrlWithTimeout(`${u}/api/paper-reader/lan/ping`, { headers, timeoutMs, signal })
      if (res.status === 401) return { ok: false, authFailed: true, url: u }
      if (!res.ok) return { ok: false, authFailed: false, url: u }
      const data = await res.json().catch(() => ({}))
      return { ok: true, url: u, books: data.books ?? 0 }
    } catch (err) {
      if (err?.cancelled) throw err
      return { ok: false, authFailed: false, url: u }
    }
  }))
  const hit = results.find(r => r.ok)
  if (hit) return hit
  if (results.some(r => r.authFailed)) return { ok: false, authFailed: true }
  return { ok: false, authFailed: false }
}

export async function resolveActiveLan(settings, { apiJson, hasCloud, signal, manualUrl = '', explicitPin = '' } = {}) {
  const lan = normalizeLanConfig(settings)
  const pin = String(explicitPin || lan.pin || '').trim()
  const directUrls = [manualUrl, lan.url].filter(Boolean)
  if (directUrls.length) {
    const direct = await probeLanUrls(directUrls, pin, { signal, timeoutMs: 3500 })
    if (direct.ok || direct.authFailed) return { ...direct, pin, beaconActive: false }
  }
  if (!hasCloud || !apiJson) return { ok: false, authFailed: false, pin, beaconActive: false }
  let beacon = null
  try {
    beacon = await apiJson(settings, '/pipeline/lan-beacon', { timeoutMs: 6000, retries: 0, signal })
  } catch (err) {
    if (err?.cancelled) throw err
    return { ok: false, authFailed: false, pin, beaconActive: false }
  }
  if (!beacon?.active || !Array.isArray(beacon.urls) || !beacon.urls.length) {
    return { ok: false, authFailed: false, pin, beaconActive: false }
  }
  if (!pin) {
    return { ok: false, authFailed: false, pinRequired: true, pin: '', beaconActive: true, urls: beacon.urls }
  }
  const probed = await probeLanUrls(beacon.urls, pin, { signal, timeoutMs: 3500 })
  return { ...probed, pin, beaconActive: true, urls: beacon.urls }
}

export async function downloadPdfResumable(settings, taskId, { apiFetch, apiJson, hasCloud, signal, chunkBytes, onProgress } = {}) {
  const cached = await offlineDb.getPdf(taskId)
  if (cached?.blob) return { blob: cached.blob, fromCache: true, resumed: false, viaLan: false }

  const route = `/pipeline/tasks/${encodeURIComponent(taskId)}/source`
  const lanCfg = normalizeLanConfig(settings)
  let viaLan = false
  let activeLanUrl = ''
  let activeLanPin = lanCfg.pin
  let probe = null

  // Highest priority: ALWAYS check LAN (cached URL or active Cloud LAN Beacon) before ever touching slow Cloud PDF!
  if (lanCfg.url || lanCfg.pin || hasCloud) {
    const lanHit = await resolveActiveLan(settings, { apiJson, hasCloud, signal })
    if (lanHit.pinRequired) {
      throw new Error('电脑已开启局域网快传，请到「设置 → 连接」输入 6 位快传码')
    }
    if (lanHit.authFailed) {
      throw new Error('快传码已变更，请重新输入电脑 6 位快传码')
    }
    if (lanHit.ok && lanHit.url) {
      activeLanUrl = lanHit.url
      activeLanPin = lanHit.pin
      if (lanHit.url !== lanCfg.url) {
        await offlineDb.saveSettings({ lanUrl: lanHit.url }).catch(() => {})
      }
      const lanHeaders = { Range: 'bytes=0-0' }
      if (activeLanPin) lanHeaders['x-lan-pin'] = activeLanPin
      try {
        const lanProbe = await fetchUrlWithTimeout(`${activeLanUrl}/api/paper-reader${route}`, { headers: lanHeaders, timeoutMs: 5000, signal })
        if (lanProbe.status === 206 || lanProbe.status === 200) { viaLan = true; probe = lanProbe }
      } catch (err) {
        if (err?.cancelled) throw err
      }
    }
  }

  const fetchPdfPart = (rangeHeader, timeoutMs) => {
    if (viaLan) {
      const h = {}
      if (rangeHeader) h.Range = rangeHeader
      if (activeLanPin) h['x-lan-pin'] = activeLanPin
      return fetchUrlWithTimeout(`${activeLanUrl}/api/paper-reader${route}`, { headers: h, timeoutMs, signal })
    }
    return apiFetch(settings, route, { headers: rangeHeader ? { Range: rangeHeader } : {}, timeoutMs, retries: 0, signal })
  }

  if (!probe) {
    probe = await apiFetch(settings, route, { headers: { Range: 'bytes=0-0' }, timeoutMs: 30000, retries: 2, signal })
  }
  if (probe.status === 400 || probe.status === 404) return { skipped: true, viaLan }
  if (!probe.ok && probe.status !== 206) throw new Error(`原 PDF 下载失败 (${probe.status})`)

  // Uniform 2MB chunk size across Cloud & LAN so partial Cloud downloads resume cleanly over LAN!
  const activeChunkBytes = Number(chunkBytes) || PDF_DOWNLOAD_CHUNK_BYTES
  const totalBytes = probe.status === 206 ? parseContentRangeTotal(probe.headers?.get?.('content-range')) : 0
  if (probe.status === 200 || !totalBytes || totalBytes <= activeChunkBytes) {
    const fullRes = probe.status === 200 ? probe : await fetchPdfPart('', 60000)
    if (!fullRes.ok) throw new Error(`原 PDF 下载失败 (${fullRes.status})`)
    const blob = await fullRes.blob()
    await offlineDb.savePdf(taskId, blob)
    await offlineDb.clearPdfDownloadParts(taskId)
    onProgress?.({ loadedBytes: blob.size, totalBytes: blob.size, pct: 100, resumed: false, viaLan, speedBps: 0 })
    return { blob, fromCache: false, resumed: false, viaLan }
  }

  const totalChunks = Math.ceil(totalBytes / activeChunkBytes)
  const prevMeta = await offlineDb.getPdfDownloadMeta(taskId)
  if (!prevMeta || prevMeta.totalBytes !== totalBytes || prevMeta.chunkSize !== activeChunkBytes) {
    await offlineDb.clearPdfDownloadParts(taskId)
    await offlineDb.savePdfDownloadMeta(taskId, { totalBytes, chunkSize: activeChunkBytes, totalChunks })
  }

  let loadedBytes = 0
  let newlyLoadedBytes = 0
  let resumed = false
  const missingIndices = []
  for (let idx = 0; idx < totalChunks; idx++) {
    const expectedLen = Math.min(totalBytes - idx * activeChunkBytes, activeChunkBytes)
    const existing = await offlineDb.getPdfDownloadChunk(taskId, idx)
    if (existing?.blob && existing.blob.size === expectedLen) {
      loadedBytes += expectedLen
      resumed = true
    } else {
      missingIndices.push(idx)
    }
  }

  const startedAt = Date.now()
  if (resumed && loadedBytes > 0) {
    onProgress?.({ loadedBytes, totalBytes, pct: Math.min(99, Math.round((loadedBytes / totalBytes) * 100)), resumed: true, viaLan, speedBps: 0 })
  }

  let effectiveConcurrency = viaLan ? 4 : 1
  let partTimeoutMs = viaLan ? 30000 : 90000
  let fullBlobFallback = null
  let fatalErr = null

  const downloadOneChunk = async idx => {
    const start = idx * activeChunkBytes
    const end = Math.min(totalBytes - 1, start + activeChunkBytes - 1)
    const expectedLen = end - start + 1
    let partBlob = null
    let lastErr = null
    const t0 = Date.now()
    for (let attempt = 0; attempt <= 3; attempt++) {
      if (signal?.aborted) throw Object.assign(new Error('已取消同步'), { cancelled: true })
      try {
        const res = await fetchPdfPart(`bytes=${start}-${end}`, partTimeoutMs)
        if (res.status === 200) { fullBlobFallback = await res.blob(); return 0 }
        if (res.status !== 206) throw new Error(`PDF 分片下载失败 (${res.status})`)
        const b = await res.blob()
        if (b.size !== expectedLen) throw new Error(`PDF 分片大小不完整 (${b.size}/${expectedLen})`)
        partBlob = b
        break
      } catch (err) {
        if (err?.cancelled || signal?.aborted) throw err
        lastErr = err
        effectiveConcurrency = 1
        if (attempt < 3) await new Promise(r => setTimeout(r, Math.min(8000, 1000 * (2 ** attempt))))
      }
    }
    if (!partBlob) throw lastErr || new Error('PDF 分片下载失败')
    await offlineDb.savePdfDownloadChunk(taskId, idx, partBlob)
    const chunkSec = Math.max(0.05, (Date.now() - t0) / 1000)
    loadedBytes += expectedLen
    newlyLoadedBytes += expectedLen
    const speedBps = newlyLoadedBytes / Math.max(0.2, (Date.now() - startedAt) / 1000)
    onProgress?.({ loadedBytes, totalBytes, pct: Math.min(99, Math.round((loadedBytes / totalBytes) * 100)), resumed, viaLan, speedBps })
    return expectedLen / chunkSec
  }

  if (!viaLan && missingIndices.length > 1) {
    const firstSpeedBps = await downloadOneChunk(missingIndices.shift())
    if (fullBlobFallback) {
      await offlineDb.savePdf(taskId, fullBlobFallback)
      await offlineDb.clearPdfDownloadParts(taskId)
      onProgress?.({ loadedBytes: fullBlobFallback.size, totalBytes: fullBlobFallback.size, pct: 100, resumed, viaLan, speedBps: 0 })
      return { blob: fullBlobFallback, fromCache: false, resumed, viaLan }
    }
    if (firstSpeedBps >= 400 * 1024) { effectiveConcurrency = 3; partTimeoutMs = 45000 }
  }

  let qPos = 0
  const runWorker = async workerIdx => {
    while (!fatalErr && !fullBlobFallback && !signal?.aborted) {
      if (workerIdx >= effectiveConcurrency) return
      const pos = qPos++
      if (pos >= missingIndices.length) return
      try { await downloadOneChunk(missingIndices[pos]) } catch (err) { fatalErr = err; return }
    }
  }
  await Promise.all(Array.from({ length: effectiveConcurrency }, (_, idx) => runWorker(idx)))
  if (fatalErr) throw fatalErr

  if (fullBlobFallback) {
    await offlineDb.savePdf(taskId, fullBlobFallback)
    await offlineDb.clearPdfDownloadParts(taskId)
    onProgress?.({ loadedBytes: fullBlobFallback.size, totalBytes: fullBlobFallback.size, pct: 100, resumed, viaLan, speedBps: 0 })
    return { blob: fullBlobFallback, fromCache: false, resumed, viaLan }
  }

  const parts = new Array(totalChunks)
  for (let idx = 0; idx < totalChunks; idx++) {
    const row = await offlineDb.getPdfDownloadChunk(taskId, idx)
    if (!row?.blob) throw new Error('PDF 分片缓存缺失，请重试')
    parts[idx] = row.blob
  }
  const finalBlob = new Blob(parts, { type: 'application/pdf' })
  await offlineDb.savePdf(taskId, finalBlob)
  await offlineDb.clearPdfDownloadParts(taskId)
  onProgress?.({ loadedBytes: totalBytes, totalBytes, pct: 100, resumed, viaLan, speedBps: 0 })
  return { blob: finalBlob, fromCache: false, resumed, viaLan }
}
