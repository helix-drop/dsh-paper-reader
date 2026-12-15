import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { transcriptionComplete } from './phases.js'
import { atomic, json } from './tasks/shared.js'

export const DEFAULT_LOCAL_API = 'http://127.0.0.1:23119/api/users/0'
export const DEFAULT_BBT_RPC = 'http://127.0.0.1:23119/better-bibtex/json-rpc'
export const DEFAULT_WEB_API = 'https://api.zotero.org'
export const DEFAULT_ZOTERO_API_CONFIG_PATH = path.join(os.homedir(), '.config', 'zotero', 'api.json')
export const DEFAULT_ZOTERO_STORAGE_DIR = path.join(os.homedir(), 'Zotero', 'storage')
const USER_AGENT = 'dsh-paper-reader-zotero/1.0 (Zotero Official API Client)'
const NON_REGULAR_TYPES = new Set(['attachment', 'note', 'annotation'])
const MAX_IMPORT_BYTES = 100 * 1024 * 1024

export const DEFAULT_ZOTERO_SETTINGS = {
  autoSync: true,
  tagProcessing: 'DSH/处理中',
  tagTranscribed: 'DSH/已转写',
  tagTranslated: 'DSH/已翻译',
  writeExtraPointer: true,
}

const DSH_EXTRA_PREFIX_RE = /^DSH-(?:Status|Task|Title|Path|Updated)\s*:/i

function getOptions(manager, overrides = {}) {
  const opt = manager?.zoteroOptions ?? {}
  return {
    fetchImpl: overrides.fetch ?? opt.fetch ?? manager?.fetch ?? fetch,
    localApi: overrides.localApi ?? opt.localApi ?? DEFAULT_LOCAL_API,
    bbtRpc: overrides.bbtRpc ?? opt.bbtRpc ?? DEFAULT_BBT_RPC,
    webApi: overrides.webApi ?? opt.webApi ?? DEFAULT_WEB_API,
    webConfigPath: overrides.webConfigPath ?? opt.webConfigPath ?? DEFAULT_ZOTERO_API_CONFIG_PATH,
    storageDir: overrides.storageDir ?? opt.storageDir ?? DEFAULT_ZOTERO_STORAGE_DIR,
    env: overrides.env ?? opt.env ?? process.env,
  }
}

function normalizeTag(value, fallback) {
  const s = String(value ?? '').trim()
  return s ? s.slice(0, 80) : fallback
}

export function normalizeZoteroSettings(raw = {}) {
  return {
    autoSync: raw.autoSync !== false,
    tagProcessing: normalizeTag(raw.tagProcessing, DEFAULT_ZOTERO_SETTINGS.tagProcessing),
    tagTranscribed: normalizeTag(raw.tagTranscribed, DEFAULT_ZOTERO_SETTINGS.tagTranscribed),
    tagTranslated: normalizeTag(raw.tagTranslated, DEFAULT_ZOTERO_SETTINGS.tagTranslated),
    writeExtraPointer: raw.writeExtraPointer !== false,
  }
}

export async function readZoteroSettings(root) {
  const file = path.join(root, '.pipeline', 'zotero-config.json')
  const saved = await json(file, null)
  return normalizeZoteroSettings(saved ?? {})
}

export async function saveZoteroSettings(root, patch = {}) {
  const current = await readZoteroSettings(root)
  const next = normalizeZoteroSettings({ ...current, ...patch })
  await atomic(path.join(root, '.pipeline', 'zotero-config.json'), {
    schemaVersion: 1,
    updatedAt: new Date().toISOString(),
    ...next,
  })
  return next
}

function maskKey(key) {
  if (!key) return ''
  if (key.length <= 8) return `${key.slice(0, 2)}****`
  return `${key.slice(0, 4)}…${key.slice(-4)}`
}

export async function readZoteroWebCredentials(options = {}) {
  const env = options.env ?? process.env
  const configPath = options.webConfigPath ?? DEFAULT_ZOTERO_API_CONFIG_PATH
  const envKey = String(env?.ZOTERO_API_KEY ?? '').trim()
  const envUid = String(env?.ZOTERO_USER_ID ?? '').trim()
  let fileCfg = null
  try {
    fileCfg = JSON.parse(await fs.readFile(configPath, 'utf8'))
  } catch {
    fileCfg = null
  }
  const apiKey = envKey || String(fileCfg?.api_key ?? '').trim()
  const userId = envUid || String(fileCfg?.user_id ?? '').trim()
  const username = String(fileCfg?.username ?? '').trim()
  const source = envKey ? 'env' : fileCfg?.api_key ? 'file' : 'none'
  return { apiKey, userId, username, source, configPath, keyHint: maskKey(apiKey) }
}

