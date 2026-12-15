import { resolvePythonBin } from '../shared/runtime-env.js'
const PYTHON_BIN = resolvePythonBin()
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import vm from 'node:vm'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { randomUUID } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { DirectApiModels } from '../sync-server/cloud-models.mjs'
import { HarnessModels } from '../modules/pipeline/harness-models.js'
import { TaskManager } from '../modules/pipeline/tasks.js'
import { assertPhaseApproved } from '../modules/pipeline/phases.js'
import { hash } from '../modules/pipeline/markdown.js'

const exec = promisify(execFile)
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const RUNTIME = path.join(ROOT, 'runtime')

test('DirectApiModels routes PDF payloads to OpenAI Responses, Anthropic document, and Gemini inlineData', async () => {
  const seen = []
  const models = new DirectApiModels({
    getConfig: async () => ({
      enabled: true,
      providers: [
        {
          id: 'opencode-go',
          name: 'OpenCode Go',
          protocol: 'openai',
          baseUrl: 'https://opencode.ai/inference/go/openai/v1',
          apiKey: 'sk-test-go',
          models: [
            { id: 'muse-ember-1.1-free', name: 'Muse Ember 1.1 Free', vision: true, pdf: true },
            { id: 'image-only', name: 'Image Only', vision: true },
          ],
        },
        {
          id: 'anthropic',
          name: 'Anthropic',
          protocol: 'anthropic',
          baseUrl: 'https://api.anthropic.com/v1',
          apiKey: 'sk-test-ant',
          models: [{ id: 'claude-sonnet', vision: true, pdf: true }],
        },
        {
          id: 'gemini',
          name: 'Gemini',
          protocol: 'gemini',
          baseUrl: 'https://generativelanguage.googleapis.com/v1beta',
          apiKey: 'sk-test-gem',
          models: [{ id: 'gemini-2.5-flash', vision: true, pdf: true }],
        },
      ],
    }),
    fetchImpl: async (url, init) => {
      const body = JSON.parse(init.body)
      seen.push({ url, headers: init.headers, body })
      if (url.endsWith('/responses')) {
        const sse = [
          'data: ' + JSON.stringify({ type: 'response.output_text.delta', delta: '{"ok":' }),
          'data: ' + JSON.stringify({ type: 'response.output_text.delta', delta: 'true}' }),
          'data: ' + JSON.stringify({ type: 'response.completed', response: { usage: { input_tokens: 120, output_tokens: 10 } } }),
          '',
        ].join('\n\n')
        return new Response(sse, { status: 200, headers: { 'content-type': 'text/event-stream' } })
      }
      if (url.includes('/messages')) {
        return new Response(JSON.stringify({
          content: [{ type: 'text', text: 'ant-ok' }],
          stop_reason: 'end_turn',
          usage: { input_tokens: 50, output_tokens: 5 },
        }), { status: 200, headers: { 'content-type': 'application/json' } })
      }
      return new Response(JSON.stringify({
        candidates: [{ content: { parts: [{ text: 'gem-ok' }] }, finishReason: 'STOP' }],
        usageMetadata: { promptTokenCount: 40, candidatesTokenCount: 4 },
      }), { status: 200, headers: { 'content-type': 'application/json' } })
    },
  })

  const cat = await models.catalog()
  assert.deepEqual(cat.groups[0].models[0].inputModalities, ['text', 'image', 'pdf'])
  assert.deepEqual(cat.groups[0].models[1].inputModalities, ['text', 'image'])

  const pdfBlock = { type: 'file', mediaType: 'application/pdf', data: 'JVBERi0xLjQK', name: 'pages_001.pdf' }
  await assert.rejects(
    models.generate({ provider: 'opencode-go', model: 'image-only' }, {
      messages: [{ role: 'user', content: [{ type: 'text', text: 'read' }, pdfBlock] }],
    }),
    /不支持 PDF/,
  )

  const oaRes = await models.generate(
    { provider: 'opencode-go', model: 'muse-ember-1.1-free', reasoningEffort: 'low' },
    {
      system: 'sys',
      messages: [{ role: 'user', content: [{ type: 'text', text: 'read' }, pdfBlock] }],
      sessionId: 'ses-pdf-1',
    },
  )
  assert.equal(oaRes.text, '{"ok":true}')
  assert.deepEqual(oaRes.usage, { inputTokens: 120, outputTokens: 10 })
  assert.equal(seen[0].url, 'https://opencode.ai/inference/go/openai/v1/responses')
  assert.equal(seen[0].headers['x-opencode-session'], 'ses-pdf-1')
  assert.equal(seen[0].body.input[0].content[1].type, 'input_file')
  assert.equal(seen[0].body.input[0].content[1].filename, 'pages_001.pdf')
  assert.equal(seen[0].body.input[0].content[1].file_data, 'data:application/pdf;base64,JVBERi0xLjQK')

  const antRes = await models.generate(
    { provider: 'anthropic', model: 'claude-sonnet' },
    { messages: [{ role: 'user', content: [{ type: 'text', text: 'read' }, pdfBlock] }] },
  )
  assert.equal(antRes.text, 'ant-ok')
  assert.equal(seen[1].body.messages[0].content[1].type, 'document')
  assert.equal(seen[1].body.messages[0].content[1].source.media_type, 'application/pdf')

  const gemRes = await models.generate(
    { provider: 'gemini', model: 'gemini-2.5-flash' },
    { messages: [{ role: 'user', content: [{ type: 'text', text: 'read' }, pdfBlock] }] },
  )
  assert.equal(gemRes.text, 'gem-ok')
  assert.equal(seen[2].body.contents[0].parts[1].inlineData.mimeType, 'application/pdf')

  const traceDir = await fs.mkdtemp(path.join(os.tmpdir(), 'cloud-pdf-trace-'))
  const lease = await models.openLease([{ provider: 'opencode-go', model: 'muse-ember-1.1-free' }], { directory: traceDir })
  try {
    const r = await fetch(lease.url + '/call', {
      method: 'POST',
      headers: { authorization: 'Bearer ' + lease.token },
      body: JSON.stringify({
        provider: 'opencode-go',
        model: 'muse-ember-1.1-free',
        prompt: 'transcribe',
        images: [],
        files: [{ name: 'slice.pdf', mediaType: 'application/pdf', data: 'JVBERi0xLjQK' }],
      }),
    })
    assert.equal(r.status, 200)
    assert.equal((await r.json()).text, '{"ok":true}')
    const traceFile = path.join(traceDir, (await fs.readdir(traceDir))[0])
    const traceJson = JSON.parse(await fs.readFile(traceFile, 'utf8'))
    assert.deepEqual(traceJson.files, [{ name: 'slice.pdf', mediaType: 'application/pdf' }])
    assert.equal(traceJson.messages[0].content[1].data, undefined)
  } finally {
    await lease.close()
    await fs.rm(traceDir, { recursive: true, force: true })
  }
})

