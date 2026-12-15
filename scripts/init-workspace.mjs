#!/usr/bin/env node
/**
 * scripts/init-workspace.mjs — 初始化或升级独立的文档处理工作区。
 *
 * 用法：
 *   npm run init:workspace
 *   node scripts/init-workspace.mjs --dir /path/to/workspace
 *   node scripts/init-workspace.mjs --dir /path/to/workspace --force
 *   node scripts/init-workspace.mjs --dry-run
 *
 * 安全保证：
 *   - 永远不会覆盖用户已有的 OCR 凭证 (config.json)、个人术语表 (master_academic.json)、
 *     书籍目录 (Book/)、论文库 (papers/)、发布目录 (publications/) 与任务数据库 (.pipeline/)。
 *   - 仅同步流水线脚本、提示词、预设与内置 runtime/。
 */
import fs from 'node:fs/promises'
import { existsSync } from 'node:fs'
import path from 'node:path'
import {
  BUNDLED_PIPELINE_RUNTIME_DIR,
  BUNDLED_RUNTIME_DIR,
  defaultManagedWorkspaceDir,
} from '../shared/runtime-env.js'

function parseArgs(argv) {
  const opts = {
    dir: null,
    force: false,
    dryRun: false,
    help: false,
  }
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]
    if (arg === '--dir' || arg === '-d') {
      opts.dir = argv[++i]
    } else if (arg === '--force' || arg === '-f') {
      opts.force = true
    } else if (arg === '--dry-run' || arg === '-n') {
      opts.dryRun = true
    } else if (arg === '--help' || arg === '-h') {
      opts.help = true
    } else if (!arg.startsWith('-') && !opts.dir) {
      opts.dir = arg
    }
  }
  return opts
}

const NEVER_OVERWRITE = new Set([
  path.normalize('.kimi-code/skills/fnm-ai-convert/config.json'),
  path.normalize('lingua/glossaries/master_academic.json'),
])

async function syncDirectory(srcDir, dstDir, { force, dryRun, relPrefix = '', stats }) {
  const entries = await fs.readdir(srcDir, { withFileTypes: true })
  if (!dryRun) await fs.mkdir(dstDir, { recursive: true })
  for (const entry of entries) {
    if (entry.name === '__pycache__' || entry.name === '.DS_Store' || entry.name.endsWith('.pyc')) continue
    const src = path.join(srcDir, entry.name)
    const dst = path.join(dstDir, entry.name)
    const rel = path.normalize(path.join(relPrefix, entry.name))
    if (entry.isDirectory()) {
      await syncDirectory(src, dst, { force, dryRun, relPrefix: rel, stats })
      continue
    }
    if (!entry.isFile()) continue
    const alreadyExists = existsSync(dst)
    if (alreadyExists && (NEVER_OVERWRITE.has(rel) || !force)) {
      stats.skipped.push(rel)
      continue
    }
    if (!dryRun) {
      await fs.mkdir(path.dirname(dst), { recursive: true })
      const st = await fs.stat(src)
      await fs.copyFile(src, dst)
      await fs.chmod(dst, st.mode & 0o777)
    }
    if (alreadyExists) stats.updated.push(rel)
    else stats.created.push(rel)
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  if (opts.help) {
    console.log(`用法: node scripts/init-workspace.mjs [选项] [工作区目录]

选项:
  -d, --dir <path>   指定目标工作区目录（默认使用当前平台标准目录，或 PAPER_READER_WORKSPACE）
  -f, --force        覆盖更新已存在的流水线脚本（不会覆盖 config.json / 术语表 / 书籍与任务数据）
  -n, --dry-run      仅预览将要创建或更新的文件，不写入磁盘
  -h, --help         显示帮助信息`)
    return
  }

  if (!existsSync(BUNDLED_PIPELINE_RUNTIME_DIR)) {
    console.error(`✗ 未找到内置流水线运行时目录: ${BUNDLED_PIPELINE_RUNTIME_DIR}`)
    process.exit(1)
  }

  const targetDir = path.resolve(opts.dir || defaultManagedWorkspaceDir())
  const stats = { created: [], updated: [], skipped: [] }

  console.log(`${opts.dryRun ? '[DRY-RUN] ' : ''}目标工作区: ${targetDir}`)

  // 1. 同步 pipeline-runtime/
  await syncDirectory(BUNDLED_PIPELINE_RUNTIME_DIR, targetDir, {
    force: opts.force,
    dryRun: opts.dryRun,
    stats,
  })

  // 2. 同步 runtime/ 到 <workspace>/runtime/，确保独立运行脚本无需硬编码路径
  if (existsSync(BUNDLED_RUNTIME_DIR)) {
    await syncDirectory(BUNDLED_RUNTIME_DIR, path.join(targetDir, 'runtime'), {
      force: opts.force,
      dryRun: opts.dryRun,
      relPrefix: 'runtime',
      stats,
    })
  }

  // 3. 创建标准数据子目录
  for (const sub of ['.pipeline', 'Book', 'papers', 'publications']) {
    const dir = path.join(targetDir, sub)
    if (!existsSync(dir) && !opts.dryRun) {
      await fs.mkdir(dir, { recursive: true })
    }
  }

  // 4. 若缺失 OCR config.json，从模板生成空配置（0600 权限）
  const ocrConfig = path.join(targetDir, '.kimi-code/skills/fnm-ai-convert/config.json')
  const ocrExample = path.join(BUNDLED_PIPELINE_RUNTIME_DIR, '.kimi-code/skills/fnm-ai-convert/config.example.json')
  if (!existsSync(ocrConfig) && existsSync(ocrExample)) {
    if (!opts.dryRun) {
      await fs.mkdir(path.dirname(ocrConfig), { recursive: true })
      await fs.copyFile(ocrExample, ocrConfig)
      await fs.chmod(ocrConfig, 0o600)
    }
    stats.created.push('.kimi-code/skills/fnm-ai-convert/config.json (from example)')
  }

  console.log(`✓ 完成: 新增 ${stats.created.length} 个文件，更新 ${stats.updated.length} 个文件，保留现有 ${stats.skipped.length} 个文件。`)
  if (!opts.dryRun) {
    console.log('\n下一步:')
    console.log(`  1. 运行环境检查: npm run doctor -- --dir "${targetDir}"`)
    console.log('  2. 如需配置 OCR，可在前端「服务设置」中保存密钥，或设置环境变量 PADDLEOCR_TOKEN / MINERU_API_KEY')
    console.log('  3. 本地浏览器预览: npm run preview')
  }
}

main().catch(err => {
  console.error('✗ 工作区初始化失败:', err?.message || err)
  process.exit(1)
})