async function fetchWithTimeout(fetchImpl, url, init = {}, timeoutMs = 20000) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetchImpl(url, { ...init, signal: controller.signal })
  } finally {
    clearTimeout(timer)
  }
}

async function localGet(opt, subpath, params = null) {
  const url = new URL(opt.localApi + subpath)
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== '') url.searchParams.set(k, String(v))
    }
  }
  let res
  try {
    res = await fetchWithTimeout(opt.fetchImpl, url.toString(), {
      method: 'GET',
      headers: {
        'Zotero-API-Version': '3',
        Accept: 'application/json',
        'User-Agent': USER_AGENT,
      },
    }, 15000)
  } catch (e) {
    throw Object.assign(
      new Error('无法连接 Zotero 本地 API (127.0.0.1:23119)，请确认 Zotero 桌面端已启动并开启本地 API'),
      { code: 'ZOTERO_LOCAL_UNREACHABLE', cause: e },
    )
  }
  if (res.status === 403) {
    throw Object.assign(
      new Error('Zotero 本地 API 返回 403，请在 Zotero 设置 → 高级中勾选「允许此计算机上的其他应用程序与 Zotero 通信」'),
      { code: 'ZOTERO_LOCAL_FORBIDDEN' },
    )
  }
  if (res.status === 404) return { data: null, total: 0 }
  if (!res.ok) {
    const body = await res.text().catch(() => '')
    throw new Error(`Zotero 本地 API 错误 (HTTP ${res.status}): ${body.slice(0, 200)}`)
  }
  const totalHeader = res.headers?.get?.('Total-Results')
  const total = totalHeader && /^\d+$/.test(totalHeader) ? Number(totalHeader) : null
  const data = await res.json()
  return { data, total }
}

async function localGetAll(opt, subpath, params = null, limit = null) {
  const results = []
  let start = 0
  const pageSize = limit ? Math.min(100, limit) : 100
  while (true) {
    const q = { ...(params ?? {}), start, limit: pageSize }
    const { data, total } = await localGet(opt, subpath, q)
    if (!Array.isArray(data) || !data.length) break
    results.push(...data)
    if (limit && results.length >= limit) return results.slice(0, limit)
    if (data.length < pageSize) break
    if (total !== null && results.length >= total) break
    start += data.length
  }
  return results
}

async function bbtCitekeys(opt, keys) {
  const clean = [...new Set((keys ?? []).filter(Boolean))]
  if (!clean.length) return {}
  try {
    const res = await fetchWithTimeout(opt.fetchImpl, opt.bbtRpc, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', method: 'item.citationkey', params: [clean], id: 1 }),
    }, 5000)
    if (!res.ok) return {}
    const payload = await res.json()
    return payload?.result && typeof payload.result === 'object' ? payload.result : {}
  } catch {
    return {}
  }
}

async function webRequest(opt, method, subpath, { body = null, headers = null, apiKey = null, params = null } = {}) {
  const url = new URL(opt.webApi + subpath)
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== '') url.searchParams.set(k, String(v))
    }
  }
  const hdrs = {
    'Zotero-API-Version': '3',
    Accept: 'application/json',
    'User-Agent': USER_AGENT,
    ...(apiKey ? { 'Zotero-API-Key': apiKey } : {}),
    ...(body !== null ? { 'Content-Type': 'application/json' } : {}),
    ...(headers ?? {}),
  }
  let res
  try {
    res = await fetchWithTimeout(opt.fetchImpl, url.toString(), {
      method,
      headers: hdrs,
      ...(body !== null ? { body: JSON.stringify(body) } : {}),
    }, 30000)
  } catch (e) {
    throw Object.assign(
      new Error(`无法连接 Zotero Web API (${opt.webApi}): ${e?.message ?? e}`),
      { code: 'ZOTERO_WEB_UNREACHABLE', cause: e },
    )
  }
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw Object.assign(
      new Error(`Zotero Web API 错误 (${method} ${subpath}, HTTP ${res.status}): ${text.slice(0, 300)}`),
      { code: 'ZOTERO_WEB_HTTP', status: res.status, body: text },
    )
  }
  const raw = await res.text()
  if (!raw.trim()) return { status: res.status }
  return JSON.parse(raw)
}

