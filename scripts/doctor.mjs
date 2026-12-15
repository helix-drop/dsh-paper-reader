#!/usr/bin/env node
/**
 * scripts/doctor.mjs — 一键检查运行环境、Python 依赖、工作区完整性与可选集成。
 *
 * 用法：
 *   npm run doctor
 *   node scripts/doctor.mjs --dir /path/to/workspace
 */
import { existsSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import {
  BUNDLED_PIPELINE_RUNTIME_DIR,
  PACKAGE_ROOT,
  resolveLinguaGachaCli,
  resolvePythonBin,
  resolvePublishRoot,
} from '../shared/runtime-env.js'
import { defaultPipelineWorkspace } from '../shared/workspace.js'

const REQUIRED_WORKSPACE_FILES = [
  'AGENTS.md',
  '.kimi-code/AGENTS.md',
  '.kimi-code/skills/fnm-ai-convert/SKILL.md',
  '.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py',
  '.kimi-code/skills/fnm-ai-convert/scripts/bounded_chapter.py',
  '.kimi-code/skills/fnm-ai-convert/scripts/worker_call.py',
  '.kimi-code/skills/fnm-textlayer-convert/scripts/tl_convert.py',
  'document_pipeline.py',
  'census_borndigital.py',
  'lingua/lg-config',
  'publish-book',
]

function parseArgs(argv) {
  let dir = null
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--dir' || argv[i] === '-d') dir = argv[++i]
    else if (!argv[i].startsWith('-') && !dir) dir = argv[i]
  }
  return { dir }
}

function check(ok, label, detail, hint = '') {
  const icon = ok === true ? '✓' : ok === 'warn' ? '!' : '✗'
  console.log(`  [${icon}] ${label}: ${detail}`)
  if (hint) console.log(`      → ${hint}`)
  return ok === false
}

async function main() {
  const { dir } = parseArgs(process.argv.slice(2))
  const workspace = path.resolve(dir || defaultPipelineWorkspace())
  const pythonBin = resolvePythonBin()
  const lgCli = resolveLinguaGachaCli()
  const publishRoot = resolvePublishRoot(workspace)
  let hasError = false

  console.log('=== DSH Paper Reader 环境体检 ===\n')

  // 1. Node.js
  const nodeMajor = Number(process.versions.node.split('.')[0])
  hasError |= check(
    nodeMajor >= 22,
    'Node.js',
    `v${process.versions.node} (${process.platform}/${process.arch})`,
    nodeMajor < 22 ? '请升级至 Node.js 22+（内置 node:sqlite 所必需）' : '',
  )

  // 2. Client bundle
  const clientCheck = spawnSync(process.execPath, [path.join(PACKAGE_ROOT, 'scripts/build-client.mjs'), '--check'], {
    encoding: 'utf8',
  })
  hasError |= check(
    clientCheck.status === 0,
    '前端产物 (client.js)',
    clientCheck.status === 0 ? '与 client/* 源码一致' : '与源码不一致或缺失',
    clientCheck.status !== 0 ? '运行 npm run build:client 重新构建' : '',
  )

  // 3. Bundled runtime
  hasError |= check(
    existsSync(BUNDLED_PIPELINE_RUNTIME_DIR),
    '内置流水线运行时',
    BUNDLED_PIPELINE_RUNTIME_DIR,
  )

  // 4. Workspace readiness
  const missing = REQUIRED_WORKSPACE_FILES.filter(f => !existsSync(path.join(workspace, f)))
  hasError |= check(
    missing.length === 0 ? true : 'warn',
    '目标工作区',
    missing.length === 0 ? `${workspace}（全部核心脚本就绪）` : `${workspace}（缺失 ${missing.length} 个脚本文件）`,
    missing.length > 0 ? `运行 npm run init:workspace -- --dir "${workspace}" 自动初始化` : '',
  )
  check(true, '默认发布目录', publishRoot)

  // 5. Python & packages
  const pyVer = spawnSync(pythonBin, ['--version'], { encoding: 'utf8' })
  if (pyVer.status === 0) {
    check(true, 'Python 解释器', `${pythonBin} (${(pyVer.stdout || pyVer.stderr).trim()})`)
    for (const [mod, pkg, required] of [
      ['fitz', 'pymupdf', true],
      ['pypdfium2', 'pypdfium2', true],
      ['PIL', 'pillow', true],
      ['requests', 'requests', false],
    ]) {
      const probe = spawnSync(pythonBin, ['-c', `import ${mod}`], { encoding: 'utf8' })
      hasError |= check(
        probe.status === 0 ? true : (required ? false : 'warn'),
        `Python 依赖 (${pkg})`,
        probe.status === 0 ? '已安装' : '未安装',
        probe.status !== 0 ? `运行 ${pythonBin} -m pip install -r requirements.txt` : '',
      )
    }
  } else {
    hasError |= check(
      false,
      'Python 解释器',
      `${pythonBin} 不可用`,
      '安装 Python 3.10+ 或通过环境变量 PAPER_READER_PYTHON 指定解释器路径',
    )
  }

  // 6. Optional integrations
  console.log('\n--- 可选集成 ---')
  check(
    existsSync(lgCli) ? true : 'warn',
    'LinguaGacha CLI',
    existsSync(lgCli) ? lgCli : `未检测到 (${lgCli})`,
    existsSync(lgCli) ? '' : '非 macOS 或未安装时，可在插件配置中启用 headlessTranslation: true 或使用云端无头翻译引擎',
  )

  const agyHome = process.env.AGY_PATH || path.join(process.env.HOME || process.env.USERPROFILE || '', '.local', 'bin', 'agy')
  const hasAgy = existsSync(agyHome) || spawnSync('which', ['agy'], { encoding: 'utf8' }).status === 0
  check(
    hasAgy ? true : 'warn',
    'Antigravity CLI (agy)',
    hasAgy ? '已检测到（支持外部 CLI 分包审校）' : '未检测到（可使用 DSH 编排会话内置 subagent 审校）',
  )

  try {
    const r = await fetch('http://127.0.0.1:23119/api/users/0/items?limit=1', { signal: AbortSignal.timeout(800) })
    check(r.ok ? true : 'warn', 'Zotero Local API', r.ok ? '已连接 (127.0.0.1:23119)' : `响应状态 ${r.status}`)
  } catch {
    check('warn', 'Zotero Local API', '未运行（如需 Zotero 联动，请开启 Zotero 7 并启用本地 API）')
  }

  console.log('')
  if (hasError) {
    console.log('存在阻塞项，请按上方提示修复后重试。')
    process.exit(1)
  }
  console.log('✓ 基础环境检查通过！')
}

main().catch(err => {
  console.error('✗ 体检执行异常:', err?.message || err)
  process.exit(1)
})
