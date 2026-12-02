import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import http from 'node:http'
import { TaskManager } from '../modules/pipeline/tasks.js'
import { taskRoutes } from '../modules/pipeline/routes.js'
import { createSyncServer } from '../sync-server/server.mjs'
import { DirectApiModels } from '../sync-server/cloud-models.mjs'

async function startHttpRoutes(routes) {
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1')
    const rest = url.pathname.slice('/api/paper-reader'.length) || '/'
    for (const r of routes) {
      if (r.method !== req.method) continue
      const m = rest.match(r.pattern)
      if (m) {
        try {
          return await r.handler(req, res, url, m)
        } catch (err) {
          res.writeHead(500, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ error: err.message }))
          return
        }
      }
    }
    res.writeHead(404)
    res.end('not found')
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const addr = server.address()
  return { server, baseUrl: `http://127.0.0.1:${addr.port}` }
}

/**
 * Starts a mock upstream LLM server supporting OpenAI /chat/completions,
 * Anthropic /v1/messages, and Gemini :streamGenerateContent.
 * Automatically responds with valid JSONLINE payloads for glossary analysis,
 * consolidation, block-preserving Markdown translation, and review packets.
 */
async function startMockLlmServer() {
  const calls = []
  const server = http.createServer(async (req, res) => {
    const chunks = []
    for await (const c of req) chunks.push(c)
    const rawBody = Buffer.concat(chunks).toString('utf8')
    const body = rawBody ? JSON.parse(rawBody) : {}
    calls.push({ url: req.url, headers: req.headers, body })

    const extractPromptText = () => {
      if (Array.isArray(body.messages)) {
        return body.messages
          .map(m => (typeof m.content === 'string' ? m.content : (m.content ?? []).map(b => b.text ?? '').join('\n')))
          .join('\n')
      }
      if (Array.isArray(body.contents)) {
        return body.contents.flatMap(c => (c.parts ?? []).map(p => p.text ?? '')).join('\n')
      }
      return ''
    }

    const promptText = extractPromptText()
    let replyText = 'OK'

    // 1. Check for JSONLINE batch (glossary or translation)
    const fence = [...promptText.matchAll(/```jsonline\s*\r?\n([\s\S]*?)```/gi)].at(-1)
    if (fence) {
      const lines = fence[1].split(/\r?\n/).map(l => l.trim()).filter(Boolean)
      const outLines = []
      for (const line of lines) {
        const item = JSON.parse(line)
        let inner = null
        try { inner = JSON.parse(item.text) } catch {}
        if (inner && typeof inner === 'object' && inner.unitId && Array.isArray(inner.passages)) {
          // Glossary analysis unit
          const p0 = inner.passages[0]
          const terms = p0 && /phenomenology/i.test(p0.text)
            ? [{
                src: 'phenomenology',
                dst: '现象学',
                category: 'concept',
                sense: '哲学方法论',
                uncertain: false,
                evidence: { blockId: p0.blockId, quote: 'phenomenology' },
              }]
            : []
          outLines.push(JSON.stringify({ id: item.id, text: JSON.stringify({ unitId: inner.unitId, terms }) }))
        } else if (inner && typeof inner === 'object' && inner.unitId && Array.isArray(inner.entries)) {
          // Glossary consolidation unit
          outLines.push(JSON.stringify({ id: item.id, text: JSON.stringify({ unitId: inner.unitId, groups: [] }) }))
        } else {
          // Markdown translation block: preserve heading prefix, footnote markers & <!--dsh-block:...-->
          let srcText = String(item.text)
          const markerMatch = srcText.match(/(\s*<!--\s*dsh-block:[a-zA-Z0-9_-]+\s*-->\s*)$/)
          const marker = markerMatch ? markerMatch[1] : ''
          const clean = markerMatch ? srcText.slice(0, markerMatch.index) : srcText
          let translated
          if (/^#\s+/.test(clean)) {
            translated = '# 现象学导论'
          } else if (/^\[\^1\]:/.test(clean)) {
            translated = '[^1]: 原文注释说明。'
          } else {
            translated = '本文探讨现代哲学中的现象学问题[^1]。'
          }
          outLines.push(JSON.stringify({ id: item.id, text: translated + marker }))
        }
      }
      replyText = outLines.join('\n')
    } else if (/review|审校|packet|packets/i.test(promptText)) {
      const packetMatch = promptText.match(/"packet"\s*:\s*"(\d+)"|分包\s*(\d+)/)
      const packetId = packetMatch?.[1] ?? packetMatch?.[2] ?? '001'
      replyText = JSON.stringify({
        packet: packetId,
        status: 'pass',
        patches: [],
        candidate_decisions: [],
        glossary_decisions: [],
        source_corrections: [],
        source_notes: [],
        unresolved: [],
      })
    }

    if (req.url.includes('/messages')) {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({
        id: 'msg_mock',
        type: 'message',
        role: 'assistant',
        content: [{ type: 'text', text: replyText }],
        stop_reason: 'end_turn',
        usage: { input_tokens: 10, output_tokens: 20 },
      }))
      return
    }
    if (req.url.includes('streamGenerateContent')) {
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      res.end(
        'data: ' + JSON.stringify({
          candidates: [{ content: { parts: [{ text: replyText }] }, finishReason: 'STOP' }],
          usageMetadata: { promptTokenCount: 10, candidatesTokenCount: 20 },
        }) + '\n\n',
      )
      return
    }

    if (body.stream) {
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      res.write('data: ' + JSON.stringify({
        id: 'chatcmpl_mock',
        choices: [{ index: 0, delta: { content: replyText }, finish_reason: null }],
      }) + '\n\n')
      res.write('data: ' + JSON.stringify({
        id: 'chatcmpl_mock',
        choices: [{ index: 0, delta: {}, finish_reason: 'stop' }],
        usage: { prompt_tokens: 12, completion_tokens: 24 },
      }) + '\n\n')
      res.end('data: [DONE]\n\n')
      return
    }

    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify({
      id: 'chatcmpl_mock',
      object: 'chat.completion',
      choices: [{ index: 0, message: { role: 'assistant', content: replyText }, finish_reason: 'stop' }],
      usage: { prompt_tokens: 12, completion_tokens: 24 },
    }))
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port
  return { server, baseUrl: `http://127.0.0.1:${port}`, calls }
}