async function requireWebCredentials(opt) {
  const creds = await readZoteroWebCredentials(opt)
  if (!creds.apiKey) {
    throw Object.assign(
      new Error('未配置 Zotero Web API Key（与 zot.py 共用 ~/.config/zotero/api.json），请在「服务设置 → Zotero 联动」或运行 zot.py config 配置'),
      { code: 'ZOTERO_WEB_NOT_CONFIGURED' },
    )
  }
  let userId = creds.userId
  if (!userId) {
    const info = await webRequest(opt, 'GET', '/keys/current', { apiKey: creds.apiKey })
    userId = String(info?.userID ?? '').trim()
    if (!userId) throw new Error('无法从 Zotero API Key 解析 userID')
  }
  return { apiKey: creds.apiKey, userId, username: creds.username }
}

export async function saveZoteroWebConfig(manager, { apiKey, userId = '' } = {}) {
  const opt = getOptions(manager)
  const cleanKey = String(apiKey ?? '').trim()
  if (!cleanKey || /[\r\n\0\s]/.test(cleanKey)) {
    throw new Error('请输入有效的 Zotero Web API Key')
  }
  const info = await webRequest(opt, 'GET', '/keys/current', { apiKey: cleanKey })
  const resolvedUid = String(info?.userID || userId || '').trim()
  const username = String(info?.username ?? '').trim()
  const perms = info?.access?.user ?? {}
  if (!resolvedUid) throw new Error('API Key 无效或无法获取 Zotero userID')
  if (!perms.library) throw new Error('该 API Key 未勾选 Allow library access 权限')
  if (!perms.write) throw new Error('该 API Key 未勾选 Allow write access 权限，无法向 Zotero 写回标签与 Extra 指针')

  await fs.mkdir(path.dirname(opt.webConfigPath), { recursive: true })
  const tmp = `${opt.webConfigPath}.${process.pid}.${Date.now()}.tmp`
  try {
    await fs.writeFile(
      tmp,
      JSON.stringify({ api_key: cleanKey, user_id: resolvedUid, username }, null, 2) + '\n',
      { mode: 0o600 },
    )
    await fs.rename(tmp, opt.webConfigPath)
    await fs.chmod(opt.webConfigPath, 0o600).catch(() => {})
  } finally {
    await fs.unlink(tmp).catch(() => {})
  }
  return {
    saved: true,
    userId: resolvedUid,
    username,
    keyHint: maskKey(cleanKey),
    configPath: opt.webConfigPath,
    permissions: { library: Boolean(perms.library), write: Boolean(perms.write) },
  }
}

export function extractYear(dateStr) {
  if (!dateStr) return ''
  const m = String(dateStr).match(/\b(\d{4})\b/)
  return m ? m[1] : String(dateStr).slice(0, 4)
}

function isCjk(text) {
  return /[\u4e00-\u9fff]/.test(String(text ?? ''))
}

export function formatCreatorsShort(creators) {
  const names = []
  for (const c of creators ?? []) {
    const n = c.lastName || c.name || ''
    if (n) names.push(n)
  }
  return names.slice(0, 3).join('; ') + (names.length > 3 ? ' 等' : '')
}

function formatCreatorsForCitation(creators, types = null) {
  const out = []
  for (const c of creators ?? []) {
    if (types && !types.includes(c.creatorType)) continue
    if (c.name) {
      out.push(String(c.name).trim())
    } else if (c.lastName || c.firstName) {
      const first = String(c.firstName ?? '').trim()
      const last = String(c.lastName ?? '').trim()
      if (isCjk(first + last)) out.push(`${last}${first}`.trim())
      else out.push([first, last].filter(Boolean).join(' '))
    }
  }
  return out.join('; ')
}

export function suggestKindFromZoteroType(itemType) {
  const t = String(itemType ?? '').trim()
  if (t === 'book') return 'book'
  if (t === 'bookSection') return 'chapter'
  return 'paper'
}

export function zoteroItemToBibliography(rawItem, citekey = null) {
  const d = rawItem?.data ?? rawItem ?? {}
  const itemType = String(d.itemType ?? '')
  const kind = itemType === 'book' ? 'book' : itemType === 'bookSection' ? 'incollection' : 'paper'
  const creators = Array.isArray(d.creators) ? d.creators : []
  const authors = formatCreatorsForCitation(creators, ['author']) || formatCreatorsForCitation(creators)
  const editors = formatCreatorsForCitation(creators, ['editor'])
  const translators = formatCreatorsForCitation(creators, ['translator'])
  return {
    kind,
    title: String(d.title ?? '').trim(),
    originalTitle: isCjk(d.title) ? '' : String(d.title ?? '').trim(),
    authors,
    editors,
    translators,
    bookTitle: String(d.bookTitle ?? '').trim(),
    publisher: String(d.publisher ?? '').trim(),
    journal: String(d.publicationTitle ?? d.proceedingsTitle ?? '').trim(),
    year: extractYear(d.date),
    volume: String(d.volume ?? '').trim(),
    issue: String(d.issue ?? '').trim(),
    pages: String(d.pages ?? '').trim(),
    isbn: String(d.ISBN ?? '').trim(),
    doi: String(d.DOI ?? '').trim(),
    ...(citekey ? { citekey } : {}),
  }
}

