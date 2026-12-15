/**
 * shared/runtime-env.js — 跨平台运行时路径、Python 解释器、发布目录与内置流水线目录解析。
 *
 * 所有外部依赖路径均支持通过环境变量或插件配置覆盖，避免任何本机/用户名硬编码。
 */
import { existsSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PACKAGE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const BUNDLED_RUNTIME_DIR = path.join(PACKAGE_ROOT, 'runtime')
export const BUNDLED_PIPELINE_RUNTIME_DIR = path.join(PACKAGE_ROOT, 'pipeline-runtime')

export function resolvePythonBin(explicit) {
  if (typeof explicit === 'string' && explicit.trim()) return explicit.trim()
  for (const envKey of ['PAPER_READER_PYTHON', 'PYTHON_BIN']) {
    const value = process.env[envKey]?.trim()
    if (value) return value
  }
  if (process.platform === 'win32') return 'python'
  for (const candidate of ['/opt/homebrew/bin/python3', '/usr/local/bin/python3', '/usr/bin/python3']) {
    if (existsSync(candidate)) return candidate
  }
  return 'python3'
}

export function resolveLinguaGachaCli(explicit) {
  if (typeof explicit === 'string' && explicit.trim()) return explicit.trim()
  if (process.env.LINGUAGACHA_CLI?.trim()) return process.env.LINGUAGACHA_CLI.trim()
  if (process.platform === 'darwin') return '/Applications/LinguaGacha.app/Contents/MacOS/LinguaGacha'
  return 'LinguaGacha'
}

export function resolvePublishRoot(workspaceRoot, explicit) {
  if (typeof explicit === 'string' && explicit.trim()) return path.resolve(explicit.trim())
  if (process.env.PAPER_READER_PUBLISH_ROOT?.trim()) return path.resolve(process.env.PAPER_READER_PUBLISH_ROOT.trim())
  return path.join(workspaceRoot, 'publications')
}

export function defaultManagedWorkspaceDir() {
  const fromEnv = process.env.PAPER_READER_WORKSPACE?.trim()
  if (fromEnv && path.isAbsolute(fromEnv)) return path.resolve(fromEnv)
  if (process.platform === 'darwin') {
    return path.join(os.homedir(), 'Library/Application Support/DSH/PaperReader')
  }
  if (process.platform === 'win32') {
    const base = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData/Local')
    return path.join(base, 'DSH', 'PaperReader')
  }
  const xdg = process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local/share')
  return path.join(xdg, 'dsh-paper-reader')
}

export function pythonRuntimeEnv(baseEnv = process.env) {
  const env = { ...baseEnv }
  env.DSH_PAPER_READER_RUNTIME = BUNDLED_RUNTIME_DIR
  env.PYTHONPATH = BUNDLED_RUNTIME_DIR + (env.PYTHONPATH ? path.delimiter + env.PYTHONPATH : '')
  return env
}