test('HarnessModels and Python harness_worker forward PDFs and enforce PDF modality validation', async () => {
  const state = {
    catalog: {
      default: { provider: 'dyn', model: 'pdf-model' },
      groups: [{ id: 'dyn', name: 'Dyn', models: [{ id: 'pdf-model', name: 'PDF Model' }, { id: 'img-only', name: 'Img Only' }] }],
    },
    modalities: { 'pdf-model': ['text', 'image', 'pdf'], 'img-only': ['text', 'image'] },
    requests: [],
  }
  const host = {
    sessionController: { modelCatalog: async () => structuredClone(state.catalog) },
    attachments: { admitPromptContent: async content => content },
    llm: {
      resolveModelInfo: async (_p, m) => ({ inputModalities: state.modalities[m] }),
      prepareCall: async cfg => ({
        config: cfg,
        stream: async function* (req) {
          state.requests.push(req)
          yield { type: 'text-delta', text: 'pdf-harness-ok' }
          yield { type: 'finish', reason: { kind: 'stop' } }
        },
      }),
    },
  }
  const service = new HarnessModels(host)
  await assert.rejects(
    service.validate({ provider: 'dyn', model: 'img-only' }, { pdfs: true }),
    /不支持 PDF/,
  )

  const tmpPdf = path.join(os.tmpdir(), `harness-pdf-test-${randomUUID()}.pdf`)
  await fs.writeFile(tmpPdf, '%PDF-1.4\n%test\n')
  const lease = await service.openLease([{ provider: 'dyn', model: 'pdf-model' }])
  try {
    const { stdout } = await exec(PYTHON_BIN, [
      '-c',
      `import harness_worker as w; c=w.get_provider_config('dyn','pdf-model'); print(w.call_api(c,'read pdf',[],pdfs=[${JSON.stringify(tmpPdf)}]))`,
    ], { env: { ...process.env, ...lease.env, PYTHONPATH: RUNTIME } })
    assert.equal(stdout.trim(), 'pdf-harness-ok')
    assert.equal(state.requests[0].messages[0].content[1].type, 'file')
    assert.equal(state.requests[0].messages[0].content[1].mediaType, 'application/pdf')
  } finally {
    await lease.close()
    await fs.rm(tmpPdf, { force: true })
  }
})