function extractCitekeyFromExtra(extra) {
  const m = String(extra ?? '').match(/^Citation Key:\s*(\S+)/im)
  return m ? m[1] : null
}

function isRegularItem(raw) {
  const t = raw?.data?.itemType ?? raw?.itemType ?? ''
  return Boolean(t) && !NON_REGULAR_TYPES.has(t)
}

function isSupportedAttachment(raw) {
  const d = raw?.data ?? raw ?? {}
  if (d.itemType !== 'attachment') return false
  if (d.linkMode === 'linked_url') return false
  const ct = String(d.contentType ?? '').toLowerCase()
  const fn = String(d.filename ?? d.title ?? '').toLowerCase()
  return ct === 'application/pdf' || /\.pdf$/i.test(fn) || /\.(md|markdown)$/i.test(fn) || ct === 'text/markdown'
}

function formatAttachment(raw) {
  const d = raw?.data ?? {}
  const key = raw?.key ?? d.key ?? ''
  const filename = String(d.filename ?? '').trim()
  const title = String(d.title ?? '').trim()
  const contentType = String(d.contentType ?? '').trim()
  const ext = /\.pdf$/i.test(filename) || contentType === 'application/pdf' ? 'pdf' : 'markdown'
  return {
    key,
    title: title || filename || `${key}.${ext}`,
    filename: filename || (title.toLowerCase().endsWith(`.${ext}`) ? title : `${title || key}.${ext}`),
    contentType: contentType || (ext === 'pdf' ? 'application/pdf' : 'text/markdown'),
    linkMode: String(d.linkMode ?? ''),
    type: ext,
  }
}

export function resolveTaskZoteroStatus(task) {
  if (!task) return 'processing'
  const published = Boolean(task.publication?.published || task.stages?.publish?.state === 'done')
  const translated = published
    || task.stages?.translationCheck?.state === 'done'
    || Boolean(task.translationReport?.passed)
    || Boolean(task.libraryProof)
  if (translated) return 'translated'
  if (transcriptionComplete(task)) return 'transcribed'
  return 'processing'
}

export function tagForStatus(status, settings = DEFAULT_ZOTERO_SETTINGS) {
  const cfg = normalizeZoteroSettings(settings)
  if (status === 'translated') return cfg.tagTranslated
  if (status === 'transcribed') return cfg.tagTranscribed
  return cfg.tagProcessing
}

export function mergeZoteroTags(existingTags, targetTag, managedTags) {
  const existing = (existingTags ?? [])
    .map(t => (typeof t === 'string' ? t : t?.tag))
    .filter(Boolean)
  const managedSet = new Set((managedTags ?? []).filter(Boolean))
  const kept = existing.filter(t => !managedSet.has(t))
  if (targetTag && !kept.includes(targetTag)) kept.push(targetTag)
  const changed = kept.length !== existing.length || kept.some((t, i) => t !== existing[i])
  return { tags: kept.map(tag => ({ tag })), tagNames: kept, changed }
}

export function upsertDshExtraPointer(existingExtra, info = {}) {
  const raw = String(existingExtra ?? '')
  const keptLines = raw
    .split(/\r?\n/)
    .filter(line => !DSH_EXTRA_PREFIX_RE.test(line.trim()))
  while (keptLines.length && !keptLines[keptLines.length - 1].trim()) keptLines.pop()

  const statusLabel = info.published
    ? '已发布（双语精读版）'
    : info.status === 'translated'
      ? '已翻译'
      : info.status === 'transcribed'
        ? '已转写'
        : '处理中'
  const dateStr = String(info.updatedAt ?? new Date().toISOString()).slice(0, 10)
  const pointerLines = [
    `DSH-Status: ${statusLabel}`,
    ...(info.taskId ? [`DSH-Task: ${info.taskId}`] : []),
    ...(info.title ? [`DSH-Title: ${String(info.title).replace(/[\r\n]+/g, ' ').trim()}`] : []),
    ...(info.publishPath ? [`DSH-Path: ${String(info.publishPath).replace(/[\r\n]+/g, ' ').trim()}`] : []),
    `DSH-Updated: ${dateStr}`,
  ]
  const next = [...keptLines, ...pointerLines].join('\n')
  const normalizedRaw = raw.replace(/\r\n/g, '\n').trimEnd()
  return { extra: next, changed: next !== normalizedRaw }
}

