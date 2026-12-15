import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { spawn } from 'node:child_process'

let cachedBin = undefined

export function isOpencodeMuseEmber(selection) {
  return (
    String(selection?.provider ?? '').trim().toLowerCase() === 'opencode-go'
    && /muse-ember/i.test(String(selection?.model ?? ''))
  )
}

export async function resolveOpencodeBin() {
  if (process.env.OPENCODE_BIN) {
    try {
      await fs.access(process.env.OPENCODE_BIN, fs.constants.X_OK)
      return process.env.OPENCODE_BIN
    } catch {
      return null
    }
  }
  if (cachedBin !== undefined) return cachedBin
  const candidates = [
    path.join(os.homedir(), '.opencode', 'bin', 'opencode'),
    '/opt/homebrew/bin/opencode',
    '/usr/local/bin/opencode',
  ]
  for (const candidate of candidates) {
    try {
      await fs.access(candidate, fs.constants.X_OK)
      cachedBin = candidate
      return candidate
    } catch {}
  }
  cachedBin = null
  return null
}

export async function hasOpencodeCli() {
  return Boolean(await resolveOpencodeBin())
}

export function resetOpencodeBinCache() {
  cachedBin = undefined
}

function sanitizeFilename(name, fallback) {
  const base = path.basename(String(name || fallback || 'attachment.pdf'))
    .replace(/[^A-Za-z0-9._-]+/g, '_')
  return base || fallback
}

function extractPromptAndFiles(messages, system) {
  const promptParts = []
  const attachments = []
  if (system && String(system).trim()) {
    promptParts.push(String(system).trim())
  }
  for (const m of messages ?? []) {
    const content = m?.content
    if (typeof content === 'string') {
      if (content.trim()) promptParts.push(content)
      continue
    }
    if (!Array.isArray(content)) continue
    for (const block of content) {
      if (!block || typeof block !== 'object') continue
      if (block.type === 'text' && typeof block.text === 'string' && block.text.trim()) {
        promptParts.push(block.text)
      } else if ((block.type === 'file' || block.type === 'pdf' || block.type === 'image') && block.data) {
        const ext = block.type === 'image' ? 'png' : 'pdf'
        attachments.push({
          name: sanitizeFilename(block.name, `attachment_${attachments.length + 1}.${ext}`),
          data: String(block.data),
        })
      }
    }
  }
  return { prompt: promptParts.join('\n\n'), attachments }
}

export async function runOpencodePdfCall(selection, { messages, system, signal, onDelta, onActivity } = {}) {
  const bin = await resolveOpencodeBin()
  if (!bin) {
    throw Object.assign(new Error('未找到本机 opencode CLI，无法通过 OpenCode Go 透传 PDF'), {
      code: 'UNSUPPORTED_CONTENT',
    })
  }
  if (signal?.aborted) {
    throw Object.assign(new Error('Request aborted by caller'), { code: 'ABORTED' })
  }

  const { prompt, attachments } = extractPromptAndFiles(messages, system)
  const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), 'dsh-opencode-pdf-'))
  try {
    await fs.writeFile(
      path.join(tmpDir, 'opencode.json'),
      JSON.stringify({
        $schema: 'https://opencode.ai/config.json',
        permission: { '*': 'deny' },
      }, null, 2),
      'utf8',
    )
    const fileArgs = []
    for (let i = 0; i < attachments.length; i++) {
      const item = attachments[i]
      const filePath = path.join(tmpDir, `${i + 1}_${item.name}`)
      await fs.writeFile(filePath, Buffer.from(item.data, 'base64'))
      fileArgs.push('-f', filePath)
    }

    const effort = String(selection?.reasoningEffort || 'low').trim().toLowerCase()
    const modelSpec = `${selection.provider}/${selection.model}${effort ? `#${effort}` : ''}`
    const args = ['run', '--format', 'json', '--archived', '-m', modelSpec, ...fileArgs, prompt]

    return await new Promise((resolve, reject) => {
      const child = spawn(bin, args, {
        cwd: tmpDir,
        env: { ...process.env, OPENCODE_DISABLE_CLAUDE_CODE: '1' },
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      let stdoutBuf = ''
      let stderrBuf = ''
      const texts = []
      let usage = null
      let eventError = null
      let settled = false

      const finish = (err, val) => {
        if (settled) return
        settled = true
        signal?.removeEventListener('abort', onAbort)
        if (err) reject(err)
        else resolve(val)
      }

      const onAbort = () => {
        try { child.kill('SIGTERM') } catch {}
        setTimeout(() => { try { child.kill('SIGKILL') } catch {} }, 1500).unref?.()
        finish(Object.assign(new Error('Request aborted by caller'), { code: 'ABORTED' }))
      }
      signal?.addEventListener('abort', onAbort, { once: true })

      const handleLine = rawLine => {
        const line = rawLine.trim()
        if (!line.startsWith('{')) return
        let ev
        try { ev = JSON.parse(line) } catch { return }
        const part = ev?.part && typeof ev.part === 'object' ? ev.part : {}
        if (ev?.type === 'text' && typeof part.text === 'string') {
          texts.push(part.text)
          onDelta?.(part.text)
          if (part.text.trim()) onActivity?.({ kind: 'text' })
        } else if (ev?.type === 'reasoning') {
          onActivity?.({ kind: 'reasoning' })
        } else if (ev?.type === 'step_finish') {
          if (part.tokens && typeof part.tokens === 'object') {
            usage = {
              inputTokens: Number(part.tokens.input || 0),
              outputTokens: Number(part.tokens.output || 0),
              reasoningTokens: Number(part.tokens.reasoning || 0),
            }
          }
        } else if (ev?.type === 'error') {
          eventError = ev?.error?.message || JSON.stringify(ev).slice(0, 400)
        }
      }

      child.stdout.setEncoding('utf8')
      child.stdout.on('data', chunk => {
        stdoutBuf += chunk
        const lines = stdoutBuf.split('\n')
        stdoutBuf = lines.pop() ?? ''
        for (const line of lines) handleLine(line)
      })
      child.stderr.setEncoding('utf8')
      child.stderr.on('data', chunk => {
        if (stderrBuf.length < 4000) stderrBuf += chunk
      })
      child.on('error', err => {
        finish(Object.assign(new Error(`opencode CLI 启动失败: ${err.message}`), { code: 'HARNESS_REQUEST_FAILED' }))
      })
      child.on('close', code => {
        if (stdoutBuf.trim()) handleLine(stdoutBuf)
        if (signal?.aborted) {
          return finish(Object.assign(new Error('Request aborted by caller'), { code: 'ABORTED' }))
        }
        if (eventError) {
          return finish(Object.assign(new Error(`opencode event error: ${eventError}`), { code: 'HARNESS_REQUEST_FAILED' }))
        }
        if (code !== 0) {
          return finish(Object.assign(
            new Error(`opencode exit ${code}: ${stderrBuf.trim().slice(0, 300)}`),
            { code: 'HARNESS_REQUEST_FAILED' },
          ))
        }
        const text = texts.join('').trim()
        if (!text) {
          return finish(Object.assign(new Error('Upstream returned an empty response'), { code: 'EMPTY_RESPONSE' }))
        }
        finish(null, { text, usage, model: `${selection.provider}/${selection.model}` })
      })
    })
  } finally {
    await fs.rm(tmpDir, { recursive: true, force: true }).catch(() => {})
  }
}
