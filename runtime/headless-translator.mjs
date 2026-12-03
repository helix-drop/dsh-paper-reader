#!/usr/bin/env node
/**
 * Cross-platform headless JSONLINE batch translator & glossary runner.
 * Implements the same CLI interface and event/log contracts as LinguaGacha CLI,
 * running purely on Node.js against DSH_MODEL_GATEWAY (/v1/chat/completions).
 */
import fs from 'node:fs/promises'
import path from 'node:path'
import { markdownBlocks } from '../modules/pipeline/markdown.js'
import { extractFinalJsonlinePass } from '../modules/pipeline/harness-models.js'

const VERSION = 'headless-1.0.0'

function parseArgs(argv) {
  const args = {}
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i]
    if (token === '--version') args.version = true
    else if (token === '--cli') args.cli = true
    else if (token.startsWith('--') && i + 1 < argv.length) {
      args[token.slice(2)] = argv[++i]
    } else if (!args.command && !token.startsWith('--')) {
      args.command = token
    }
  }
  return args
}

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n')
}

function estimateTokens(text) {
  const str = String(text ?? '')
  const cjk = (str.match(/[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]/g) ?? []).length
  return Math.max(1, Math.ceil(cjk * 1.4 + (str.length - cjk) * 0.35))
}

function buildBatches(items, { isGlossary, inputTokenLimit }) {
  const batches = []
  let current = []
  let currentTokens = 0
  const maxItemsPerBatch = isGlossary ? 1 : 24
  const tokenCap = Math.max(200, Number(inputTokenLimit) || 800)

  for (let i = 0; i < items.length; i++) {
    const text = items[i]
    const tok = estimateTokens(text)
    if (current.length > 0 && (current.length >= maxItemsPerBatch || currentTokens + tok > tokenCap)) {
      batches.push(current)
      current = []
      currentTokens = 0
    }
    current.push({ index: i, text })
    currentTokens += tok
  }
  if (current.length) batches.push(current)
  return batches
}

function parseJsonlineMap(text, expectedIds) {
  const extracted = extractFinalJsonlinePass(text, expectedIds)
  const out = new Map()
  for (const rawLine of String(extracted.text ?? '').split(/\r?\n/)) {
    const trimmed = rawLine.trim()
    if (!trimmed || trimmed.startsWith('```')) continue
    try {
      const obj = JSON.parse(trimmed)
      if (obj && typeof obj === 'object' && !Array.isArray(obj) && Number.isSafeInteger(obj.id) && typeof obj.text === 'string') {
        out.set(obj.id, obj.text)
      }
    } catch {}
  }
  return out
}

function matchingGlossaryLines(glossaryEntries, batchText) {
  if (!Array.isArray(glossaryEntries) || !glossaryEntries.length) return []
  const lower = String(batchText ?? '').toLowerCase()
  const matched = []
  for (const entry of glossaryEntries) {
    const src = String(entry?.src ?? '').trim()
    const dst = String(entry?.dst ?? '').trim()
    if (!src || !dst) continue
    if (lower.includes(src.toLowerCase())) {
      matched.push(`- ${src} => ${dst}${entry.info ? ` (${entry.info})` : ''}`)
      if (matched.length >= 60) break
    }
  }
  return matched
}

async function appendRequestLog(logDir, record) {
  if (!logDir) return
  await fs.mkdir(logDir, { recursive: true })
  const d = new Date()
  const stamp = `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, '0')}${String(d.getUTCDate()).padStart(2, '0')}`
  const file = path.join(logDir, `app.${stamp}.jsonl`)
  const line = JSON.stringify({
    level: 'info',
    source: 'engine-worker',
    created_at: new Date().toISOString(),
    content: record,
  })
  await fs.appendFile(file, line + '\n', { mode: 0o600 })
}

