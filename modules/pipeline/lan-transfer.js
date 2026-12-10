import http from 'node:http'
import fs from 'node:fs/promises'
import { createReadStream } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { randomInt } from 'node:crypto'
import { taskSourcePdf } from './source-map.js'
import { streamFileSha256 } from './hygiene.js'
import { readCloudSyncConfig, cloudFetch } from './sync.js'

const DEFAULT_LAN_PORT = 4185
const IDLE_TTL_MS = 2 * 60 * 60 * 1000
const sourceShaCache = new Map()

export async function cachedFileSha256(filePath, size, mtimeMs) {
  const key = `${filePath}:${size}:${mtimeMs}`
  const hit = sourceShaCache.get(key)
  if (hit) return hit
  const digest = await streamFileSha256(filePath)
  if (sourceShaCache.size > 200) sourceShaCache.clear()
  sourceShaCache.set(key, digest)
  return digest
}

export function detectLanIpv4s() {
  const ifaces = os.networkInterfaces()
  const primary = []
  const secondary = []
  for (const [name, list] of Object.entries(ifaces)) {
    for (const info of list || []) {
      if (info.family !== 'IPv4' || info.internal) continue
      const ip = info.address
      if (/^(198\.1[89]\.|169\.254\.)/.test(ip)) continue
      if (/^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/.test(ip) && !/^utun|^tailscale/i.test(name)) {
        primary.push(ip)
      } else {
        secondary.push(ip)
      }
    }
  }
  return [...primary, ...secondary]
}

function setLanCors(res) {
  res.setHeader('access-control-allow-origin', '*')
  res.setHeader('access-control-allow-headers', 'authorization, content-type, range, x-lan-pin, x-dsh-vault')
  res.setHeader('access-control-expose-headers', 'content-range, accept-ranges, content-length')
  res.setHeader('access-control-allow-methods', 'GET, OPTIONS')
  res.setHeader('access-control-max-age', '86400')
}

function sendLanJson(res, status, data) {
  setLanCors(res)
  const raw = Buffer.from(JSON.stringify(data), 'utf8')
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': String(raw.length),
    'cache-control': 'no-store',
  })
  res.end(raw)
}

export class LanTransferServer {
  constructor(manager, options = {}) {
    this.manager = manager
    this.preferredPort = Number(options.port || DEFAULT_LAN_PORT)
    this.idleTtlMs = Number(options.idleTtlMs || IDLE_TTL_MS)
    this.server = null
    this.port = null
    this.pin = ''
    this.startedAt = null
    this.expiresAt = null
    this.idleTimer = null
    this.activeTransfers = 0
    this.totalBytesSent = 0
    this.cloudPublished = false
  }

  async _publishBeacon(active) {
    try {
      const cfg = await readCloudSyncConfig(this.manager.root, this.manager.index ?? null)
      if (!cfg?.cloudUrl || !cfg?.token) {
        this.cloudPublished = false
        return false
      }
      const ips = active ? detectLanIpv4s() : []
      const urls = active && this.port ? ips.map(ip => `http://${ip}:${this.port}`) : []
      await cloudFetch(this.manager.fetch ?? fetch, cfg.cloudUrl, cfg.token, '/api/paper-reader/sync/lan-beacon', {
        method: 'POST',
        headers: { 'content-type': 'application/json; charset=utf-8' },
        vaultName: cfg.vaultName || '',
        timeoutMs: 8000,
        body: JSON.stringify(
          active && urls.length
            ? {
                active: true,
                urls,
                port: this.port,
                deviceName: cfg.deviceName || 'PC DSH 主机',
                expiresAt: this.expiresAt ? new Date(this.expiresAt).toISOString() : null,
              }
            : { active: false },
        ),
      })
      this.cloudPublished = Boolean(active && urls.length)
      return this.cloudPublished
    } catch {
      this.cloudPublished = false
      return false
    }
  }

  _bumpIdle() {
    if (!this.server) return
    this.expiresAt = Date.now() + this.idleTtlMs
    if (this.idleTimer) clearTimeout(this.idleTimer)
    this.idleTimer = setTimeout(() => {
      void this.stop()
    }, this.idleTtlMs)
    this.idleTimer.unref?.()
  }

  _checkPin(req, url) {
    if (!this.pin) return true
    const got = String(req.headers['x-lan-pin'] ?? url.searchParams.get('pin') ?? '').trim()
    return got === this.pin
  }

