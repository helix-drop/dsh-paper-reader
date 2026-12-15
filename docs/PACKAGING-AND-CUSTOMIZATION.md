# 独立打包、二次开发与自定义改造指南

本仓库采用**零构建工具链依赖**的模块化结构，便于 Fork 后按自身需求裁剪、二次开发或独立打包分发。

---

## 1. 仓库目录结构

```text
dsh-paper-reader/
├── index.js                 # DSH Host 插件组合根（挂载 /api/paper-reader/* 路由）
├── preset.js                # reading-document 受控 Agent 预设与编排指令
├── cordis.patch.yml         # DSH Cordis 默认挂载配置片段
├── client/                  # 模块化前端源码（样式、工作台、阅读器、云同步、Zotero UI）
├── client.js                # 构建产物：零依赖单文件前端入口（由 npm run build:client 生成）
├── shared/                  # 跨模块共享工具（工作区路径、跨平台运行时环境解析）
├── modules/pipeline/        # 后端核心模块（15 阶段状态机、路由、SQLite 索引、审校、同步、Zotero）
├── runtime/                 # 插件内置轻量运行时脚本（模型代理、无头翻译、页面探测、脚注归位）
├── pipeline-runtime/        # 内置去敏完整流水线脚本模板（PDF 普查、视觉/文字层转写、校验、审校、提示词）
├── prompts/                 # 术语分析、清洗与概念归并提示词
├── dev-server/              # 脱离 DSH 的独立本地 Web 预览服务
├── sync-server/             # 轻量云同步与云端无头流水线服务端（含 Dockerfile & docker-compose）
├── mobile-app/              # Capacitor Android / 墨水屏离线精读 App 源码
├── scripts/                 # 工具脚本（初始化、环境体检、前端构建、独立打包）与自动化测试套件
└── docs/                    # 快速上手、配置参考、打包改造与完整流水线技术手册
```

---

## 2. 日常开发工作流

### 2.1 修改前端 UI（`client/*`）

请始终修改 `client/` 下的模块源码，不要直接手改根目录的 `client.js`：

```bash
# 重新生成 client.js
npm run build:client

# 校验 client.js 与 client/* 源码是否同步（CI / 提交前检查）
npm run check:client
```

### 2.2 本地交互调试

```bash
# 初始化一个隔离的测试工作区，避免影响你的正式书库
npm run init:workspace -- --dir /tmp/paper-reader-dev

# 启动本地预览服务（热读取后端路由，刷新浏览器即见前端改动）
PAPER_READER_WORKSPACE=/tmp/paper-reader-dev npm run preview
```

### 2.3 运行自动化测试

```bash
# Node.js 单元测试与集成测试（覆盖状态机、权限门禁、术语、审校、云同步、Zotero 等）
npm test

# Python 运行时与后处理回归测试
npm run test:python
```

---

## 3. 独立打包与分发插件

执行一键打包脚本：

```bash
npm run pack:plugin
```

该命令会自动完成：
1. 运行 `npm run build:client` 确保前端产物最新；
2. 依据 `package.json` 中的 `files` 白名单打包生成 `dist/local-paper-reader-<version>.tgz`（已包含 `modules/`、`runtime/`、`pipeline-runtime/`、`prompts/`、`scripts/init-workspace.mjs`、`scripts/doctor.mjs` 等全部运行资产，不包含任何用户数据、测试临时文件或本地凭证）；
3. 生成 `dist/cordis.patch.example.yml` 宿主配置模板。

在目标机器上安装使用：
```bash
# 1. 由 DSH 宿主安装 dist/local-paper-reader-0.1.0.tgz（或直接 git clone）
# 2. 初始化目标机器的工作区
npm run init:workspace -- --dir /path/to/workspace
# 3. 校验环境与 Python 依赖
npm run doctor -- --dir /path/to/workspace
```

---

## 4. 常见自定义改造点

| 改造目标 | 修改位置 | 生效方式 |
|---|---|---|
| **修改翻译风格 / 术语提取规则** | `pipeline-runtime/lingua/prompts/翻译提示词.txt`<br>`pipeline-runtime/lingua/prompts/术语提示词.txt`<br>`prompts/*.txt` | 运行 `npm run init:workspace -- --force` 同步到工作区 |
| **自定义符号/引号后处理与 Markdown 保护正则** | `pipeline-runtime/lingua/presets/*.json` | 运行 `npm run init:workspace -- --force` 同步到工作区 |
| **调整编排 Agent 的行为规范与工具白名单** | `preset.js`、`modules/pipeline/guard.js` | 重启 DSH 宿主或预览服务 |
| **修改视觉转写 / 文字层提取 / 门禁规则** | `pipeline-runtime/.kimi-code/skills/fnm-ai-convert/scripts/*`<br>`pipeline-runtime/.kimi-code/skills/fnm-textlayer-convert/scripts/*` | 运行 `npm run init:workspace -- --force` 同步到工作区 |
| **定制移动端阅读器排版、字体或墨水屏模式** | `mobile-app/www/` | 按 `mobile-app/BUILD-APK.md` 重新构建 APK |
| **适配其他 Agent 宿主（非 DSH）** | 参考 `dev-server/server.mjs` 与 `sync-server/cloud-pipeline.mjs` | 将 `TaskManager` 与 `DirectApiModels` 接入你的宿主 HTTP / 模型网关 |

> **升级已有工作区脚本**：当你修改或拉取了新版 `pipeline-runtime/`，只需运行：
> ```bash
> npm run init:workspace -- --force
> ```
> 该命令会安全覆盖更新流水线脚本，**永远不会覆盖**你的 `config.json`（OCR 密钥）、`master_academic.json`（个人术语库）、`Book/`、`papers/`、`publications/` 或 `.pipeline/` 任务库。

---

## 5. 开源协作与隐私安全规范

提交 PR 或公开 Fork 前，请确认：
1. **不提交任何个人数据与密钥**：`.env`、`.pipeline/`、`sync-server/data/`、`config.json` 等均已在 `.gitignore` 中排除；严禁在代码或文档中硬编码本机绝对路径（如 `/Users/<name>/...`）或真实 API Token。
2. **保持跨平台兼容**：Python 路径、工作区根与发布目录统一经由 `shared/runtime-env.js` 解析。
3. **提交前校验**：确保 `npm run check:client`、`npm test` 与 `npm run test:python` 全部通过。