async function callBatch({
  gateway,
  token,
  model,
  systemPrompt,
  batch,
  glossaryEntries,
  sourceLang,
  targetLang,
  isGlossary,
  signal,
}) {
  const expectedIds = batch.map((_, idx) => idx)
  const jsonlBody = batch.map((item, idx) => JSON.stringify({ id: idx, text: item.text })).join('\n')
  const joinedText = batch.map(item => item.text).join('\n')
  const matchedTerms = isGlossary ? [] : matchingGlossaryLines(glossaryEntries, joinedText)

  const resolvedSystem = String(systemPrompt ?? '')
    .replace(/\{source_language\}/gi, sourceLang)
    .replace(/\{target_language\}/gi, targetLang)

  const userParts = []
  if (matchedTerms.length) {
    userParts.push('Relevant glossary entries (use these target translations consistently):\n' + matchedTerms.join('\n'))
  }
  userParts.push(
    'Process every JSONLINE item below and return ONLY valid JSONLINE lines with the exact same integer "id" and string "text". Do not add commentary or code fences around the JSONLINE lines.\n'
    + '```jsonline\n' + jsonlBody + '\n```',
  )

  const startedAt = new Date().toISOString()
  const res = await fetch(`${gateway}/v1/chat/completions`, {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      model,
      stream: false,
      messages: [
        ...(resolvedSystem.trim() ? [{ role: 'system', content: resolvedSystem }] : []),
        { role: 'user', content: userParts.join('\n\n') },
      ],
    }),
    signal,
  })

  if (!res.ok) {
    const errText = await res.text().catch(() => '')
    throw new Error(`Model gateway error (${res.status}): ${errText.slice(0, 400)}`)
  }
  const data = await res.json()
  const content = data?.choices?.[0]?.message?.content ?? ''
  const parsedMap = parseJsonlineMap(content, expectedIds)
  const endedAt = new Date().toISOString()

  const pairs = []
  const outputs = new Map()
  let missingCount = 0
  for (let idx = 0; idx < batch.length; idx++) {
    const item = batch[idx]
    const dst = parsedMap.get(idx)
    if (typeof dst === 'string' && dst.trim()) {
      outputs.set(item.index, dst)
      pairs.push({ src: item.text, dst })
    } else {
      missingCount++
      pairs.push({ src: item.text, dst: '' })
    }
  }
  return {
    startedAt,
    endedAt,
    pairs,
    outputs,
    missingCount,
  }
}

function isQuotaErrorMessage(msg) {
  const s = String(msg ?? '')
  return /GoUsageLimitError|usage\s+limit|quota\s+will\s+reset|\bquota\b.*(?:limit|exceeded|reached|exhausted)/i.test(s)
    || (/\(429\)/.test(s) && /limit|quota|reset/i.test(s))
}