export async function zoteroStatus(manager, overrides = {}) {
  const opt = getOptions(manager, overrides)
  const settings = await readZoteroSettings(manager.root)
  const creds = await readZoteroWebCredentials(opt)
  const out = {
    local: { ok: false, collectionsCount: 0, error: '' },
    bbt: { ok: false },
    web: {
      configured: Boolean(creds.apiKey),
      ok: false,
      write: false,
      userId: creds.userId || '',
      username: creds.username || '',
      source: creds.source,
      keyHint: creds.keyHint,
      configPath: opt.webConfigPath,
      error: '',
    },
    settings,
    pendingCount: 0,
  }

  try {
    const { data, total } = await localGet(opt, '/collections', { limit: 1 })
    out.local.ok = Array.isArray(data)
    out.local.collectionsCount = total ?? (Array.isArray(data) ? data.length : 0)
  } catch (e) {
    out.local.error = e.message
  }

  try {
    const res = await fetchWithTimeout(opt.fetchImpl, opt.bbtRpc, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', method: 'item.citationkey', params: [[]], id: 1 }),
    }, 3000)
    out.bbt.ok = Boolean(res?.ok)
  } catch {
    out.bbt.ok = false
  }

  if (creds.apiKey && overrides.verifyWeb !== false) {
    try {
      const info = await webRequest(opt, 'GET', '/keys/current', { apiKey: creds.apiKey })
      const perms = info?.access?.user ?? {}
      out.web.ok = Boolean(perms.library)
      out.web.write = Boolean(perms.write)
      out.web.userId = String(info?.userID ?? creds.userId ?? '')
      out.web.username = String(info?.username ?? creds.username ?? '')
    } catch (e) {
      out.web.error = e.message
    }
  }

  try {
    const tasks = await manager.list()
    out.pendingCount = tasks.filter(t => t.zotero?.itemKey && t.zotero?.pendingSync).length
  } catch {
    out.pendingCount = 0
  }

  return out
}

export async function listZoteroCollections(manager, overrides = {}) {
  const opt = getOptions(manager, overrides)
  const raw = await localGetAll(opt, '/collections')
  return raw
    .map(c => ({
      key: c.key,
      name: c.data?.name ?? '',
      parent: c.data?.parentCollection || null,
      numItems: c.meta?.numItems ?? 0,
    }))
    .sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'))
}

async function buildTaskLookupByZotero(manager) {
  const byItemKey = new Map()
  const byAttachmentKey = new Map()
  const tasks = await manager.list().catch(() => [])
  for (const t of tasks) {
    if (!t.zotero?.itemKey) continue
    const summary = {
      taskId: t.id,
      name: t.name,
      status: resolveTaskZoteroStatus(t),
      published: Boolean(t.publication?.published || t.stages?.publish?.state === 'done'),
      attachmentKey: t.zotero.attachmentKey || null,
    }
    const list = byItemKey.get(t.zotero.itemKey) ?? []
    list.push(summary)
    byItemKey.set(t.zotero.itemKey, list)
    if (t.zotero.attachmentKey) byAttachmentKey.set(t.zotero.attachmentKey, summary)
  }
  return { byItemKey, byAttachmentKey }
}

async function fetchChildrenMap(opt, itemKeys) {
  const map = new Map()
  const batchSize = 8
  for (let i = 0; i < itemKeys.length; i += batchSize) {
    const slice = itemKeys.slice(i, i + batchSize)
    const entries = await Promise.all(slice.map(async key => {
      try {
        const { data } = await localGet(opt, `/items/${encodeURIComponent(key)}/children`)
        return [key, Array.isArray(data) ? data : []]
      } catch {
        return [key, []]
      }
    }))
    for (const [k, v] of entries) map.set(k, v)
  }
  return map
}

