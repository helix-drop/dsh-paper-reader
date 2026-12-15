import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { TaskManager } from '../modules/pipeline/tasks.js'
import { taskRoutes } from '../modules/pipeline/routes.js'
import {
  mergeZoteroTags,
  upsertDshExtraPointer,
  resolveTaskZoteroStatus,
  zoteroStatus,
  listZoteroCollections,
  listZoteroItems,
  importZoteroAttachment,
  saveZoteroWebConfig,
  syncTaskToZotero,
  linkTaskToZotero,
  syncPendingZoteroTasks,
} from '../modules/pipeline/zotero.js'

function mockResponse(status, body, headers = {}) {
  const isBuf = Buffer.isBuffer(body)
  const text = isBuf ? body.toString('utf8') : typeof body === 'string' ? body : JSON.stringify(body)
  const hdrMap = new Map(Object.entries(headers).map(([k, v]) => [k.toLowerCase(), String(v)]))
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: name => hdrMap.get(String(name).toLowerCase()) ?? null },
    async json() { return JSON.parse(text) },
    async text() { return text },
    async arrayBuffer() {
      const b = isBuf ? body : Buffer.from(text, 'utf8')
      return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength)
    },
  }
}

function createFakeZoteroServer() {
  const state = {
    collections: [
      { key: 'COL_ROOT', data: { name: '政治哲学', parentCollection: false }, meta: { numItems: 2 } },
      { key: 'COL_CHILD', data: { name: '福柯研究', parentCollection: 'COL_ROOT' }, meta: { numItems: 1 } },
    ],
    items: {
      ITEM0001: {
        key: 'ITEM0001',
        version: 10,
        data: {
          key: 'ITEM0001',
          version: 10,
          itemType: 'journalArticle',
          title: 'Surveiller et punir: Notes de lecture',
          creators: [{ creatorType: 'author', firstName: 'Michel', lastName: 'Foucault' }],
          date: '1975',
          publicationTitle: 'Revue de Philosophie',
          volume: '12',
          issue: '3',
          pages: '45-68',
          DOI: '10.1000/foucault.1975',
          extra: 'Citation Key: foucault1975\nOriginal Date: 1975',
          tags: [{ tag: '核心文献' }, { tag: '法语' }],
          collections: ['COL_CHILD'],
        },
      },
      ITEM0002: {
        key: 'ITEM0002',
        version: 4,
        data: {
          key: 'ITEM0002',
          version: 4,
          itemType: 'book',
          title: '历史与阶级意识',
          creators: [{ creatorType: 'author', name: '卢卡奇' }],
          date: '1923',
          publisher: '商务印书馆',
          extra: '',
          tags: [],
          collections: ['COL_ROOT'],
        },
      },
    },
    children: {
      ITEM0001: [
        {
          key: 'ATT00001',
          data: {
            key: 'ATT00001',
            itemType: 'attachment',
            linkMode: 'imported_file',
            title: 'Foucault 1975 PDF',
            filename: 'Foucault_1975.pdf',
            contentType: 'application/pdf',
          },
        },
      ],
      ITEM0002: [],
    },
    files: {
      ATT00001: Buffer.from('%PDF-1.4\n%fake foucault pdf content\n%%EOF\n'),
    },
    citekeys: {
      ITEM0001: 'foucault1975',
      ITEM0002: 'lukacs1923',
    },
    validKey: 'test-zotero-key-123456',
    userId: '987654',
    username: 'hao-test',
    patchCalls: [],
    failNextPatch412: false,
  }

  const fakeFetch = async (url, init = {}) => {
    const u = new URL(url)
    const method = (init.method || 'GET').toUpperCase()

    // Better BibTeX JSON-RPC
    if (u.pathname === '/better-bibtex/json-rpc') {
      const req = JSON.parse(init.body || '{}')
      const keys = req.params?.[0] ?? []
      const res = {}
      for (const k of keys) {
        if (state.citekeys[k]) res[k] = state.citekeys[k]
      }
      return mockResponse(200, { jsonrpc: '2.0', result: res, id: req.id ?? 1 })
    }

    // Local API
    if (u.origin === 'http://127.0.0.1:23119') {
      if (u.pathname === '/api/users/0/collections') {
        const limit = Number(u.searchParams.get('limit') || 100)
        return mockResponse(200, state.collections.slice(0, limit), { 'Total-Results': state.collections.length })
      }
      const colItems = u.pathname.match(/^\/api\/users\/0\/collections\/([^/]+)\/items\/top$/)
      if (colItems) {
        const colKey = decodeURIComponent(colItems[1])
        const q = (u.searchParams.get('q') || '').toLowerCase()
        const list = Object.values(state.items).filter(it =>
          it.data.collections.includes(colKey)
          && (!q || it.data.title.toLowerCase().includes(q)),
        )
        return mockResponse(200, list, { 'Total-Results': list.length })
      }
      if (u.pathname === '/api/users/0/items/top') {
        const q = (u.searchParams.get('q') || '').toLowerCase()
        const list = Object.values(state.items).filter(it =>
          !q || it.data.title.toLowerCase().includes(q),
        )
        return mockResponse(200, list, { 'Total-Results': list.length })
      }
      const itemFile = u.pathname.match(/^\/api\/users\/0\/items\/([^/]+)\/file$/)
      if (itemFile) {
        const attKey = decodeURIComponent(itemFile[1])
        if (state.files[attKey]) return mockResponse(200, state.files[attKey], { 'Content-Type': 'application/pdf' })
        return mockResponse(404, 'Not found')
      }
      const itemChildren = u.pathname.match(/^\/api\/users\/0\/items\/([^/]+)\/children$/)
      if (itemChildren) {
        const k = decodeURIComponent(itemChildren[1])
        return mockResponse(200, state.children[k] ?? [])
      }
      const itemGet = u.pathname.match(/^\/api\/users\/0\/items\/([^/]+)$/)
      if (itemGet) {
        const k = decodeURIComponent(itemGet[1])
        return state.items[k] ? mockResponse(200, state.items[k]) : mockResponse(404, 'Not found')
      }
      return mockResponse(404, 'Unknown local path')
    }

    // Web API v3
    if (u.origin === 'https://api.zotero.org') {
      const apiKey = init.headers?.['Zotero-API-Key']
      if (apiKey !== state.validKey) return mockResponse(403, 'Invalid key')
      if (u.pathname === '/keys/current') {
        return mockResponse(200, {
          userID: Number(state.userId),
          username: state.username,
          access: { user: { library: true, write: true } },
        })
      }
      const itemMatch = u.pathname.match(/^\/users\/([^/]+)\/items\/([^/]+)$/)
      if (itemMatch && itemMatch[1] === state.userId) {
        const key = decodeURIComponent(itemMatch[2])
        const item = state.items[key]
        if (!item) return mockResponse(404, 'Item not found')
        if (method === 'GET') return mockResponse(200, item)
        if (method === 'PATCH') {
          if (state.failNextPatch412) {
            state.failNextPatch412 = false
            item.version += 1
            item.data.version = item.version
            return mockResponse(412, 'Precondition Failed')
          }
          const body = JSON.parse(init.body || '{}')
          state.patchCalls.push({ key, version: init.headers?.['If-Unmodified-Since-Version'], body })
          if (body.tags !== undefined) item.data.tags = body.tags
          if (body.extra !== undefined) item.data.extra = body.extra
          item.version += 1
          item.data.version = item.version
          return mockResponse(204, '')
        }
      }
      return mockResponse(404, 'Unknown web path')
    }

    throw new Error(`Unexpected fetch URL: ${url}`)
  }

  return { state, fakeFetch }
}