test('TaskManager validates PDF capability, persists worker.inputMode, and forwards --input-mode pdf', async () => {
  const root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'pdf-mode-task-')))
  const docFile = path.join(root, 'source.pdf')
  await fs.writeFile(docFile, 'pdf-bytes')
  const fp = hash('pdf-bytes')

  const modelService = {
    catalog: async () => ({
      default: { provider: 'opencode-go', model: 'muse-ember-1.1-free' },
      groups: [{
        id: 'opencode-go',
        name: 'OpenCode Go',
        models: [
          { id: 'muse-ember-1.1-free', name: 'Muse Ember 1.1 Free', inputModalities: ['text', 'image', 'pdf'] },
          { id: 'img-only', name: 'Image Only', inputModalities: ['text', 'image'] },
        ],
      }],
    }),
    validate: async (sel, opts = {}) => {
      if (opts.pdfs && sel.model === 'img-only') {
        throw Object.assign(new Error('所选模型不支持 PDF 输入'), { code: 'UNSUPPORTED_CONTENT' })
      }
      return { inputModalities: sel.model === 'img-only' ? ['text', 'image'] : ['text', 'image', 'pdf'] }
    },
    openLease: async () => ({ env: {}, close: async () => {} }),
  }

  const manager = new TaskManager(root, path.join(root, 'reading'))
  manager.modelService = modelService
  const task = {
    id: randomUUID(),
    name: 'PDF option task',
    kind: 'paper',
    createdAt: new Date().toISOString(),
    input: { type: 'pdf', fingerprint: fp },
    inspection: { verdict: 'SCANNED', pages: 1, fingerprint: fp },
    path: docFile,
    worker: { provider: 'opencode-go', model: 'muse-ember-1.1-free', timeout: 600 },
    profile: { confirmed: true, source_fingerprint: fp, transcription_method: 'vision', language: 'en', book_type: 'no_notes', note_location: 'none', note_numbering: 'per_chapter', layout: 'single' },
    state: 'idle',
    stage: 'prepare',
    stages: { inspect: { state: 'done' }, normalize: { state: 'done' }, images: { state: 'done' }, prepare: { state: 'done' } },
    log: [],
  }
  await manager.save(task)
  try {
    await assert.rejects(
      manager.updateWorker(task.id, 'opencode-go:img-only', { inputMode: 'pdf' }),
      /不支持 PDF/,
    )
    const updated = await manager.updateWorker(task.id, 'opencode-go:muse-ember-1.1-free', { inputMode: 'pdf' })
    assert.equal(updated.worker.inputMode, 'pdf')

    const approved = await manager.confirmPhase(task.id, {
      phase: 'transcription',
      orchestratorModel: 'opencode-go/muse-ember-1.1-free',
      workerId: 'opencode-go:muse-ember-1.1-free',
      inputMode: 'pdf',
      fallbackIds: [],
    })
    assert.equal(approved.phaseApproval.inputMode, 'pdf')
    assert.equal(assertPhaseApproved(approved, 'transcribe'), 'transcription')

    approved.worker.inputMode = 'images'
    assert.throws(() => assertPhaseApproved(approved, 'transcribe'), /转写输入格式已变化/)
    approved.worker.inputMode = 'pdf'

    const pyCalls = []
    manager.docDir = () => path.join(root, 'doc')
    manager.aiDir = () => path.join(root, 'doc', 'ai_convert')
    manager.chapters = async () => [
      { id: '001', start_page: 1, end_page: 1 },
      { id: '002', start_page: 2, end_page: 2 },
      { id: '003', start_page: 3, end_page: 3 },
      { id: '004', start_page: 4, end_page: 4 },
      { id: '005', start_page: 5, end_page: 5 },
    ]
    manager.acceptTranscriptionDelivery = async () => {}
    let activeChapters = 0
    let maxActiveChapters = 0
    manager.py = async (_t, script, args) => {
      pyCalls.push({ script, args })
      if (script.endsWith('bounded_chapter.py')) {
        activeChapters += 1
        maxActiveChapters = Math.max(maxActiveChapters, activeChapters)
        await new Promise(resolve => setTimeout(resolve, 15))
        activeChapters -= 1
      }
      return ''
    }
    await manager.performBody(approved, 'transcribe', {})
    const bounded = pyCalls.find(c => c.script.endsWith('bounded_chapter.py'))
    assert.ok(bounded, 'expected bounded_chapter.py invocation')
    const modeIdx = bounded.args.indexOf('--input-mode')
    assert.ok(modeIdx >= 0 && bounded.args[modeIdx + 1] === 'pdf')
    const concIdx = bounded.args.indexOf('--concurrency')
    assert.equal(bounded.args[concIdx + 1], '3', '4-chapter PDF mode caps per-chapter concurrency to 3 (4x3=12)')
    assert.equal(maxActiveChapters, 4, 'Muse Ember PDF mode should default to 4-chapter concurrency')

    pyCalls.length = 0
    maxActiveChapters = 0
    approved.worker = { provider: 'gemini', model: 'gemini-2.5-flash', timeout: 600, inputMode: 'pdf' }
    await manager.performBody(approved, 'transcribe', {})
    const boundedNonMuse = pyCalls.find(c => c.script.endsWith('bounded_chapter.py'))
    assert.ok(boundedNonMuse, 'expected bounded_chapter.py invocation for non-Muse-Ember')
    assert.equal(boundedNonMuse.args.indexOf('--input-mode'), -1, 'non-Muse-Ember models must stick to single PNG images mode')
    assert.equal(maxActiveChapters, 2, 'non-Muse-Ember models should retain 2-chapter default concurrency')
  } finally {
    await manager.index.close()
    await fs.rm(root, { recursive: true, force: true })
  }
})