export async function listZoteroItems(manager, query = {}, overrides = {}) {
  const opt = getOptions(manager, overrides)
  const collectionKey = String(query.collection ?? '').trim()
  const q = String(query.q ?? '').trim()
  const limit = Math.max(1, Math.min(Number(query.limit) || 40, 100))
  const onlyPdf = query.onlyPdf === true || query.onlyPdf === '1' || query.onlyPdf === 'true'
  const sort = String(query.sort ?? (q ? '' : 'dateModified')).trim()
  const direction = String(query.direction ?? 'desc').trim()

  const subpath = collectionKey
    ? `/collections/${encodeURIComponent(collectionKey)}/items/top`
    : '/items/top'
  const params = {}
  if (q) {
    params.q = q
    params.qmode = 'titleCreatorYear'
  }
  if (sort) {
    params.sort = sort
    params.direction = direction === 'asc' ? 'asc' : 'desc'
  }

  const raw = await localGetAll(opt, subpath, params, limit)
  const regular = raw.filter(isRegularItem)
  const keys = regular.map(r => r.key).filter(Boolean)

  const [ckMap, childrenMap, taskLookup] = await Promise.all([
    bbtCitekeys(opt, keys),
    fetchChildrenMap(opt, keys),
    buildTaskLookupByZotero(manager),
  ])

  const items = []
  for (const r of regular) {
    const d = r.data ?? {}
    const key = r.key ?? d.key
    const citekey = ckMap[key] || extractCitekeyFromExtra(d.extra) || null
    const attachments = (childrenMap.get(key) ?? [])
      .filter(isSupportedAttachment)
      .map(formatAttachment)
    if (onlyPdf && !attachments.length) continue
    const tags = (d.tags ?? []).map(t => t?.tag).filter(Boolean)
    const linkedTasks = taskLookup.byItemKey.get(key) ?? []
    items.push({
      key,
      title: d.title || '（无标题）',
      creators: formatCreatorsShort(d.creators),
      year: extractYear(d.date),
      itemType: d.itemType || '',
      suggestedKind: suggestKindFromZoteroType(d.itemType),
      publication: d.publicationTitle || d.bookTitle || d.publisher || '',
      doi: d.DOI || null,
      citekey,
      tags,
      collections: d.collections ?? [],
      attachments: attachments.map(a => ({
        ...a,
        dshTask: taskLookup.byAttachmentKey.get(a.key) ?? null,
      })),
      dshTasks: linkedTasks,
      bibliography: zoteroItemToBibliography(r, citekey),
    })
  }

  return { items, total: items.length, collectionKey: collectionKey || null, query: q }
}

async function downloadAttachmentBytes(opt, attachment) {
  const attKey = attachment.key
  const fileUrl = `${opt.localApi}/items/${encodeURIComponent(attKey)}/file`
  try {
    const res = await fetchWithTimeout(opt.fetchImpl, fileUrl, {
      method: 'GET',
      headers: { 'Zotero-API-Version': '3', 'User-Agent': USER_AGENT },
    }, 60000)
    if (res.ok) {
      const buf = Buffer.from(await res.arrayBuffer())
      if (buf.length > MAX_IMPORT_BYTES) throw new Error('附件体积超过 100 MB 限制')
      if (buf.length > 0) return buf
    }
  } catch (e) {
    if (e.message?.includes('100 MB')) throw e
  }

  // Fallback for imported_file stored in standard ~/Zotero/storage/<key>/<filename>
  if (attachment.filename && attachment.linkMode !== 'linked_url') {
    const safeBase = path.basename(attachment.filename)
    const candidate = path.join(opt.storageDir, attKey, safeBase)
    const realBase = path.resolve(opt.storageDir)
    const resolved = path.resolve(candidate)
    if (resolved.startsWith(realBase + path.sep)) {
      const st = await fs.stat(resolved).catch(() => null)
      if (st?.isFile()) {
        if (st.size > MAX_IMPORT_BYTES) throw new Error('附件体积超过 100 MB 限制')
        return fs.readFile(resolved)
      }
    }
  }
  throw new Error('无法从 Zotero 获取该附件文件（请确认该 PDF 已下载到本机，且 Zotero 桌面端正在运行）')
}