  async _handleRequest(req, res) {
    setLanCors(res)
    if (req.method === 'OPTIONS') {
      res.writeHead(204)
      res.end()
      return
    }
    if (req.method !== 'GET') {
      return sendLanJson(res, 405, { error: 'method-not-allowed' })
    }
    const url = new URL(req.url, 'http://localhost')
    if (!this._checkPin(req, url)) {
      return sendLanJson(res, 401, { error: '局域网快传码错误' })
    }
    this._bumpIdle()

    if (url.pathname === '/api/paper-reader/lan/ping' || url.pathname === '/healthz') {
      const lib = await this.manager.library().catch(() => [])
      return sendLanJson(res, 200, {
        ok: true,
        service: 'dsh-lan-transfer',
        books: lib.length,
      })
    }

    const srcMatch = url.pathname.match(/^\/api\/paper-reader\/pipeline\/tasks\/([^/]+)\/source$/)
    if (srcMatch) {
      const taskId = decodeURIComponent(srcMatch[1])
      const t = await this.manager.get(taskId)
      const source = await taskSourcePdf(this.manager, t)
      if (!source) return sendLanJson(res, 404, { error: '此任务没有源PDF' })
      const st = await fs.stat(source).catch(() => null)
      if (!st?.isFile()) return sendLanJson(res, 404, { error: '原 PDF 文件不存在' })
      const total = st.size
      const range = String(req.headers.range ?? '')
      let start = 0
      let end = total - 1
      let status = 200
      if (range.startsWith('bytes=')) {
        const [rawStart, rawEnd] = range.slice(6).split('-')
        start = rawStart ? Number(rawStart) : Math.max(0, total - Number(rawEnd || 0))
        end = rawStart && rawEnd ? Math.min(total - 1, Number(rawEnd)) : total - 1
        if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end < start || start >= total) {
          res.writeHead(416, { 'content-range': `bytes */${total}` })
          res.end()
          return
        }
        status = 206
      }
      const len = end - start + 1
      res.writeHead(status, {
        'content-type': 'application/pdf',
        'accept-ranges': 'bytes',
        ...(status === 206 ? { 'content-range': `bytes ${start}-${end}/${total}` } : {}),
        'content-length': String(len),
        'x-content-type-options': 'nosniff',
        'cache-control': 'no-store',
      })
      this.activeTransfers++
      const stream = createReadStream(source, { start, end, highWaterMark: 256 * 1024 })
      stream.on('data', chunk => { this.totalBytesSent += chunk.length })
      const finish = () => {
        this.activeTransfers = Math.max(0, this.activeTransfers - 1)
        this._bumpIdle()
      }
      stream.once('end', finish)
      stream.once('error', () => { finish(); res.destroy() })
      res.once('close', () => { if (!stream.destroyed) stream.destroy() })
      stream.pipe(res)
      return
    }

    return sendLanJson(res, 404, { error: 'not-found' })
  }

  async start(options = {}) {
    if (this.server) {
      if (options.refreshPin) this.pin = String(randomInt(100000, 1000000))
      this._bumpIdle()
      await this._publishBeacon(true)
      return this.status()
    }
    this.pin = String(options.pin ?? '').trim() || String(randomInt(100000, 1000000))
    const server = http.createServer((req, res) => {
      void this._handleRequest(req, res).catch(err => {
        if (!res.headersSent) sendLanJson(res, 500, { error: String(err?.message ?? err) })
      })
    })
    server.requestTimeout = 0

    const portsToTry = options.port !== undefined
      ? [Number(options.port)]
      : [this.preferredPort, this.preferredPort + 1, this.preferredPort + 2, 0]
    let boundPort = null
    let lastErr = null
    for (const p of portsToTry) {
      try {
        boundPort = await new Promise((resolve, reject) => {
          const onErr = err => { server.off('listening', onListen); reject(err) }
          const onListen = () => { server.off('error', onErr); resolve(server.address().port) }
          server.once('error', onErr)
          server.once('listening', onListen)
          server.listen(p, '0.0.0.0')
        })
        break
      } catch (err) {
        lastErr = err
      }
    }
    if (boundPort === null) throw lastErr || new Error('无法启动局域网快传服务')
    this.server = server
    this.port = boundPort
    this.startedAt = new Date().toISOString()
    this.totalBytesSent = 0
    this._bumpIdle()
    await this._publishBeacon(true)
    return this.status()
  }

  async stop() {
    if (this.idleTimer) {
      clearTimeout(this.idleTimer)
      this.idleTimer = null
    }
    const srv = this.server
    this.server = null
    this.port = null
    this.expiresAt = null
    if (srv) {
      await new Promise(resolve => srv.close(() => resolve()))
    }
    await this._publishBeacon(false)
    return this.status()
  }

  status() {
    const running = Boolean(this.server && this.port)
    const ips = running ? detectLanIpv4s() : []
    const urls = running ? ips.map(ip => `http://${ip}:${this.port}`) : []
    const url = urls[0] || (running ? `http://127.0.0.1:${this.port}` : '')
    return {
      running,
      port: this.port,
      url,
      urls,
      pin: running ? this.pin : '',
      quickUri: running && url ? `${url}?pin=${this.pin}` : '',
      cloudPublished: running ? this.cloudPublished : false,
      startedAt: this.startedAt,
      expiresAt: this.expiresAt ? new Date(this.expiresAt).toISOString() : null,
      activeTransfers: this.activeTransfers,
      totalBytesSent: this.totalBytesSent,
    }
  }
}

export function lanTransferRoutes(manager, sendFn, payloadFn) {
  if (!manager._lanTransfer) {
    manager._lanTransfer = new LanTransferServer(manager)
  }
  const lan = manager._lanTransfer
  return [
    {
      method: 'GET',
      pattern: /^\/pipeline\/lan-transfer\/status$/,
      handler: async (_req, res) => sendFn(res, lan.status()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/lan-transfer\/toggle$/,
      handler: async (req, res) => {
        const body = await payloadFn(req).catch(() => ({}))
        const enable = body.enabled !== undefined ? Boolean(body.enabled) : !lan.server
        const st = enable ? await lan.start({ refreshPin: body.refreshPin === true }) : await lan.stop()
        return sendFn(res, st)
      },
    },
  ]
}