test('client.js tracks workerInputMode in confirmation check and payload', async () => {
  const source = await fs.readFile(path.join(ROOT, 'client.js'), 'utf8')
  const compile = (start, end, ctx, name) => {
    vm.runInNewContext(source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))) + `;globalThis.result=${name}`, ctx)
    return ctx.result
  }
  let request = null
  const runCtx = {
    task: { id: 't1', state: 'idle', phaseApproval: { phase: 'transcription', orchestratorModel: 'p/m', workerId: 'p:m', fallbacks: [] } },
    phaseGroups: [{ id: 'transcription', ids: ['transcribe'] }],
    modelKey: 'p/m',
    orchestratorEffort: '',
    workerChoice: 'p:m',
    workerInputMode: 'pdf',
    fallback1: '',
    fallback2: '',
    setMessage() {},
    setTranslationProfile() {},
    setPhaseRequest: v => { request = v },
    act: fn => fn(),
    executeStage: () => assert.fail('must require confirmation when workerInputMode changed'),
  }
  compile('      const run=(stage,options={})=>{', '      const confirmAndRun=', runCtx, 'run')('transcribe')
  assert.equal(request.phase, 'transcription')

  let sent = null
  const confirmCtx = {
    phaseRequest: { taskId: 't1', phase: 'transcription', stage: 'transcribe', options: {} },
    selected: 't1',
    models: [{ key: 'p/m' }],
    modelKey: 'p/m',
    orchestratorEffort: '',
    workerChoice: 'p:m',
    workerInputMode: 'pdf',
    fallback1: '',
    fallback2: '',
    translationProfile: '',
    reviewOrchestratorChoice: '',
    reviewWorkerChoice: 'inherit',
    reviewEffortChoice: '',
    act: fn => fn(),
    api: async (_u, _m, body) => { sent = body; return { id: 't1' } },
    setTask() {},
    setPhaseRequest() {},
    executeStage: async () => {},
  }
  await compile('      const confirmAndRun=', '      const resumeWithAntigravity=', confirmCtx, 'confirmAndRun')()
  assert.equal(sent.inputMode, 'pdf')
})