test('DirectApiModels supports OpenAI SSE, Anthropic, Gemini, vision payloads, and lease gateway', async () => {
  const llm = await startMockLlmServer()
  try {
    const models = new DirectApiModels({
      getConfig: async () => ({
        enabled: true,
        defaultModel: 'oa/gpt-test',
        providers: [
          { id: 'oa', name: 'OpenAI Mock', protocol: 'openai', baseUrl: `${llm.baseUrl}/v1`, apiKey: 'sk-oa-secret', models: [{ id: 'gpt-test', vision: true }] },
          { id: 'ant', name: 'Anthropic Mock', protocol: 'anthropic', baseUrl: `${llm.baseUrl}/v1`, apiKey: 'sk-ant-secret', models: [{ id: 'claude-test', vision: true }] },
          { id: 'gem', name: 'Gemini Mock', protocol: 'gemini', baseUrl: `${llm.baseUrl}/v1beta`, apiKey: 'gem-secret', models: [{ id: 'gemini-test', vision: true }] },
        ],
      }),
    })

    const cat = await models.catalog()
    assert.equal(cat.groups.length, 3)
    assert.deepEqual(cat.default, { provider: 'oa', model: 'gpt-test' })

    const r1 = await models.generate({ provider: 'oa', model: 'gpt-test' }, {
      messages: [{ role: 'user', content: [{ type: 'text', text: 'hello' }, { type: 'image', mediaType: 'image/png', data: 'AAAA' }] }],
    })
    assert.equal(r1.text, 'OK')

    const r2 = await models.generate({ provider: 'ant', model: 'claude-test' }, {
      messages: [{ role: 'user', content: 'hello' }],
    })
    assert.equal(r2.text, 'OK')

    const r3 = await models.generate({ provider: 'gem', model: 'gemini-test' }, {
      messages: [{ role: 'user', content: 'hello' }],
    })
    assert.equal(r3.text, 'OK')

    // Verify lease gateway works for /call and /v1/chat/completions
    const lease = await models.openLease([{ provider: 'oa', model: 'gpt-test' }])
    try {
      const callRes = await fetch(`${lease.url}/call`, {
        method: 'POST',
        headers: { 'content-type': 'application/json', authorization: `Bearer ${lease.token}` },
        body: JSON.stringify({ provider: 'oa', model: 'gpt-test', prompt: 'test vision', images: [{ mediaType: 'image/png', data: 'AAAA', name: 'p1.png' }] }),
      })
      assert.equal(callRes.status, 200)
      const callJson = await callRes.json()
      assert.equal(callJson.text, 'OK')
    } finally {
      await lease.close()
    }
  } finally {
    await new Promise(r => llm.server.close(r))
  }
})