test('mergeZoteroTags & upsertDshExtraPointer preserve user data and stay idempotent', () => {
  const t1 = mergeZoteroTags(
    [{ tag: '核心文献' }, { tag: 'DSH/处理中' }],
    'DSH/已转写',
    ['DSH/处理中', 'DSH/已转写', 'DSH/已翻译'],
  )
  assert.equal(t1.changed, true)
  assert.deepEqual(t1.tagNames, ['核心文献', 'DSH/已转写'])

  const t2 = mergeZoteroTags(t1.tags, 'DSH/已转写', ['DSH/处理中', 'DSH/已转写', 'DSH/已翻译'])
  assert.equal(t2.changed, false)

  const extra1 = upsertDshExtraPointer('Citation Key: foucault1975\nOriginal Date: 1975', {
    status: 'transcribed',
    published: false,
    taskId: '11111111-1111-4111-8111-111111111111',
    title: '规训与惩罚',
    updatedAt: '2026-12-15T05:00:00.000Z',
  })
  assert.equal(extra1.changed, true)
  assert.ok(extra1.extra.includes('Citation Key: foucault1975'))
  assert.ok(extra1.extra.includes('Original Date: 1975'))
  assert.ok(extra1.extra.includes('DSH-Status: 已转写'))
  assert.ok(extra1.extra.includes('DSH-Task: 11111111-1111-4111-8111-111111111111'))

  // Updating to published replaces DSH-* lines cleanly without duplicating them
  const extra2 = upsertDshExtraPointer(extra1.extra, {
    status: 'translated',
    published: true,
    taskId: '11111111-1111-4111-8111-111111111111',
    title: '规训与惩罚',
    publishPath: 'MD书籍/规训与惩罚',
    updatedAt: '2026-12-15T06:00:00.000Z',
  })
  assert.equal(extra2.changed, true)
  assert.equal((extra2.extra.match(/^DSH-Status:/gm) ?? []).length, 1)
  assert.ok(extra2.extra.includes('DSH-Status: 已发布（双语精读版）'))
  assert.ok(extra2.extra.includes('DSH-Path: MD书籍/规训与惩罚'))
  assert.ok(extra2.extra.includes('Citation Key: foucault1975'))

  // Exact same state is idempotent (changed === false)
  const extra3 = upsertDshExtraPointer(extra2.extra, {
    status: 'translated',
    published: true,
    taskId: '11111111-1111-4111-8111-111111111111',
    title: '规训与惩罚',
    publishPath: 'MD书籍/规训与惩罚',
    updatedAt: '2026-12-15T06:00:00.000Z',
  })
  assert.equal(extra3.changed, false)
})