test('HarnessModels routes opencode-go muse-ember PDF requests via local opencode CLI when host lacks pdf modality', async () => {
  const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), 'opencode-bridge-test-'))
  const fakeBin = path.join(tmpDir, 'fake-opencode')
  await fs.writeFile(
    fakeBin,
    `#!/usr/bin/env node
const fs = require('node:fs');
const args = process.argv.slice(2);
const fIdx = args.indexOf('-f');
const fileExists = fIdx >= 0 && fs.existsSync(args[fIdx + 1]);
const mIdx = args.indexOf('-m');
const modelSpec = mIdx >= 0 ? args[mIdx + 1] : '';
console.log(JSON.stringify({ type: 'text', part: { text: JSON.stringify({ bridged: true, fileExists, modelSpec }) } }));
console.log(JSON.stringify({ type: 'step_finish', part: { reason: 'stop', tokens: { input: 100, output: 20, reasoning: 5 } } }));
`,
    { mode: 0o755 },
  )
  const prevBin = process.env.OPENCODE_BIN
  process.env.OPENCODE_BIN = fakeBin
  const host = {
    sessionController: {
      modelCatalog: async () => ({
        default: { provider: 'opencode-go', model: 'muse-ember-1.1-free' },
        groups: [{
          id: 'opencode-go',
          name: 'OpenCode Go',
          models: [{ id: 'muse-ember-1.1-free', name: 'Muse Ember 1.1 Free' }],
        }],
      }),
    },
    attachments: {
      admitPromptContent: async () => {
        throw new Error('host.attachments should be bypassed for OpenCode CLI PDF bridge')
      },
    },
    llm: {
      // Exact mirror of DSH desktop cordis.patch.yml where opencode-go only declares text + image
      resolveModelInfo: async () => ({ inputModalities: ['text', 'image'] }),
      prepareCall: async () => {
        throw new Error('host.llm.prepareCall should not be invoked for CLI-bridged PDF request')
      },
    },
  }
  const service = new HarnessModels(host)
  const lease = await service.openLease([{ provider: 'opencode-go', model: 'muse-ember-1.1-free' }])
  try {
    const info = await service.validate({ provider: 'opencode-go', model: 'muse-ember-1.1-free' }, { pdfs: true })
    assert.equal(info.pdfViaOpencodeCli, true)
    const resp = await fetch(`${lease.url}/call`, {
      method: 'POST',
      headers: { authorization: `Bearer ${lease.token}`, 'content-type': 'application/json' },
      body: JSON.stringify({
        provider: 'opencode-go',
        model: 'muse-ember-1.1-free',
        prompt: 'transcribe pdf',
        images: [],
        files: [{ name: 'pages_001_002.pdf', mediaType: 'application/pdf', data: Buffer.from('%PDF-1.4\n').toString('base64') }],
      }),
    })
    assert.equal(resp.status, 200)
    const body = await resp.json()
    const parsed = JSON.parse(body.text)
    assert.equal(parsed.bridged, true)
    assert.equal(parsed.fileExists, true)
    assert.equal(parsed.modelSpec, 'opencode-go/muse-ember-1.1-free#low')
  } finally {
    await lease.close()
    if (prevBin === undefined) delete process.env.OPENCODE_BIN
    else process.env.OPENCODE_BIN = prevBin
    await fs.rm(tmpDir, { recursive: true, force: true })
  }
})
