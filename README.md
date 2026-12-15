# DSH Paper Reader (`@local/paper-reader`)

> 统一学术文档处理与双语精读工作台：书籍、论文、章节节选与文章合集共用 15 阶段受控流水线——**视觉转写优先 + 受控 OCR 兜底 → 全文术语提取与归并 → 块级段落翻译 → 分包语义审校 → 双语对照阅读与多端同步**。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Node.js >= 22](https://img.shields.io/badge/Node.js-%3E%3D22-brightgreen.svg)](package.json)

---

## 核心特性

- **统一 15 阶段受控文档流水线**：扫描 PDF、原生文字层 PDF、现成 Markdown 共用一套状态机，三阶段（转写 / 术语与翻译 / 审校与发布）独立确认与断点续跑，内置 SHA-256 资产快照与审计回执防篡改。
- **视觉转写优先 + 区域 OCR 兜底**：扫描件首轮纯视觉盲读，支持配置主模型 + 最多两个兜底模型，支持局部区域 PaddleOCR / MinerU 核对与跨页脚注/尾注自动归位。
- **专业学术术语与块级翻译**：支持全文术语提取、一次清洗合并与公共术语表管理；支持 macOS LinguaGacha 官方 CLI 及**内置跨平台无头翻译引擎**（Linux / Windows / 云主机开箱即用）。
- **并发分包语义审校**：支持 DSH 编排会话 `subagent` 并发审校与外部 CLI 审校，自动核证原 PDF 页图并闭环修补底本/译文。
- **双语对照精读与多端同步**：内置段落级对照阅读、脚注弹窗、跨版本书签、全文检索、对照 PDF 导出、Zotero 7 联动，并附带轻量 **云同步服务端（`sync-server/`）**、**局域网快传** 与 **Android / 墨水屏阅读器（`mobile-app/`）**。
- **开箱即用、源码与数据分离**：仓库已内置完整的去敏流水线运行时（`pipeline-runtime/`），通过 `npm run init:workspace` 一键初始化跨平台独立工作区，支持 `npm run pack:plugin` 独立打包分发。

---

## 3 分钟快速开始

```bash
# 1. 克隆仓库并安装依赖（需 Node.js >= 22 与 Python >= 3.10）
git clone https://github.com/helix-drop/dsh-paper-reader.git
cd dsh-paper-reader
npm ci
python3 -m pip install -r requirements.txt

# 2. 初始化独立工作区（源码与个人书库/凭证严格隔离）
npm run init:workspace

# 3. 运行环境体检
npm run doctor

# 4. 启动独立本地 Web 工作台预览（默认 http://127.0.0.1:4173/）
npm run preview
```

需要挂载到 **DSH（DeepSeek Harness）宿主**、**Docker 部署云同步/云端流水线** 或 **构建 Android/墨水屏 APK**，请直接查阅：

- 🚀 **[快速上手指南 (docs/QUICKSTART.md)](docs/QUICKSTART.md)** — 全模式安装与首次运行步骤
- ⚙️ **[配置与环境变量参考 (docs/CONFIGURATION.md)](docs/CONFIGURATION.md)** — 插件配置、OCR、Zotero、Obsidian 与云端参数
- 📦 **[独立打包与二次开发指南 (docs/PACKAGING-AND-CUSTOMIZATION.md)](docs/PACKAGING-AND-CUSTOMIZATION.md)** — 打包分发、前端构建、提示词定制与安全规范
- ☁️ **[轻量云服务器部署指南 (sync-server/DEPLOY.md)](sync-server/DEPLOY.md)** — Docker Compose 一键部署书库同步与云端流水线
- 📱 **[Android / 墨水屏 APK 构建指南 (mobile-app/BUILD-APK.md)](mobile-app/BUILD-APK.md)** — 本地与 GitHub Actions 构建说明

---

## 架构概览

| 组件 | 路径 | 职责 |
|---|---|---|
| **插件入口与预设** | `index.js`、`preset.js`、`cordis.patch.yml` | 挂载 `/api/paper-reader/pipeline/*` 路由、注册 `document_pipeline` 工具与 `reading-document` 编排预设 |
| **核心状态机与后端** | `modules/pipeline/` | 15 阶段状态机、SQLite 文献索引、权限守卫（`sessionGuard`）、审校审计、云同步、局域网快传、Zotero 联动 |
| **跨平台运行时解析** | `shared/runtime-env.js`、`shared/workspace.js` | 跨平台工作区、Python、发布目录与外部工具路径解析（无本机硬编码） |
| **内置流水线运行时** | `runtime/`、`pipeline-runtime/`、`prompts/` | PDF 普查/转写/校验/装配 Python 脚本、无头翻译引擎、学术翻译提示词与预设 |
| **Web 精读工作台** | `client/*` → `client.js` | 模块化前端源码，通过 `npm run build:client` 零依赖打包为单文件入口 |
| **独立预览服务** | `dev-server/server.mjs` | 脱离 DSH Electron 宿主直接挂载全部 40+ 条后端 API 的本地预览服务 |
| **云同步与云端引擎** | `sync-server/` | 超轻量书库同步服务（内存 ~30–50 MB）+ 可选云端 15 阶段自动流水线 |
| **移动阅读端** | `mobile-app/` | 基于 Capacitor 的离线双语阅读器（针对手机与墨水屏优化） |

---

## 文档分流与三阶段工作流

### 文档分流策略

| 输入类型 | 处理路径 |
|---|---|
| **Markdown** | 确认语言后直接进入术语分析与翻译，支持关联原 PDF 来源映射 |
| **原生可靠文字层 PDF** | 支持直接确定性文字层提取或视觉转写（文字层作核对基线） |
| **扫描 PDF / 乱码文字层** | 首轮纯视觉盲读优先；疑难页通过 `probe_page` 高清渲染目检或局部区域 `ocr` 核对 |
| **单篇论文 / 多章专著 / 合集** | 单篇自动生成单章结构；多章书籍强制目录三重交叉核验（目录原图 + OCR/文本层互校 + 正文起始页实物印证） |

### 三阶段确认与自动推进

1. **第一阶段：转写（Transcription）** — `inspect` → `normalize` → `images` → 可选 `paddle`/`mineru` → `prepare` → `transcribe` → `verify` → `assemble`
2. **第二阶段：术语与翻译（Translation）** — `glossary`（全文术语提取与一次清洗归并）→ `lgProject` → `translate`（LinguaGacha CLI 或无头引擎批量翻译）→ `translationCheck`
3. **第三阶段：审校与发布（Review & Publish）** — `review`（分包联合审校与底本原页核证）→ `publish`（双语精读库发布与可选 Obsidian/Zotero 同步）

---

## 常用命令速查

```bash
npm run init:workspace   # 初始化独立工作区（加 --force 可安全升级流水线脚本）
npm run doctor           # 一键检查 Node.js、Python 依赖、工作区脚本与可选集成
npm run preview          # 启动本地浏览器预览工作台 (http://127.0.0.1:4173/)
npm run build:client     # 从 client/* 构建 client.js
npm run check:client     # 校验 client.js 与源码一致
npm run pack:plugin      # 打包独立可分发插件归档 (dist/local-paper-reader-*.tgz)
npm run sync:start       # 直接启动云同步服务端 (默认端口 4180)
npm test                 # 运行 Node.js 自动化测试套件
npm run test:python      # 运行 Python 运行时与后处理测试套件
```

---

## 深入技术文档索引

| 文档 | 路径 | 内容简介 |
|---|---|---|
| **快速上手指南** | [docs/QUICKSTART.md](docs/QUICKSTART.md) | 4 种运行模式的完整安装与启动教程 |
| **配置与环境变量** | [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | 插件配置项、环境变量、OCR、Zotero 与云端配置说明 |
| **打包与二次开发** | [docs/PACKAGING-AND-CUSTOMIZATION.md](docs/PACKAGING-AND-CUSTOMIZATION.md) | 独立打包、目录结构、提示词自定义与开源协作规范 |
| **核心全景手册** | [docs/PIPELINE-MANUAL.md](docs/PIPELINE-MANUAL.md) | 15 阶段状态机机理、工具动作参数详解、体例阻塞排障 SOP |
| **术语系统规范** | [docs/GLOSSARY-WORKFLOW.md](docs/GLOSSARY-WORKFLOW.md) | 术语生命周期、清洗归并与公共术语表流转规则 |
| **术语底层架构** | [docs/TERMINOLOGY-SYSTEM-DESIGN.md](docs/TERMINOLOGY-SYSTEM-DESIGN.md) | 术语数据库设计与对账机制 |
| **来源映射对齐** | [docs/SOURCE-MAP-AND-PIPELINE-REVIEW.md](docs/SOURCE-MAP-AND-PIPELINE-REVIEW.md) | 块级指纹配对、注号映射与 Markdown 装配规范 |
| **阶段确认规则** | [docs/PHASE-CONFIRMATION-2026-10-19.md](docs/PHASE-CONFIRMATION-2026-10-19.md) | 面板模型选定、授权回执与停机门禁验收 |
| **架构简化报告** | [docs/PIPELINE-SIMPLIFICATION-RESULT-2026-10-19.md](docs/PIPELINE-SIMPLIFICATION-RESULT-2026-10-19.md) | 架构精简成果与故障防御实测 |
| **工作区迁移归档** | [docs/MIGRATION.md](docs/MIGRATION.md) / [docs/MIGRATION-RESULT.md](docs/MIGRATION-RESULT.md) | 独立工作区拆分与旧库盘点方案 |

---

## License

本项目采用 [MIT License](LICENSE) 开源。