test('End-to-end optional cloud pipeline: PC configures cloud API -> dispatches task -> cloud runs glossary + headless translate + harness review + publishes -> PC pulls back into local library', async () => {
  const pcRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'cloud-pipe-pc-'))
  const cloudData = await fs.mkdtemp(path.join(os.tmpdir(), 'cloud-pipe-srv-'))
  const readingRoot = path.join(pcRoot, 'papers')
  await fs.mkdir(readingRoot, { recursive: true })
  await fs.mkdir(path.join(pcRoot, 'Book/TestPaper'), { recursive: true })

  const srcMd = '# Introduction to Phenomenology\n\nThis paper examines phenomenology in modern philosophy[^1].\n\n[^1]: Source footnote text.\n'
  const srcFile = path.join(pcRoot, 'Book/TestPaper/paper.md')
  await fs.writeFile(srcFile, srcMd, 'utf8')

  const llm = await startMockLlmServer()
  const manager = new TaskManager(pcRoot, readingRoot)
  const pcRoutes = taskRoutes(manager, async () => {})
  const { server: pcServer, baseUrl: pcUrl } = await startHttpRoutes(pcRoutes)
  const { server: cloudServer, token } = await createSyncServer({ dataDir: cloudData, token: 'root-secret-token-123456' })
  await new Promise(resolve => cloudServer.listen(0, '127.0.0.1', resolve))
  const cloudUrl = `http://127.0.0.1:${cloudServer.address().port}`

  try {
    // 1. Paired mobile device MUST be blocked (403) from /cloud-pipeline/*
    const pairCodeRes = await fetch(`${cloudUrl}/api/paper-reader/sync/auth/pair-code`, {
      method: 'POST',
      headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
      body: JSON.stringify({}),
    })
    const { code } = await pairCodeRes.json()
    const pairRes = await fetch(`${cloudUrl}/api/paper-reader/sync/auth/pair`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ code, deviceId: 'mobile-1', deviceName: 'Phone' }),
    })
    const { token: deviceToken } = await pairRes.json()
    const mobileBlocked = await fetch(`${cloudUrl}/api/paper-reader/cloud-pipeline/status`, {
      headers: { authorization: `Bearer ${deviceToken}` },
    })
    assert.equal(mobileBlocked.status, 403)

    // 2. Bind PC cloud sync
    const syncCfgRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/sync/config`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ cloudUrl, token, deviceName: 'PC Test', includePdf: false, startBackground: false }),
    })
    assert.equal(syncCfgRes.status, 200)

    // 3. Configure cloud LLM provider from PC routes
    const cloudCfgRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/cloud-execution/config`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        enabled: true,
        defaultModel: 'relay/gpt-cloud',
        translationConcurrency: 2,
        providers: [
          {
            id: 'relay',
            name: 'Cloud Relay',
            protocol: 'openai',
            baseUrl: `${llm.baseUrl}/v1`,
            apiKey: 'sk-cloud-secret-9999',
            models: [{ id: 'gpt-cloud', name: 'GPT Cloud', vision: true }],
          },
        ],
      }),
    })
    assert.equal(cloudCfgRes.status, 200)
    const cloudCfg = await cloudCfgRes.json()
    assert.equal(cloudCfg.enabled, true)
    assert.equal(cloudCfg.modelsConfigured, true)
    assert.equal(cloudCfg.markdownPipelineReady, true)
    assert.equal(cloudCfg.config.providers[0].hasApiKey, true)
    assert.ok(!JSON.stringify(cloudCfg).includes('sk-cloud-secret-9999'), 'Raw API key must never leak in responses')

    // Updating provider without resending apiKey preserves existing key
    const updateRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/cloud-execution/config`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        enabled: true,
        defaultModel: 'relay/gpt-cloud',
        providers: [
          {
            id: 'relay',
            name: 'Cloud Relay Updated',
            protocol: 'openai',
            baseUrl: `${llm.baseUrl}/v1`,
            models: [{ id: 'gpt-cloud', name: 'GPT Cloud', vision: true }],
          },
        ],
      }),
    })
    const updatedCfg = await updateRes.json()
    assert.equal(updatedCfg.config.providers[0].hasApiKey, true)

    // Test provider connectivity via PC route
    const testProvRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/cloud-execution/test-provider`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        id: 'relay',
        protocol: 'openai',
        baseUrl: `${llm.baseUrl}/v1`,
        models: ['gpt-cloud'],
      }),
    })
    assert.equal(testProvRes.status, 200)
    const testProv = await testProvRes.json()
    assert.equal(testProv.ok, true)

    // 4. Create task on PC targeting cloud execution
    const catalog = await manager.catalog()
    const source = catalog.find(s => s.path === srcFile)
    assert.ok(source)

    const createRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        sourceId: source.id,
        kind: 'paper',
        name: 'Phenomenology Cloud Paper',
        executionTarget: 'cloud',
        workerId: 'relay:gpt-cloud',
      }),
    })
    assert.equal(createRes.status, 200)
    const createdTask = await createRes.json()
    assert.equal(createdTask.executionTarget, 'cloud')

    // Set confirmed language profile on PC before dispatching
    const tLocal = await manager.get(createdTask.id)
    tLocal.inspection = { fingerprint: tLocal.input.fingerprint, verdict: 'MARKDOWN', blocks: 3, pages: 0 }
    tLocal.profile = { document_type: 'paper', language: 'en', confirmed: true, source_fingerprint: tLocal.input.fingerprint }
    tLocal.stages.inspect = { state: 'done', at: new Date().toISOString() }
    await manager.save(tLocal)

    // 5. Dispatch full-auto cloud execution from PC
    const dispatchRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/cloud/dispatch`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        autoChainAll: true,
        models: {
          workerId: 'relay:gpt-cloud',
          translationModel: 'relay/gpt-cloud',
          reviewModel: 'relay/gpt-cloud',
          orchestratorModel: 'relay/gpt-cloud',
        },
      }),
    })
    assert.equal(dispatchRes.status, 200)

    // Wait for cloud auto-chain to finish (glossary -> translate -> check -> review -> publish -> cloud library)
    let latest = null
    const deadline = Date.now() + 20000
    while (Date.now() < deadline) {
      const res = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}?syncCloud=1`)
      latest = await res.json()
      if (latest.cloudExecution?.publishedOnCloud && latest.state === 'idle') break
      if (latest.state === 'blocked') {
        assert.fail(`Cloud task blocked unexpectedly: ${latest.message}`)
      }
      await new Promise(r => setTimeout(r, 200))
    }
    assert.equal(latest.cloudExecution?.publishedOnCloud, true, `Expected publishedOnCloud, got: ${JSON.stringify(latest.cloudExecution)}`)

    // 6. Verify Cloud Sync Library immediately serves the published book to mobile clients!
    const mobileLibRes = await fetch(`${cloudUrl}/api/paper-reader/pipeline/library`, {
      headers: { authorization: `Bearer ${deviceToken}` },
    })
    assert.equal(mobileLibRes.status, 200)
    const mobileLib = await mobileLibRes.json()
    assert.equal(mobileLib.documents.length, 1)
    assert.equal(mobileLib.documents[0].id, createdTask.id)

    // 6b. Verify live cloud session viewing (events, SSE stream, and model trace) works on BOTH
    // paired mobile/web devices (read-only) AND PC proxy routes without leaking API keys!
    const mobileTasksRes = await fetch(`${cloudUrl}/api/paper-reader/cloud-pipeline/live/tasks`, {
      headers: { authorization: `Bearer ${deviceToken}` },
    })
    assert.equal(mobileTasksRes.status, 200)
    const mobileTasks = await mobileTasksRes.json()
    assert.ok(mobileTasks.tasks.some(x => x.id === createdTask.id))

    const mobileEventsRes = await fetch(
      `${cloudUrl}/api/paper-reader/cloud-pipeline/live/tasks/${createdTask.id}/events`,
      { headers: { authorization: `Bearer ${deviceToken}` } },
    )
    assert.equal(mobileEventsRes.status, 200)
    const mobileEvents = await mobileEventsRes.json()
    assert.ok(mobileEvents.events.length >= 3, 'Expected cloud execution events to be recorded')
    assert.ok(!JSON.stringify(mobileEvents).includes('sk-cloud-secret-9999'))
    const eventWithTrace = mobileEvents.events.find(e => e.requestId)
    assert.ok(eventWithTrace, 'Expected at least one model request event with requestId')

    // Mobile/web SSE stream receives immediate snapshot frame
    const sseCtrl = new AbortController()
    const mobileSseRes = await fetch(
      `${cloudUrl}/api/paper-reader/cloud-pipeline/live/tasks/${createdTask.id}/stream`,
      { headers: { authorization: `Bearer ${deviceToken}` }, signal: sseCtrl.signal },
    )
    assert.equal(mobileSseRes.status, 200)
    assert.ok(mobileSseRes.headers.get('content-type').includes('text/event-stream'))
    const sseReader = mobileSseRes.body.getReader()
    const firstChunk = await sseReader.read()
    const sseText = new TextDecoder().decode(firstChunk.value)
    assert.ok(sseText.includes('event: snapshot'), `Expected snapshot SSE frame, got: ${sseText.slice(0, 200)}`)
    sseCtrl.abort()
    await sseReader.cancel().catch(() => {})

    // Mobile/web trace inspection
    const traceRes = await fetch(
      `${cloudUrl}/api/paper-reader/cloud-pipeline/live/tasks/${createdTask.id}/traces/${eventWithTrace.requestId}`,
      { headers: { authorization: `Bearer ${deviceToken}` } },
    )
    assert.equal(traceRes.status, 200)
    const traceData = await traceRes.json()
    assert.equal(traceData.requestId, eventWithTrace.requestId)
    assert.ok(traceData.response && traceData.response.length > 0)
    assert.ok(!JSON.stringify(traceData).includes('sk-cloud-secret-9999'))

    // PC proxy routes for events, trace, and SSE stream
    const pcEventsRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/cloud/events`)
    assert.equal(pcEventsRes.status, 200)
    const pcEvents = await pcEventsRes.json()
    assert.ok(pcEvents.events.length >= 3)

    const pcTraceRes = await fetch(
      `${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/cloud/traces/${eventWithTrace.requestId}`,
    )
    assert.equal(pcTraceRes.status, 200)
    assert.equal((await pcTraceRes.json()).requestId, eventWithTrace.requestId)

    const pcSseCtrl = new AbortController()
    const pcSseRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/cloud/stream`, {
      signal: pcSseCtrl.signal,
    })
    assert.equal(pcSseRes.status, 200)
    const pcReader = pcSseRes.body.getReader()
    const pcFirst = new TextDecoder().decode((await pcReader.read()).value)
    assert.ok(pcFirst.includes('event: snapshot'))
    pcSseCtrl.abort()
    await pcReader.cancel().catch(() => {})

    const mobileReadRes = await fetch(`${cloudUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/reading`, {
      headers: { authorization: `Bearer ${deviceToken}` },
    })
    assert.equal(mobileReadRes.status, 200)
    const mobileRead = await mobileReadRes.json()
    assert.ok(mobileRead.blocks.some(b => (b.translation || b.text).includes('现象学')))

    // 7. Pull cloud result back to PC local workspace & verify PC library + reading
    const pullRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/cloud/pull`, {
      method: 'POST',
    })
    assert.equal(pullRes.status, 200)
    const pulled = await pullRes.json()
    assert.equal(pulled.publication?.published, true)
    assert.equal(pulled.translationReport?.passed, true)
    assert.equal(pulled.review?.status, 'pass')

    const pcLibRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/library`)
    const pcLib = await pcLibRes.json()
    assert.ok(pcLib.documents.some(d => d.id === createdTask.id))

    const pcReadRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/reading`)
    assert.equal(pcReadRes.status, 200)
    const pcRead = await pcReadRes.json()
    assert.ok(pcRead.blocks.some(b => (b.translation || '').includes('现象学')))

    // 8. Switch execution target back to local and back to cloud
    const toLocalRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${createdTask.id}/execution-target`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ executionTarget: 'local' }),
    })
    assert.equal((await toLocalRes.json()).executionTarget, 'local')

    // 9. Mid-pipeline handoff: locally transcribed PDF (with assembled markdown + source map)
    // handed off to cloud for Stage 2+3 WITHOUT mounting PDF transcription scripts on cloud!
    const pdfFile = path.join(pcRoot, 'Book/TestPaper/scanned.pdf')
    await fs.writeFile(pdfFile, Buffer.from('%PDF-1.4\n%fake-pdf-bytes\n%%EOF\n'))
    const pdfCatalog = await manager.catalog()
    const pdfSource = pdfCatalog.find(s => s.path === pdfFile)
    const pdfCreateRes = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        sourceId: pdfSource.id,
        kind: 'paper',
        name: 'Local Transcribed PDF Handoff',
        executionTarget: 'cloud',
        workerId: 'relay:gpt-cloud',
      }),
    })
    const pdfTask = await pdfCreateRes.json()
    const tPdf = await manager.get(pdfTask.id)
    const pdfBookDir = path.join(manager.aiDir(tPdf), 'book')
    await fs.mkdir(pdfBookDir, { recursive: true })
    const assembledOrig = path.join(pdfBookDir, 'handoff-full.md')
    await fs.writeFile(assembledOrig, srcMd, 'utf8')
    const { hash, markdownBlocks } = await import('../modules/pipeline/markdown.js')
    const { writeSourceMap } = await import('../modules/pipeline/source-map.js')
    await writeSourceMap(assembledOrig, {
      schemaVersion: 1,
      view: 'original',
      markdownSha256: hash(srcMd),
      pdf: {
        file: path.relative(path.dirname(assembledOrig), pdfFile),
        sha256: tPdf.input.fingerprint,
        totalPages: 2,
      },
      blocks: markdownBlocks(srcMd).map((b, i) => ({
        blockId: `b-${i + 1}`,
        markdownBlockId: b.id,
        type: b.type,
        sourcePids: [`p-${i + 1}`],
        pdfPages: [1],
        pdfPageRanges: [[1, 1]],
        logicalPages: [1],
        regions: [],
      })),
    })
    const nowIso = new Date().toISOString()
    tPdf.inspection = { fingerprint: tPdf.input.fingerprint, verdict: 'SCANNED', pages: 2 }
    tPdf.profile = { document_type: 'paper', language: 'en', book_type: 'footnote_only', note_location: 'per_page_bottom', note_numbering: 'continuous', layout: 'single', start_page: 1, end_page: 2, confirmed: true, source_fingerprint: tPdf.input.fingerprint }
    tPdf.stages = {
      inspect: { state: 'done', at: nowIso },
      normalize: { state: 'done', at: nowIso },
      images: { state: 'done', at: nowIso },
      prepare: { state: 'done', at: nowIso },
      transcribe: { state: 'done', at: nowIso },
      verify: { state: 'done', at: nowIso },
      assemble: { state: 'done', at: nowIso },
    }
    await manager.save(tPdf)

    const handoffDispatch = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${pdfTask.id}/cloud/dispatch`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        autoChainAll: true,
        options: { reviewMode: 'local-agy', stopBeforeReview: true },
        models: { translationModel: 'relay/gpt-cloud', reviewModel: 'relay/gpt-cloud', orchestratorModel: 'relay/gpt-cloud' },
      }),
    })
    assert.equal(handoffDispatch.status, 200, JSON.stringify(await handoffDispatch.clone().json().catch(() => ({}))))

    let pdfLatest = null
    const pdfDeadline = Date.now() + 20000
    while (Date.now() < pdfDeadline) {
      const r = await fetch(`${pcUrl}/api/paper-reader/pipeline/tasks/${pdfTask.id}?syncCloud=1`)
      pdfLatest = await r.json()
      if (pdfLatest.cloudExecution?.translationPassed && pdfLatest.state === 'idle' && !pdfLatest.cloudExecution?.autoChaining) break
      if (pdfLatest.state === 'blocked') assert.fail(`PDF handoff blocked: ${pdfLatest.message}`)
      await new Promise(r => setTimeout(r, 200))
    }
    assert.equal(pdfLatest.cloudExecution?.translationPassed, true)
    assert.equal(pdfLatest.cloudExecution?.publishedOnCloud, false)
  } finally {
    await manager.index.close()
    await new Promise(r => pcServer.close(r))
    await new Promise(r => cloudServer.close(r))
    await new Promise(r => llm.server.close(r))
    await fs.rm(pcRoot, { recursive: true, force: true })
    await fs.rm(cloudData, { recursive: true, force: true })
  }
})

test('DirectApiModels injects x-opencode-session header for opencode endpoints', async () => {
  const seenHeaders = []
  const models = new DirectApiModels({
    getConfig: async () => ({
      enabled: true,
      providers: [{
        id: 'opencode-go',
        name: 'OpenCode Go',
        protocol: 'openai',
        baseUrl: 'https://opencode.ai/inference/go/openai/v1',
        apiKey: 'sk-test-opencode',
        models: [{ id: 'claude-haiku-5-5', name: 'Claude Haiku 5.5', vision: true }],
      }],
    }),
    fetchImpl: async (_url, init) => {
      seenHeaders.push(init.headers)
      return new Response(JSON.stringify({
        choices: [{ message: { content: 'OK' }, finish_reason: 'stop' }],
      }), { status: 200, headers: { 'content-type': 'application/json' } })
    },
  })
  const res = await models.generate(
    { provider: 'opencode-go', model: 'claude-haiku-5-5' },
    { messages: [{ role: 'user', content: [{ type: 'text', text: 'hi' }] }], sessionId: 'paper-reader-abc' },
  )
  assert.equal(res.text, 'OK')
  assert.equal(seenHeaders.length, 1)
  assert.equal(seenHeaders[0]['x-opencode-session'], 'paper-reader-abc')
})
