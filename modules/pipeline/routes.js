import fs from 'node:fs/promises'
import { createReadStream } from 'node:fs'
import path from 'node:path'
import { profileReadiness } from './profile-analysis.js'
import { deliveryState } from './task-list.js'
import { transcriptionProgress } from './progress.js'
import { reviewFeedback } from './review-feedback.js'
import { reviewMonitorHtml } from './review-monitor.js'
import { exportBookmarks } from './bookmarks.js'
import { resolveWorkspaceAsset } from '../../shared/workspace.js'
import { taskSourcePdf, loadSourceMap } from './source-map.js'
import { renderPdfPage } from './pdf-location.js'
import { taskCoverFile, COVER_ASSET_REF } from './cover.js'
import {
  cloudAuthStatus,
  bindCloudVault,
  generateCloudPairingCode,
  revokeCloudDevice,
  setCloudPairingEnabled,
  readCloudRecoveryRecord,
} from './sync.js'
import {
  cloudPipelineStatus,
  saveCloudPipelineConfig,
  testCloudPipelineProvider,
  setTaskExecutionTarget,
  dispatchTaskToCloud,
  syncCloudTaskStatus,
  stopCloudTask,
  pullCloudTaskResult,
  fetchCloudTaskEvents,
  fetchCloudTaskTrace,
  proxyCloudTaskStream,
} from './cloud-pipeline-client.js'
import { streamFileSha256 } from './hygiene.js'
import { cachedFileSha256, lanTransferRoutes } from './lan-transfer.js'
import { hash } from './markdown.js'
import { TaskManager, STAGES } from './tasks.js'
import { openLinguaGacha, adapterStatus, startSubscriptionAdapter } from './linguagacha.js'
import {
  zoteroStatus,
  saveZoteroSettings,
  saveZoteroWebConfig,
  listZoteroCollections,
  listZoteroItems,
  importZoteroAttachment,
  syncTaskToZotero,
  linkTaskToZotero,
  syncPendingZoteroTasks,
} from './zotero.js'

const MAX_JSON_BODY_BYTES = 1024 * 1024
const MAX_TRANSLATION_UPLOAD_BYTES = 20 * 1024 * 1024
const MAX_SOURCE_UPLOAD_BYTES = 100 * 1024 * 1024

async function body(req, limit = MAX_JSON_BODY_BYTES) {
  const chunks = []
  let total = 0
  for await (const chunk of req) {
    total += chunk.length
    if (total > limit) throw new Error('请求内容过大')
    chunks.push(Buffer.from(chunk))
  }
  return Buffer.concat(chunks)
}

async function payload(req) {
  try {
    return JSON.parse((await body(req)).toString('utf8'))
  } catch {
    throw new Error('任务请求格式无效')
  }
}

async function optionalPayload(req) {
  const raw = (await body(req)).toString('utf8').trim()
  if (!raw) return {}
  try {
    return JSON.parse(raw)
  } catch {
    throw new Error('任务请求格式无效')
  }
}

function send(res, value) {
  if (value?.id && value?.stages) {
    value = {
      ...value,
      deliveryState: deliveryState(value),
      profileReadiness: profileReadiness(value),
    }
  }
  res.writeHead(200, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  })
  res.end(JSON.stringify(value))
}

function assetMimeType(filePath) {
  if (/\.png$/i.test(filePath)) return 'image/png'
  if (/\.gif$/i.test(filePath)) return 'image/gif'
  if (/\.webp$/i.test(filePath)) return 'image/webp'
  return 'image/jpeg'
}