export async function importZoteroAttachment(manager, { itemKey, attachmentKey = '' } = {}, overrides = {}) {
  const opt = getOptions(manager, overrides)
  const cleanItemKey = String(itemKey ?? '').trim()
  if (!cleanItemKey) throw new Error('请先选择 Zotero 文献条目')

  const [{ data: rawItem }, { data: children }] = await Promise.all([
    localGet(opt, `/items/${encodeURIComponent(cleanItemKey)}`),
    localGet(opt, `/items/${encodeURIComponent(cleanItemKey)}/children`),
  ])
  if (!rawItem) throw new Error(`Zotero 中未找到条目 ${cleanItemKey}`)

  const supported = (Array.isArray(children) ? children : [])
    .filter(isSupportedAttachment)
    .map(formatAttachment)
  if (!supported.length) {
    throw new Error('该 Zotero 条目下没有可导入的 PDF 或 Markdown 附件')
  }

  const chosen = attachmentKey
    ? supported.find(a => a.key === attachmentKey)
    : supported[0]
  if (!chosen) throw new Error(`未找到指定的 Zotero 附件 ${attachmentKey}`)

  const bytes = await downloadAttachmentBytes(opt, chosen)
  const ext = chosen.type === 'markdown' ? '.md' : '.pdf'
  const uploadName = /\.(pdf|md|markdown)$/i.test(chosen.filename)
    ? chosen.filename
    : `${chosen.filename}${ext}`
  const uploaded = await manager.upload(uploadName, bytes)

  const ckMap = await bbtCitekeys(opt, [cleanItemKey])
  const citekey = ckMap[cleanItemKey] || extractCitekeyFromExtra(rawItem.data?.extra) || null
  const d = rawItem.data ?? {}
  const bibliography = zoteroItemToBibliography(rawItem, citekey)
  const suggestedKind = suggestKindFromZoteroType(d.itemType)
  const suggestedName = String(d.title || uploaded.filename).replace(/\.[^.]+$/, '').trim().slice(0, 150)

  const zoteroMeta = {
    itemKey: cleanItemKey,
    attachmentKey: chosen.key,
    attachmentFilename: chosen.filename,
    citekey,
    itemType: d.itemType || '',
    title: d.title || '',
    creators: formatCreatorsShort(d.creators),
    year: extractYear(d.date),
    doi: d.DOI || null,
    collectionKeys: Array.isArray(d.collections) ? d.collections : [],
    bibliography,
  }

  return {
    sourceId: uploaded.sourceId,
    filename: uploaded.filename,
    suggestedName,
    suggestedKind,
    zotero: zoteroMeta,
  }
}

export async function fetchZoteroItemMeta(manager, itemKey, overrides = {}) {
  const opt = getOptions(manager, overrides)
  const cleanKey = String(itemKey ?? '').trim()
  if (!cleanKey) throw new Error('请提供 Zotero 条目 Key')
  const { data: rawItem } = await localGet(opt, `/items/${encodeURIComponent(cleanKey)}`)
  if (!rawItem) throw new Error(`Zotero 中未找到条目 ${cleanKey}`)
  const ckMap = await bbtCitekeys(opt, [cleanKey])
  const citekey = ckMap[cleanKey] || extractCitekeyFromExtra(rawItem.data?.extra) || null
  const d = rawItem.data ?? {}
  return {
    itemKey: cleanKey,
    attachmentKey: null,
    attachmentFilename: null,
    citekey,
    itemType: d.itemType || '',
    title: d.title || '',
    creators: formatCreatorsShort(d.creators),
    year: extractYear(d.date),
    doi: d.DOI || null,
    collectionKeys: Array.isArray(d.collections) ? d.collections : [],
    bibliography: zoteroItemToBibliography(rawItem, citekey),
  }
}

function buildPublishPathDisplay(manager, task) {
  const dest = task.publication?.destination
  if (!dest) return ''
  if (manager?.publishRoot && dest.startsWith(manager.publishRoot + path.sep)) {
    return path.join(path.basename(manager.publishRoot), path.relative(manager.publishRoot, dest))
  }
  return dest
}

async function patchRemoteItem(opt, creds, itemKey, computePatch) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const remote = await webRequest(
      opt,
      'GET',
      `/users/${encodeURIComponent(creds.userId)}/items/${encodeURIComponent(itemKey)}`,
      { apiKey: creds.apiKey },
    )
    const patch = computePatch(remote)
    if (!patch.changed) return { updated: false, remote, patch }
    try {
      await webRequest(
        opt,
        'PATCH',
        `/users/${encodeURIComponent(creds.userId)}/items/${encodeURIComponent(itemKey)}`,
        {
          apiKey: creds.apiKey,
          body: patch.body,
          headers: { 'If-Unmodified-Since-Version': String(remote.version) },
        },
      )
      return { updated: true, remote, patch }
    } catch (e) {
      if (e.status === 412 && attempt === 0) continue
      throw e
    }
  }
  return { updated: false }
}