test('full Zotero workflow: browse, import PDF, pending sync before API key, stage progression & 412 retry', async () => {
  const tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'dsh-zotero-test-'))
  const webConfigPath = path.join(tmp, 'zotero-api.json')
  const { state, fakeFetch } = createFakeZoteroServer()

  const manager = new TaskManager(tmp, path.join(tmp, 'reading'), {
    publishRoot: path.join(tmp, 'MD书籍'),
    fetch: fakeFetch,
    zoteroOptions: {
      fetch: fakeFetch,
      webConfigPath,
      env: {},
    },
  })
  manager.requireModel = async () => {}

  try {
    // 1. Initial status: local & BBT connected, Web API not configured yet
    const st0 = await zoteroStatus(manager)
    assert.equal(st0.local.ok, true)
    assert.equal(st0.local.collectionsCount, 2)
    assert.equal(st0.bbt.ok, true)
    assert.equal(st0.web.configured, false)

    // 2. Collections & items browse
    const cols = await listZoteroCollections(manager)
    assert.equal(cols.length, 2)
    const pdfOnly = await listZoteroItems(manager, { onlyPdf: true })
    assert.equal(pdfOnly.items.length, 1)
    assert.equal(pdfOnly.items[0].key, 'ITEM0001')
    assert.equal(pdfOnly.items[0].citekey, 'foucault1975')
    assert.equal(pdfOnly.items[0].attachments.length, 1)

    // 3. Import PDF attachment from Zotero into DSH uploads
    const imported = await importZoteroAttachment(manager, { itemKey: 'ITEM0001', attachmentKey: 'ATT00001' })
    assert.ok(imported.sourceId)
    assert.equal(imported.suggestedKind, 'paper')
    assert.equal(imported.zotero.citekey, 'foucault1975')
    assert.equal(imported.zotero.bibliography.doi, '10.1000/foucault.1975')

    // 4. Create task before Web API Key is configured -> succeeds & marks pendingSync
    const created = await manager.create({
      sourceId: imported.sourceId,
      kind: 'paper',
      name: imported.suggestedName,
      workerId: 'openai:gpt-4o',
      zotero: imported.zotero,
    })
    // Wait a tick for non-blocking sync attempt
    await new Promise(r => setTimeout(r, 40))
    const afterCreate = await manager.get(created.id)
    assert.equal(afterCreate.zotero.itemKey, 'ITEM0001')
    assert.equal(afterCreate.zotero.pendingSync, true)
    assert.match(afterCreate.zotero.lastError, /API Key/)

    // Cross-reference in Zotero picker now shows linked DSH task
    const afterItems = await listZoteroItems(manager, { onlyPdf: true })
    assert.equal(afterItems.items[0].dshTasks.length, 1)
    assert.equal(afterItems.items[0].dshTasks[0].taskId, created.id)

    // 5. Save Web API Key (writes 0600 file in exact zot.py format) & flush pending sync
    const savedWeb = await saveZoteroWebConfig(manager, { apiKey: state.validKey })
    assert.equal(savedWeb.saved, true)
    assert.equal(savedWeb.userId, state.userId)
    const rawCfg = JSON.parse(await fs.readFile(webConfigPath, 'utf8'))
    assert.equal(rawCfg.api_key, state.validKey)
    assert.equal(rawCfg.user_id, state.userId)

    const flushed = await syncPendingZoteroTasks(manager)
    assert.equal(flushed.synced, 1)
    assert.equal(flushed.failed, 0)
    assert.deepEqual(
      state.items.ITEM0001.data.tags.map(t => t.tag),
      ['核心文献', '法语', 'DSH/处理中'],
    )
    assert.ok(state.items.ITEM0001.data.extra.includes('DSH-Status: 处理中'))
    assert.ok(state.items.ITEM0001.data.extra.includes('Citation Key: foucault1975'))

    // 6. Stage progression: assemble -> DSH/已转写 (with 412 conflict retry!)
    const tTrans = await manager.get(created.id)
    tTrans.stages.assemble = { state: 'done', at: new Date().toISOString() }
    await manager.save(tTrans)
    assert.equal(resolveTaskZoteroStatus(tTrans), 'transcribed')

    state.failNextPatch412 = true
    const sync1 = await syncTaskToZotero(manager, created.id, { force: true })
    assert.equal(sync1.ok, true)
    assert.equal(sync1.tag, 'DSH/已转写')
    assert.deepEqual(
      state.items.ITEM0001.data.tags.map(t => t.tag),
      ['核心文献', '法语', 'DSH/已转写'],
    )
    assert.ok(state.items.ITEM0001.data.extra.includes('DSH-Status: 已转写'))

    // 7. Stage progression: published -> DSH/已翻译 + DSH-Path in Extra
    const tPub = await manager.get(created.id)
    tPub.stages.translationCheck = { state: 'done', at: new Date().toISOString() }
    tPub.stages.publish = { state: 'done', at: new Date().toISOString() }
    tPub.publication = {
      published: true,
      destination: path.join(tmp, 'MD书籍', 'Surveiller et punir'),
    }
    await manager.save(tPub)
    const sync2 = await syncTaskToZotero(manager, created.id, { force: true })
    assert.equal(sync2.ok, true)
    assert.equal(sync2.tag, 'DSH/已翻译')
    assert.deepEqual(
      state.items.ITEM0001.data.tags.map(t => t.tag),
      ['核心文献', '法语', 'DSH/已翻译'],
    )
    assert.ok(state.items.ITEM0001.data.extra.includes('DSH-Status: 已发布（双语精读版）'))
    assert.ok(state.items.ITEM0001.data.extra.includes('DSH-Path: MD书籍/Surveiller et punir'))

    // 8. Re-link & unlink an existing task to ITEM0002
    const relinked = await linkTaskToZotero(manager, created.id, { itemKey: 'ITEM0002', syncNow: true })
    assert.equal(relinked.task.zotero.itemKey, 'ITEM0002')
    assert.equal(relinked.sync.ok, true)
    assert.deepEqual(state.items.ITEM0002.data.tags.map(t => t.tag), ['DSH/已翻译'])

    const unlinked = await linkTaskToZotero(manager, created.id, { itemKey: null })
    assert.equal(unlinked.task.zotero, undefined)

    // 9. Verify routes are registered on taskRoutes
    const routes = taskRoutes(manager)
    assert.ok(routes.some(r => r.method === 'GET' && r.pattern.test('/pipeline/zotero/status')))
    assert.ok(routes.some(r => r.method === 'POST' && r.pattern.test('/pipeline/zotero/import')))
    assert.ok(routes.some(r => r.method === 'POST' && r.pattern.test('/pipeline/zotero/tasks/abc/sync')))
    assert.ok(routes.some(r => r.method === 'POST' && r.pattern.test('/pipeline/zotero/tasks/abc/link')))
  } finally {
    await manager.index.close()
    await fs.rm(tmp, { recursive: true, force: true })
  }
})
