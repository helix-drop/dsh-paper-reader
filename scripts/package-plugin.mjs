#!/usr/bin/env node
/**
 * scripts/package-plugin.mjs — 独立打包可分发插件包（npm tarball + 独立部署清单）。
 *
 * 用法：
 *   npm run pack:plugin
 *
 * 输出：
 *   dist/local-paper-reader-<version>.tgz  （可直接由 DSH 或 npm install 安装的完整插件包）
 *   dist/cordis.patch.example.yml          （宿主挂载配置示例）
 */
import fs from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { PACKAGE_ROOT } from '../shared/runtime-env.js'

async function main() {
  const distDir = path.join(PACKAGE_ROOT, 'dist')
  await fs.mkdir(distDir, { recursive: true })

  // 1. 构建最新前端产物
  const build = spawnSync(process.execPath, [path.join(PACKAGE_ROOT, 'scripts/build-client.mjs')], {
    cwd: PACKAGE_ROOT,
    stdio: 'inherit',
  })
  if (build.status !== 0) process.exit(build.status ?? 1)

  // 2. 使用 npm pack 生成包含全部运行时脚本与源码的独立 tarball
  const pack = spawnSync('npm', ['pack', '--pack-destination', distDir], {
    cwd: PACKAGE_ROOT,
    encoding: 'utf8',
  })
  if (pack.status !== 0) {
    console.error(pack.stderr || pack.stdout)
    process.exit(pack.status ?? 1)
  }
  const tarballName = pack.stdout.trim().split(/\r?\n/).pop()
  const tarballPath = path.join(distDir, tarballName)

  // 3. 输出宿主挂载配置示例
  const patchExample = `# DSH 宿主插件挂载配置示例（可复制到你的 DSH cordis 配置中）
- insert:
    - id: paper-reader
      name: '@local/paper-reader'
      config:
        # 建议指向通过 \`npm run init:workspace\` 初始化后的独立数据目录（跨平台可自定义）
        # pipelineWorkspace: /path/to/your/paper-reader-workspace
        # workspace: /path/to/your/paper-reader-workspace/papers
        # publishRoot: /path/to/your/published-books
        # python: python3
        # headlessTranslation: false
`
  const patchExamplePath = path.join(distDir, 'cordis.patch.example.yml')
  await fs.writeFile(patchExamplePath, patchExample, 'utf8')

  const stat = await fs.stat(tarballPath)
  console.log(`\n✓ 独立插件包构建成功:`)
  console.log(`  - 插件归档: ${tarballPath} (${(stat.size / 1024).toFixed(1)} KB)`)
  console.log(`  - 挂载示例: ${patchExamplePath}`)
}

main().catch(err => {
  console.error('✗ 打包失败:', err?.message || err)
  process.exit(1)
})