function extractQuotaHint(msg) {
  const clean = String(msg ?? '').replace(/\\"/g, '"').replace(/\\n/g, ' ')
  const inner = [...clean.matchAll(/"message"\s*:\s*"([^"{}]+)"/g)]
    .map(m => m[1].trim())
    .find(s => /usage\s+limit|\bquota\b|reset/i.test(s))
  if (inner) return inner.replace(/[.\s]+$/, '').slice(0, 220)
  const direct = clean.match(/(?:OpenCode Go usage limit|Your quota will reset)[^"{}\\]*/i)?.[0]?.trim()
  if (direct) return direct.slice(0, 220)
  return clean.slice(0, 200) || '供应商返回额度上限'
}

const QUOTA_BREAKER_THRESHOLD = 3

async function main() {
  const args = parseArgs(process.argv.slice(2))
  if (args.version) {
    process.stdout.write(VERSION + '\n')
    return
  }

  const inputFile = args.input
  const outputDir = args['output-dir']
  const promptFile = args.prompt
  const glossaryFile = args.glossary
  const sourceLang = args['source-language'] || 'AUTO'
  const targetLang = args['target-language'] || 'ZH'

  if (!inputFile || !outputDir) {
    throw new Error('Missing --input or --output-dir')
  }

  const gateway = String(process.env.DSH_MODEL_GATEWAY || '').replace(/\/+$/, '')
  const token = String(process.env.DSH_MODEL_TOKEN || '')
  const model = String(process.env.DSH_TRANSLATION_MODEL || '')
  const concurrency = Math.max(1, Math.min(16, Number(process.env.DSH_TRANSLATION_CONCURRENCY || 16) || 16))
  const inputTokenLimit = Math.max(200, Number(process.env.DSH_TRANSLATION_INPUT_TOKENS || 800) || 800)
  const logDir = process.env.DSH_TRANSLATION_LOG_DIR || ''

  if (!gateway || !token || !model) {
    throw new Error('Missing DSH_MODEL_GATEWAY / DSH_MODEL_TOKEN / DSH_TRANSLATION_MODEL')
  }

  const systemPrompt = promptFile ? await fs.readFile(promptFile, 'utf8') : ''
  let glossaryEntries = []
  if (glossaryFile) {
    try {
      const parsed = JSON.parse(await fs.readFile(glossaryFile, 'utf8'))
      if (Array.isArray(parsed)) glossaryEntries = parsed
    } catch {}
  }

  const rawInput = await fs.readFile(inputFile, 'utf8')
  const isGlossary = inputFile.endsWith('.txt')
  const items = isGlossary
    ? rawInput.split(/\r?\n/).map(l => l.trim()).filter(Boolean)
    : markdownBlocks(rawInput).map(b => b.text)

  const total = items.length
  const batches = buildBatches(items, { isGlossary, inputTokenLimit })
  const results = new Array(total).fill(null)

  const controller = new AbortController()
  const onStop = () => controller.abort()
  process.on('SIGTERM', onStop)
  process.on('SIGINT', onStop)

  let completed = 0
  let failed = 0
  let cursor = 0
  let consecutiveQuotaErrors = 0
  let quotaAborted = null

  emit({ type: 'started', engine: 'headless', version: VERSION, total })
  emit({ type: 'progress', stats: { total, completed: 0, failed: 0, skipped: 0, pending: total } })

  const worker = async () => {
    while (cursor < batches.length && !controller.signal.aborted) {
      const batch = batches[cursor++]
      if (!batch) break
      try {
        const res = await callBatch({
          gateway,
          token,
          model,
          systemPrompt,
          batch,
          glossaryEntries,
          sourceLang,
          targetLang,
          isGlossary,
          signal: controller.signal,
        })
        consecutiveQuotaErrors = 0
        for (const [idx, text] of res.outputs.entries()) {
          results[idx] = text
        }
        completed += res.outputs.size
        failed += res.missingCount
        await appendRequestLog(logDir, {
          kind: 'translation_result',
          started_at: res.startedAt,
          ended_at: res.endedAt,
          model,
          pairs: res.pairs,
        })
      } catch (err) {
        if (controller.signal.aborted) break
        const errMsg = String(err?.message ?? err)
        failed += batch.length
        if (isQuotaErrorMessage(errMsg)) {
          consecutiveQuotaErrors += 1
          const resetHint = extractQuotaHint(errMsg)
          emit({ type: 'error', code: 'QUOTA_EXHAUSTED', resetHint, message: errMsg })
          if (consecutiveQuotaErrors >= QUOTA_BREAKER_THRESHOLD && !quotaAborted) {
            quotaAborted = { resetHint, count: consecutiveQuotaErrors }
            controller.abort()
            break
          }
        } else {
          consecutiveQuotaErrors = 0
          emit({ type: 'error', message: errMsg })
        }
      }
      const pending = Math.max(0, total - completed - failed)
      emit({
        type: 'progress',
        stats: { total, completed, failed, skipped: 0, pending },
      })
    }
  }

  await Promise.all(Array.from({ length: Math.min(concurrency, Math.max(1, batches.length)) }, worker))

  if (quotaAborted) {
    emit({
      type: 'finished',
      status: 'quota_exhausted',
      resetHint: quotaAborted.resetHint,
      stats: { total, completed, failed, skipped: 0, pending: Math.max(0, total - completed - failed) },
    })
    process.exitCode = 1
    return
  }

  if (controller.signal.aborted) {
    emit({ type: 'finished', status: 'stopped', stats: { total, completed, failed, skipped: 0, pending: Math.max(0, total - completed - failed) } })
    process.exitCode = 1
    return
  }

  await fs.mkdir(outputDir, { recursive: true })
  const outFile = path.join(outputDir, path.basename(inputFile))
  const finalLines = results.map((val, i) => (typeof val === 'string' && val.trim() ? val : items[i]))
  const joined = isGlossary
    ? finalLines.join('\n') + '\n'
    : finalLines.join('\n\n') + '\n'
  await fs.writeFile(outFile, joined, { mode: 0o600 })

  const status = failed === 0 && completed === total ? 'done' : 'failed'
  emit({
    type: 'finished',
    status,
    stats: { total, completed, failed, skipped: 0, pending: Math.max(0, total - completed - failed) },
  })
  if (status !== 'done') process.exitCode = 1
}

main().catch(err => {
  emit({ type: 'error', message: String(err?.message ?? err) })
  emit({ type: 'finished', status: 'failed' })
  process.exitCode = 1
})