export async function syncTaskToZotero(manager, idOrTask, { silent = false, force = false } = {}, overrides = {}) {
  const taskId = typeof idOrTask === 'string' ? idOrTask : idOrTask?.id
  if (!taskId) return { skipped: true, reason: 'missing-task' }

  const opt = getOptions(manager, overrides)
  const settings = await readZoteroSettings(manager.root)

  const current = await manager.get(taskId)
  if (!current.zotero?.itemKey) {
    return { skipped: true, reason: 'not-linked', task: current }
  }
  if (!force && !settings.autoSync) {
    return { skipped: true, reason: 'auto-sync-disabled', task: current }
  }

  const status = resolveTaskZoteroStatus(current)
  const targetTag = tagForStatus(status, settings)
  const published = Boolean(current.publication?.published || current.stages?.publish?.state === 'done')
  const publishPath = published ? buildPublishPathDisplay(manager, current) : ''
  const managedTags = [
    DEFAULT_ZOTERO_SETTINGS.tagProcessing,
    DEFAULT_ZOTERO_SETTINGS.tagTranscribed,
    DEFAULT_ZOTERO_SETTINGS.tagTranslated,
    settings.tagProcessing,
    settings.tagTranscribed,
    settings.tagTranslated,
    current.zotero.lastSyncedTag,
  ].filter(Boolean)

  try {
    const creds = await requireWebCredentials(opt)
    const now = new Date().toISOString()
    const result = await patchRemoteItem(opt, creds, current.zotero.itemKey, remote => {
      const data = remote?.data ?? {}
      const tagRes = mergeZoteroTags(data.tags, targetTag, managedTags)
      const body = {}
      let changed = false
      if (tagRes.changed) {
        body.tags = tagRes.tags
        changed = true
      }
      let extraRes = { extra: data.extra ?? '', changed: false }
      if (settings.writeExtraPointer) {
        extraRes = upsertDshExtraPointer(data.extra, {
          status,
          published,
          taskId: current.id,
          title: current.name,
          publishPath,
          updatedAt: now,
        })
        if (extraRes.changed) {
          body.extra = extraRes.extra
          changed = true
        }
      }
      return { changed, body, tagNames: tagRes.tagNames, extra: extraRes.extra }
    })

    const saved = await manager.locked(taskId, async () => {
      const fresh = await manager.get(taskId)
      if (!fresh.zotero?.itemKey) return fresh
      fresh.zotero = {
        ...fresh.zotero,
        syncedStatus: status,
        lastSyncedTag: targetTag,
        lastSyncedAt: now,
        pendingSync: false,
        lastError: null,
        extraWritten: settings.writeExtraPointer,
      }
      return manager.save(fresh)
    })

    return {
      ok: true,
      updated: Boolean(result.updated),
      status,
      tag: targetTag,
      extraWritten: settings.writeExtraPointer,
      task: saved,
    }
  } catch (e) {
    const errMsg = String(e?.message ?? e)
    const saved = await manager.locked(taskId, async () => {
      const fresh = await manager.get(taskId).catch(() => null)
      if (!fresh?.zotero?.itemKey) return fresh
      fresh.zotero = {
        ...fresh.zotero,
        pendingSync: true,
        lastError: errMsg,
      }
      return manager.save(fresh)
    })
    if (silent) {
      return { ok: false, pending: true, error: errMsg, task: saved }
    }
    throw e
  }
}

export async function linkTaskToZotero(manager, taskId, { itemKey, syncNow = true } = {}, overrides = {}) {
  const cleanKey = itemKey ? String(itemKey).trim() : ''
  let nextMeta = null
  if (cleanKey) {
    nextMeta = await fetchZoteroItemMeta(manager, cleanKey, overrides)
  }
  const saved = await manager.locked(taskId, async () => {
    const t = await manager.get(taskId)
    if (!cleanKey) {
      delete t.zotero
    } else {
      t.zotero = {
        ...nextMeta,
        attachmentKey: t.zotero?.itemKey === cleanKey ? t.zotero.attachmentKey : null,
        attachmentFilename: t.zotero?.itemKey === cleanKey ? t.zotero.attachmentFilename : null,
        syncedStatus: null,
        lastSyncedTag: t.zotero?.lastSyncedTag ?? null,
        lastSyncedAt: null,
        pendingSync: true,
        lastError: null,
      }
    }
    return manager.save(t)
  })
  if (cleanKey && syncNow) {
    const res = await syncTaskToZotero(manager, saved.id, { silent: true, force: true }, overrides)
    return { task: res.task ?? saved, sync: res }
  }
  return { task: saved, sync: null }
}

export async function syncPendingZoteroTasks(manager, overrides = {}) {
  const tasks = await manager.list()
  const pending = tasks.filter(t => t.zotero?.itemKey && t.zotero?.pendingSync)
  const results = []
  let synced = 0
  let failed = 0
  for (const t of pending) {
    const r = await syncTaskToZotero(manager, t.id, { silent: true, force: true }, overrides)
    if (r.ok) synced++
    else failed++
    results.push({ taskId: t.id, name: t.name, ok: Boolean(r.ok), tag: r.tag ?? null, error: r.error ?? null })
  }
  return { total: pending.length, synced, failed, results }
}