export function taskRoutes(manager, registerSession) {
  return [
    ...lanTransferRoutes(manager, send, payload),
    // --- Legacy import, catalog & folders ---
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/adopt$/,
      handler: async (_req, res, _url, m) => send(res, await manager.adoptLegacy(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/legacy-import$/,
      handler: async (_req, res) => send(res, await manager.importLegacy()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/detect-source$/,
      handler: async (req, res) => send(res, await manager.detectSource((await payload(req)).sourceId)),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/folders$/,
      handler: async (_req, res) => send(res, {
        folders: await manager.folders(),
        meta: await manager.itemMeta(),
      }),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/folders$/,
      handler: async (req, res) => {
        const { id, name } = await payload(req)
        const out = await manager.saveFolder(id, name)
        manager.scheduleBackgroundSync?.(4000, 'folders')
        send(res, out)
      },
    },
    {
      method: 'DELETE',
      pattern: /^\/pipeline\/folders\/([^/]+)$/,
      handler: async (_req, res, _url, m) => {
        const out = await manager.deleteFolder(m[1])
        manager.scheduleBackgroundSync?.(4000, 'folders')
        send(res, out)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/items\/([^/]+)\/meta$/,
      handler: async (req, res, _url, m) => {
        const out = await manager.setItemMeta(m[1], await payload(req))
        manager.scheduleBackgroundSync?.(4000, 'item-meta')
        send(res, out)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/library$/,
      handler: async (_req, res) => send(res, {
        documents: await manager.library(),
        folders: await manager.folders(),
        meta: await manager.itemMeta(),
      }),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/search$/,
      handler: async (_req, res, url) => send(res, await manager.searchLibrary({
        q: url.searchParams.get('q') ?? '',
        taskId: url.searchParams.get('taskId') ?? '',
        view: url.searchParams.get('view') ?? 'all',
        includeHidden: url.searchParams.get('includeHidden') === '1',
        limitBooks: Number(url.searchParams.get('limitBooks') ?? 30) || 30,
        maxMatchesPerBook: Number(url.searchParams.get('maxMatches') ?? 6) || 6,
      })),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/catalog$/,
      handler: async (_req, res) => send(res, {
        sources: await manager.catalog(),
        stages: STAGES,
        modelCatalog: await manager.modelCatalog(),
      }),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/upload$/,
      handler: async (req, res, url) => send(
        res,
        await manager.upload(url.searchParams.get('name'), await body(req, MAX_SOURCE_UPLOAD_BYTES)),
      ),
    },

    // --- Bookmarks & highlights ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/bookmarks$/,
      handler: async (_req, res, url) => send(res, {
        bookmarks: await manager.bookmarks({
          documentId: url.searchParams.get('documentId') ?? '',
          q: url.searchParams.get('q') ?? '',
        }),
      }),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/highlights$/,
      handler: async (_req, res, url) => send(res, {
        marks: await manager.readingMarks({
          kind: url.searchParams.get('kind') ?? 'task',
          id: url.searchParams.get('id') ?? '',
        }),
      }),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/bookmarks$/,
      handler: async (req, res) => {
        const out = await manager.saveSelectionBookmark(await payload(req))
        manager.scheduleBackgroundSync?.(4000, 'bookmarks')
        send(res, out)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/bookmarks\/export$/,
      handler: async (_req, res, url) => {
        const format = url.searchParams.get('format') === 'markdown' ? 'markdown' : 'json'
        const marks = await manager.bookmarks({
          documentId: url.searchParams.get('documentId') ?? '',
          q: url.searchParams.get('q') ?? '',
        })
        res.writeHead(200, {
          'content-type': format === 'json' ? 'application/json; charset=utf-8' : 'text/markdown; charset=utf-8',
          'content-disposition': `attachment; filename="bookmarks.${format === 'json' ? 'json' : 'md'}"`,
        })
        res.end(exportBookmarks(marks, format))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/bookmarks$/,
      handler: async (req, res, _url, m) => send(res, await manager.bookmark(m[1], await payload(req))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/progress$/,
      handler: async (_req, res, url) => send(
        res,
        await manager.getReadingProgress(url.searchParams.get('documentId') ?? ''),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/progress$/,
      handler: async (req, res) => send(res, await manager.saveReadingProgress(await payload(req))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/sync\/status$/,
      handler: async (_req, res) => send(res, await manager.cloudSyncStatus()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/config$/,
      handler: async (req, res) => send(res, await manager.saveCloudSync(await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/now$/,
      handler: async (req, res) => {
        const args = await payload(req).catch(() => ({}))
        if (args?.background === true) {
          return send(res, await manager.triggerBackgroundSync(args))
        }
        return send(res, await manager.syncCloud(args))
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/sync\/auth\/status$/,
      handler: async (_req, res) => send(res, await cloudAuthStatus(manager.root, { index: manager.index, fetch: manager.fetch })),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/sync\/recovery-key$/,
      handler: async (_req, res) => send(res, await readCloudRecoveryRecord(manager.root, manager.index)),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/auth\/bind-vault$/,
      handler: async (req, res) => {
        const b = await payload(req)
        send(res, await bindCloudVault(manager.root, b.vaultName, { force: b.force === true, index: manager.index, fetch: manager.fetch }))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/auth\/pair-code$/,
      handler: async (req, res) => {
        const b = await payload(req).catch(() => ({}))
        send(res, await generateCloudPairingCode(manager.root, { deviceHint: b.deviceHint, index: manager.index, fetch: manager.fetch }))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/auth\/revoke-device$/,
      handler: async (req, res) => {
        const b = await payload(req)
        send(res, await revokeCloudDevice(manager.root, b.deviceId, { index: manager.index, fetch: manager.fetch }))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/sync\/auth\/pairing-toggle$/,
      handler: async (req, res) => {
        const b = await payload(req)
        send(res, await setCloudPairingEnabled(manager.root, b.enabled, { index: manager.index, fetch: manager.fetch }))
      },
    },

    // --- Zotero bridge (read via local API + BBT, write via Web API v3) ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/zotero\/status$/,
      handler: async (_req, res, url) => send(res, await zoteroStatus(manager, {
        verifyWeb: url.searchParams.get('verifyWeb') !== '0',
      })),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/zotero\/config$/,
      handler: async (req, res) => {
        const b = await payload(req)
        let webResult = null
        if (typeof b.apiKey === 'string' && b.apiKey.trim()) {
          webResult = await saveZoteroWebConfig(manager, {
            apiKey: b.apiKey,
            userId: b.userId ?? '',
          })
        }
        const settingsPatch = {}
        for (const k of ['autoSync', 'tagProcessing', 'tagTranscribed', 'tagTranslated', 'writeExtraPointer']) {
          if (b[k] !== undefined) settingsPatch[k] = b[k]
        }
        const settings = Object.keys(settingsPatch).length
          ? await saveZoteroSettings(manager.root, settingsPatch)
          : undefined
        const status = await zoteroStatus(manager)
        send(res, { ...status, ...(webResult ? { webSaved: webResult } : {}), ...(settings ? { settings } : {}) })
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/zotero\/collections$/,
      handler: async (_req, res) => send(res, { collections: await listZoteroCollections(manager) }),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/zotero\/items$/,
      handler: async (_req, res, url) => send(res, await listZoteroItems(manager, {
        collection: url.searchParams.get('collection') ?? '',
        q: url.searchParams.get('q') ?? '',
        limit: url.searchParams.get('limit') ?? '40',
        onlyPdf: url.searchParams.get('onlyPdf') ?? '1',
      })),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/zotero\/import$/,
      handler: async (req, res) => send(res, await importZoteroAttachment(manager, await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/zotero\/sync-pending$/,
      handler: async (_req, res) => send(res, await syncPendingZoteroTasks(manager)),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/zotero\/tasks\/([^/]+)\/sync$/,
      handler: async (_req, res, _url, m) => send(
        res,
        await syncTaskToZotero(manager, m[1], { silent: false, force: true }),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/zotero\/tasks\/([^/]+)\/link$/,
      handler: async (req, res, _url, m) => send(
        res,
        await linkTaskToZotero(manager, m[1], await payload(req)),
      ),
    },

    // --- Cloud pipeline execution (optional remote server worker) ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/cloud-execution\/status$/,
      handler: async (_req, res) => send(res, await cloudPipelineStatus(manager)),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/cloud-execution\/config$/,
      handler: async (req, res) => send(res, await saveCloudPipelineConfig(manager, await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/cloud-execution\/test-provider$/,
      handler: async (req, res) => send(res, await testCloudPipelineProvider(manager, await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/execution-target$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req)
        send(res, await setTaskExecutionTarget(manager, m[1], b.executionTarget ?? b.target))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/dispatch$/,
      handler: async (req, res, _url, m) => send(res, await dispatchTaskToCloud(manager, m[1], await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/sync$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req).catch(() => ({}))
        send(res, await syncCloudTaskStatus(manager, m[1], { autoPull: b.autoPull !== false }))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/stop$/,
      handler: async (_req, res, _url, m) => send(res, await stopCloudTask(manager, m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/pull$/,
      handler: async (req, res, _url, m) => send(res, await pullCloudTaskResult(manager, m[1], await optionalPayload(req))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/events$/,
      handler: async (_req, res, url, m) => send(
        res,
        await fetchCloudTaskEvents(manager, m[1], {
          cursor: url.searchParams.has('cursor') ? url.searchParams.get('cursor') : null,
          role: url.searchParams.get('role') ?? '',
        }),
      ),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/stream$/,
      handler: async (req, res, url, m) => proxyCloudTaskStream(
        manager,
        m[1],
        req,
        res,
        { cursor: url.searchParams.has('cursor') ? url.searchParams.get('cursor') : null },
      ),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cloud\/traces\/([^/]+)$/,
      handler: async (_req, res, _url, m) => send(
        res,
        await fetchCloudTaskTrace(manager, m[1], decodeURIComponent(m[2])),
      ),
    },

    // --- Models, adapters & LinguaGacha service ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/subscription-adapter$/,
      handler: async (_req, res) => send(res, await adapterStatus()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/subscription-adapter$/,
      handler: async (req, res) => send(
        res,
        await startSubscriptionAdapter(manager.root, (await payload(req)).kind),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/translation-model$/,
      handler: async (req, res) => send(
        res,
        await manager.selectTranslationModel((await payload(req)).profile),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/translation-concurrency$/,
      handler: async (req, res) => send(
        res,
        await manager.translationConcurrency((await payload(req)).concurrency),
      ),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/translation-service$/,
      handler: async (_req, res) => send(res, await manager.cliStatus()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/translation-service\/open$/,
      handler: async (_req, res) => send(res, openLinguaGacha()),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/models$/,
      handler: async (_req, res) => send(res, await manager.modelCatalog()),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/preferences$/,
      handler: async (_req, res) => send(res, await manager.modelPreferences()),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/preferences$/,
      handler: async (req, res) => send(res, await manager.saveModelPreferences(await payload(req))),
    },

    // --- Task CRUD, sessions & execution ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks$/,
      handler: async (_req, res, url) => send(res, {
        ...(await manager.listPage({
          q: url.searchParams.get('q') ?? '',
          offset: url.searchParams.get('offset'),
          limit: url.searchParams.get('limit'),
          category: url.searchParams.get('category') ?? 'all',
          folderId: url.searchParams.get('folderId') ?? 'all',
          includeHidden: url.searchParams.get('includeHidden') !== 'false',
        })),
        folders: await manager.folders(),
        meta: await manager.itemMeta(),
      }),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks$/,
      handler: async (req, res) => {
        const t = await manager.create(await payload(req))
        if (t.executionTarget !== 'cloud') {
          if (manager.requireExecutionSessions && !manager.sessionMonitor) {
            throw new Error('任务已保存，会话服务尚未就绪；恢复后可打开原任务')
          }
          await manager.sessionMonitor?.ensure(t)
        }
        send(res, t)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)$/,
      handler: async (_req, res, url, m) => {
        let t = await manager.get(m[1])
        if (
          url.searchParams.get('syncCloud') === '1'
          && t.executionTarget === 'cloud'
          && t.cloudExecution?.cloudTaskId
        ) {
          t = await syncCloudTaskStatus(manager, t.id, { autoPull: true }).catch(() => t)
        }
        send(res, {
          ...t,
          executionSessions: await manager.sessionMonitor?.status(t.id),
          transcriptionProgress: t.executionTarget === 'cloud' && t.cloudExecution?.transcriptionProgress
            ? t.cloudExecution.transcriptionProgress
            : await transcriptionProgress(t, manager.dir(t.id)),
          stuckPages: t.input?.type === 'pdf' ? await manager.listStuckPages(t) : [],
          reviewFeedback: t.executionTarget === 'cloud' && t.cloudExecution?.reviewFeedback
            ? t.cloudExecution.reviewFeedback
            : await reviewFeedback(manager, t).catch(e => ({
                error: '无法读取审校反馈：' + e.message,
              })),
        })
      },
    },
    {
      method: 'DELETE',
      pattern: /^\/pipeline\/tasks\/([^/]+)$/,
      handler: async (_req, res, _url, m) => {
        const out = await manager.deleteTask(m[1])
        manager.scheduleBackgroundSync?.(2000, 'delete-task')
        send(res, out)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/name$/,
      handler: async (req, res, _url, m) => {
        const out = await manager.rename(m[1], (await payload(req)).name)
        manager.scheduleBackgroundSync?.(2000, 'rename')
        send(res, out)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/open-source$/,
      handler: async (_req, res, _url, m) => send(res, await manager.openSource(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/reset-transcription$/,
      handler: async (req, res, _url, m) => {
        const opts = await payload(req).catch(() => ({}))
        send(res, await manager.resetTranscription(m[1], opts))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/retry-stuck-pages$/,
      handler: async (req, res, _url, m) => {
        const body = await payload(req)
        const binding = await manager.sessionMonitor?.status(m[1])
        const sessionId = body.sessionId ?? binding?.sessions?.orchestrator
        send(
          res,
          await manager.retryStuckPages(m[1], body.workerId, sessionId ? { sessionId } : {}),
        )
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/sessions$/,
      handler: async (req, res, _url, m) => {
        const t = await manager.get(m[1])
        const b = await payload(req)
        if (!manager.sessionMonitor) throw new Error('DSH 会话服务尚未就绪，任务未派发')
        if (b.stage && !STAGES.some(s => s.id === b.stage) && b.stage !== 'diagnose') {
          throw new Error('会话授权阶段无效')
        }
        if (b.resetOrchestrator && manager.active.has(t.id)) {
          throw new Error('任务运行中不能更换编排会话')
        }
        const data = b.resetOrchestrator
          ? await manager.sessionMonitor.rotateOrchestrator(t, b.stage ?? null)
          : (b.stage ? await manager.sessionMonitor.authorize(t, b.stage) : await manager.sessionMonitor.ensure(t))
        await manager.sessionMonitor.attempt(async () => {
          await manager.sessionMonitor.observe(t)
          await manager.sessionMonitor.scan(t)
        }, t.id)
        send(res, { ...data, error: (await manager.sessionMonitor.status(t.id)).error })
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/session$/,
      handler: async (req, res, _url, m) => {
        await manager.get(m[1])
        const { sessionId, mode, stage } = await payload(req)
        await registerSession(sessionId, m[1], mode === 'inspect' ? 'inspect' : 'processing', stage)
        send(res, { ok: true })
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/confirm-phase$/,
      handler: async (req, res, _url, m) => send(res, await manager.confirmPhase(m[1], await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/worker$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req)
        let out = null
        if (b.workerId || b.inputMode !== undefined) {
          out = await manager.updateWorker(m[1], b.workerId, { inputMode: b.inputMode })
        }
        if (Array.isArray(b.fallbackIds)) out = await manager.updateFallbacks(m[1], b.fallbackIds)
        if (!out) out = await manager.updateWorker(m[1], b.workerId)
        return send(res, out)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/concurrency$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req)
        send(res, await manager.updateConcurrency(m[1], b.concurrency, b.pageConcurrency))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/profile$/,
      handler: async (req, res, _url, m) => send(res, await manager.updateProfile(m[1], await payload(req))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/structure$/,
      handler: async (_req, res, _url, m) => send(res, await manager.structureCandidates(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/structure$/,
      handler: async (req, res, _url, m) => send(res, await manager.confirmStructure(m[1], await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/run$/,
      handler: async (req, res, _url, m) => {
        const args = await payload(req)
        const binding = await manager.sessionMonitor?.status(m[1])
        const sessionId = args.sessionId ?? binding?.sessions?.orchestrator
        if (!['review', 'publish'].includes(args.stage) && manager.requireExecutionSessions && !sessionId) {
          throw new Error('处理任务必须派发到编排者 session 执行')
        }
        send(res, await manager.start(m[1], args.stage, args.options ?? {}, sessionId ? { sessionId } : {}))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/stop$/,
      handler: async (_req, res, _url, m) => send(res, await manager.stop(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/connection$/,
      handler: async (req, res, _url, m) => send(
        res,
        await manager.setConnection(m[1], (await payload(req)).url),
      ),
    },

    // --- Review, reading, source-map & publication ---
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/review-feedback$/,
      handler: async (_req, res, _url, m) => {
        const t = await manager.get(m[1])
        send(res, {
          task: { name: t.name, state: t.state, stage: t.stage, message: t.message },
          p: await reviewFeedback(manager, t),
        })
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/review-monitor$/,
      handler: async (_req, res, _url, m) => {
        await manager.get(m[1])
        res.writeHead(200, {
          'content-type': 'text/html; charset=utf-8',
          'cache-control': 'no-store',
          'x-content-type-options': 'nosniff',
        })
        res.end(reviewMonitorHtml)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/review$/,
      handler: async (_req, res, _url, m) => {
        await manager.get(m[1])
        send(res, { text: await fs.readFile(path.join(manager.dir(m[1]), 'review/report.md'), 'utf8') })
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/review-audit$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req)
        const result = b.action === 'agy'
          ? await manager.runAgyReviewAudit(m[1], b)
          : b.action === 'assemble'
            ? await manager.assembleReviewAudit(m[1], b)
            : b.action === 'apply'
              ? await manager.applyReviewAudit(m[1], b)
              : await manager.prepareReviewAudit(m[1], b)
        send(res, result)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/review-config$/,
      handler: async (req, res, _url, m) => send(res, await manager.updateReviewConfig(m[1], await payload(req))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/source$/,
      handler: async (req, res, _url, m) => {
        const t = await manager.get(m[1])
        const source = await taskSourcePdf(manager, t)
        if (!source) throw new Error('此任务没有源PDF')
        const st = await fs.stat(source).catch(() => null)
        if (!st?.isFile()) throw new Error('原 PDF 文件不存在或不可读取')
        if (
          !t.legacy
          && t.input?.type === 'pdf'
          && t.input.fingerprint
          && t.path
          && path.resolve(source) === path.resolve(t.path)
          && await cachedFileSha256(source, st.size, st.mtimeMs) !== t.input.fingerprint
        ) {
          throw new Error('源文件已变化，重新检查后再预览')
        }
        const total = st.size
        const range = String(req.headers.range ?? '')
        if (range.startsWith('bytes=')) {
          const [rawStart, rawEnd] = range.slice(6).split('-')
          const start = rawStart ? Number(rawStart) : Math.max(0, total - Number(rawEnd || 0))
          const end = rawStart && rawEnd ? Math.min(total - 1, Number(rawEnd)) : total - 1
          if (
            !Number.isInteger(start) || !Number.isInteger(end)
            || start < 0 || end < start || start >= total
          ) {
            res.writeHead(416, { 'content-range': `bytes */${total}` })
            return res.end()
          }
          res.writeHead(206, {
            'content-type': 'application/pdf',
            'accept-ranges': 'bytes',
            'content-range': `bytes ${start}-${end}/${total}`,
            'content-length': String(end - start + 1),
            'x-content-type-options': 'nosniff',
          })
          createReadStream(source, { start, end }).pipe(res)
          return
        }
        res.writeHead(200, {
          'content-type': 'application/pdf',
          'accept-ranges': 'bytes',
          'content-length': String(total),
          'x-content-type-options': 'nosniff',
        })
        createReadStream(source).pipe(res)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/pdf-page\/(\d+)$/,
      handler: async (_req, res, url, m) => {
        const t = await manager.get(m[1])
        const page = Math.max(1, Number(m[2]) || 1)
        const dpi = Math.max(72, Math.min(300, Number(url.searchParams.get('dpi') ?? 120) || 120))
        const source = await taskSourcePdf(manager, t).catch(() => null)
        if (source) {
          const isFile = await fs.stat(source).then(s => s.isFile()).catch(() => false)
          if (isFile) {
            const result = await renderPdfPage({
              pdfFile: source,
              cacheDir: path.join(manager.dir(t.id), 'pdf-pages'),
              page,
              dpi,
              pythonBin: manager.python || 'python3',
            })
            if (result?.supported && result.bytes) {
              res.writeHead(200, {
                'content-type': 'image/png',
                'cache-control': 'public, max-age=86400',
                'x-content-type-options': 'nosniff',
              })
              res.end(result.bytes)
              return
            }
          }
        }
        const aiDir = manager.aiDir?.(t)
        if (aiDir) {
          for (const pad of [3, 4]) {
            const imgPath = path.join(aiDir, 'page_images', `page_${String(page).padStart(pad, '0')}.png`)
            try {
              const bytes = await fs.readFile(imgPath)
              res.writeHead(200, {
                'content-type': 'image/png',
                'cache-control': 'public, max-age=86400',
                'x-content-type-options': 'nosniff',
              })
              res.end(bytes)
              return
            } catch {}
          }
        }
        res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
        res.end(JSON.stringify({ error: '此任务暂无可用 PDF 页面图像' }))
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/reading$/,
      handler: async (_req, res, _url, m) => send(res, await manager.reading(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/source-map$/,
      handler: async (req, res, url, m) => {
        let map
        try {
          map = JSON.parse((await body(req, MAX_TRANSLATION_UPLOAD_BYTES)).toString('utf8'))
        } catch {
          throw new Error('来源映射格式无效')
        }
        send(
          res,
          await manager.importSourceMap(
            m[1],
            url.searchParams.get('view') ?? 'original',
            map,
            url.searchParams.get('pdfSourceId') ?? '',
          ),
        )
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/source-map$/,
      handler: async (_req, res, url, m) => {
        const t = await manager.get(m[1])
        const file = url.searchParams.get('view') === 'translation' ? t.translationPath : await manager.original(t)
        if (!file) throw new Error('尚无对应译文')
        const map = await loadSourceMap(manager, file, await fs.readFile(file, 'utf8'))
        if (!map) throw new Error('当前文档没有来源映射')
        const { pdfPath: _pdfPath, ...data } = map
        res.writeHead(200, {
          'content-type': 'application/json; charset=utf-8',
          'content-disposition': 'attachment; filename="document.md.source-map.json"',
        })
        res.end(JSON.stringify(data, null, 2))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/corrections$/,
      handler: async (req, res, _url, m) => send(res, await manager.correctReading(m[1], await payload(req))),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/zh-convert$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req).catch(() => ({}))
        send(res, await manager.convertTraditionalToSimplified(m[1], b))
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/translation$/,
      handler: async (req, res, _url, m) => send(
        res,
        await manager.importTranslation(m[1], await body(req, MAX_TRANSLATION_UPLOAD_BYTES)),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/publication-preview$/,
      handler: async (_req, res, _url, m) => send(res, await manager.publicationPreview(m[1])),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/publish$/,
      handler: async (req, res, _url, m) => send(res, await manager.publish(m[1], (await payload(req)).accepted)),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/download$/,
      handler: async (_req, res, url, m) => {
        const exp = await manager.readingDownloadExport(m[1], {
          kind: url.searchParams.get('kind') ?? 'translation',
          format: url.searchParams.get('format') ?? 'md',
          typography: {
            fontSize: url.searchParams.get('fontSize'),
            lineHeight: url.searchParams.get('lineHeight'),
            fontFamily: url.searchParams.get('fontFamily'),
            letterSpacing: url.searchParams.get('letterSpacing'),
            paraSpacing: url.searchParams.get('paraSpacing'),
          },
        })
        res.writeHead(200, {
          'content-type': exp.mimeType,
          'content-disposition': exp.disposition,
        })
        res.end(exp.bytes)
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/storage\/audit$/,
      handler: async (_req, res, url) => send(
        res,
        await manager.auditStorage({ dedupe: url.searchParams.get('dedupe') === 'true' }),
      ),
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/storage\/prune$/,
      handler: async (req, res) => send(res, await manager.pruneStorage(await payload(req).catch(() => ({})))),
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cover$/,
      handler: async (_req, res, _url, m) => {
        const t = await manager.get(m[1])
        if (!t.cover?.file || t.cover?.none) {
          res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
          return res.end(JSON.stringify({ error: '该文献未设置静态封面' }))
        }
        const docRoot = await fs.realpath(manager.docDir(t))
        const coverPath = await fs.realpath(taskCoverFile(manager, t)).catch(() => null)
        if (!coverPath || (!coverPath.startsWith(docRoot + path.sep) && coverPath !== path.join(docRoot, 'cover.jpg'))) {
          res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
          return res.end(JSON.stringify({ error: '静态封面文件不存在' }))
        }
        const bytes = await fs.readFile(coverPath).catch(() => null)
        if (!bytes?.length) {
          res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
          return res.end(JSON.stringify({ error: '静态封面文件不存在' }))
        }
        res.writeHead(200, {
          'content-type': 'image/jpeg',
          'cache-control': 'private, max-age=86400',
          ...(t.cover.sha256 ? { etag: `"${t.cover.sha256}"` } : {}),
          'x-content-type-options': 'nosniff',
        })
        res.end(bytes)
      },
    },
    {
      method: 'POST',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/cover$/,
      handler: async (req, res, _url, m) => {
        const b = await payload(req)
        send(res, await manager.setTaskCoverPage(m[1], b.coverPage ?? null))
      },
    },
    {
      method: 'GET',
      pattern: /^\/pipeline\/tasks\/([^/]+)\/asset$/,
      handler: async (_req, res, url, m) => {
        const t = await manager.get(m[1])
        const assetParam = url.searchParams.get('path')
        if (assetParam === COVER_ASSET_REF) {
          if (!t.cover?.file || t.cover?.none) {
            res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
            return res.end(JSON.stringify({ error: '静态封面不存在' }))
          }
          const bytes = await fs.readFile(taskCoverFile(manager, t)).catch(() => null)
          if (!bytes?.length) {
            res.writeHead(404, { 'content-type': 'application/json; charset=utf-8' })
            return res.end(JSON.stringify({ error: '静态封面不存在' }))
          }
          res.writeHead(200, {
            'content-type': 'image/jpeg',
            'cache-control': 'private, max-age=86400',
            'x-content-type-options': 'nosniff',
          })
          return res.end(bytes)
        }
        const original = t.legacy && url.searchParams.get('kind') !== 'original'
          ? t.legacy.artifacts.readingPath
          : await manager.original(t)
        const base = await fs.realpath(path.dirname(original))
        const wanted = resolveWorkspaceAsset(manager.root, base, assetParam)
        const real = await fs.realpath(wanted)
        const allowedRoots = [manager.root, manager.readingRoot, manager.publishRoot]
        if (!allowedRoots.some(root => real.startsWith(root + path.sep)) || !/\.(png|jpg|jpeg|gif|webp|svg)$/i.test(real)) {
          throw new Error('附件路径无效')
        }
        if (/\.svg$/i.test(real)) throw new Error('SVG 请从原文 Markdown 查看')
        res.writeHead(200, {
          'content-type': assetMimeType(real),
          'x-content-type-options': 'nosniff',
        })
        res.end(await fs.readFile(real))
      },
    },
  ]
}

export { TaskManager }
