# 配置与环境变量参考（Configuration）

本仓库不包含任何个人路径、私有密钥或特定用户的本地设置。所有路径与外部能力均通过**插件配置**或**环境变量**注入。

---

## 1. DSH 插件配置项（`cordis.patch.yml`）

在 DSH 宿主中挂载 `@local/paper-reader` 时，`config` 支持以下字段：

| 配置项 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `pipelineWorkspace` | `string` | 平台标准数据目录（见下表） | 文档处理与任务存储根目录（`.pipeline/catalog.sqlite`、脚本与任务产物所在目录） |
| `workspace` | `string` | `<pipelineWorkspace>/papers` 或插件同级 `../papers` | 历史单篇论文 JSON 的只读兼容目录 |
| `publishRoot` | `string` | `<pipelineWorkspace>/publications` | 成品发布根目录（可指向 Obsidian Vault 内的书籍目录） |
| `python` | `string` | 自动探测（优先环境变量，其次系统 `python3`/`python`） | 指定运行 PDF 与校验脚本的 Python 解释器 |
| `linguaGachaCli` | `string` | macOS 默认 `/Applications/LinguaGacha.app/Contents/MacOS/LinguaGacha` | 指定 LinguaGacha CLI 可执行文件路径 |
| `headlessTranslation` | `boolean` | macOS 默认 `false`；其他平台默认 `true` | 设为 `true` 时使用内置跨平台无头翻译引擎（`runtime/headless-translator.mjs`），无需安装 LinguaGacha |

---

## 2. 本地插件与 CLI 环境变量

| 环境变量 | 作用 | 默认行为 |
|---|---|---|
| `PAPER_READER_WORKSPACE` | 指定默认工作区根目录（绝对路径） | macOS: `~/Library/Application Support/DSH/PaperReader`<br>Linux: `$XDG_DATA_HOME/dsh-paper-reader` 或 `~/.local/share/dsh-paper-reader`<br>Windows: `%LOCALAPPDATA%\DSH\PaperReader` |
| `PAPER_READER_PUBLISH_ROOT` | 指定默认发布目录（同时被 `publish-book` 脚本识别） | `<工作区>/publications` |
| `PAPER_READER_PYTHON` / `PYTHON_BIN` | 指定 Python 3 解释器路径 | 自动探测 `/opt/homebrew/bin/python3` → `/usr/local/bin/python3` → `/usr/bin/python3` → `python3` / `python` |
| `PAPER_READER_LEGACY_WORKSPACE` | 可选：旧版工作区迁移路径 | 不设置（禁用遗留回退） |
| `LINGUAGACHA_CLI` | 指定 LinguaGacha CLI 路径 | macOS 默认 `/Applications/LinguaGacha.app/Contents/MacOS/LinguaGacha` |
| `LINGUAGACHA_APP` | 指定 macOS 上点击「打开 LinguaGacha」时的 `.app` 路径 | `/Applications/LinguaGacha.app` |
| `PADDLEOCR_TOKEN` | PaddleOCR API Token（环境变量优先于工作区 `config.json`） | 未配置 |
| `MINERU_API_KEY` | MinerU OCR API Key（环境变量优先于工作区 `config.json`） | 未配置 |
| `AGY_PATH` | 可选：Antigravity CLI（`agy`）可执行路径，用于外部 CLI 审校 | 自动探测 `~/.local/bin/agy`、`/usr/local/bin/agy`、`/opt/homebrew/bin/agy`、`agy` |
| `OPENCODE_BIN` | 可选：OpenCode CLI 路径（用于原生 PDF 桥接能力） | 自动探测 `~/.opencode/bin/opencode`、`/opt/homebrew/bin/opencode`、`/usr/local/bin/opencode` |
| `PAPER_READER_PDF_CHROME` | 可选：导出双语对照 PDF 时使用的 Chrome / Chromium / Edge 路径 | 自动探测系统常见浏览器安装路径 |
| `PORT` | `npm run preview` 本地预览服务端口 | `4173` |

---

## 3. 云同步与云端流水线环境变量（`sync-server/`）

完整模板见 [sync-server/.env.example](../sync-server/.env.example)：

| 环境变量 | 说明 | 默认值 |
|---|---|---|
| `SYNC_TOKEN` | 根同步密钥（保护所有管理、上传与云端流水线接口） | 留空时首次启动自动生成到 `data/sync-token.txt` |
| `PORT` / `HOST` | 监听端口与地址 | `4180` / `0.0.0.0` |
| `SYNC_DATA_DIR` | 云端数据目录（SQLite、书库文件与云配置保存路径） | `sync-server/data`（Docker 中为 `/data`） |
| `MAX_PDF_BYTES` | 单个原 PDF 最大字节限制 | `4 GiB` |
| `ENABLE_PDF_PIPELINE` | Docker 构建参数：设为 `1` 时自动安装 `pymupdf` 与 `requests` | `0` |
| `CLOUD_PIPELINE_ENABLED` | 启用云端流水线执行（也可在前端界面在线开启） | `0` |
| `CLOUD_PIPELINE_WORKSPACE` | 云端流水线任务工作目录 | `<SYNC_DATA_DIR>/pipeline-workspace` |
| `CLOUD_PIPELINE_SCRIPTS_DIR` | 覆盖内置的 `pipeline-runtime/` 目录 | 自动使用仓库内置 `pipeline-runtime/` |
| `CLOUD_OPENAI_BASE_URL` / `CLOUD_OPENAI_API_KEY` / `CLOUD_OPENAI_MODELS` | OpenAI 兼容供应商配置 | 留空 |
| `CLOUD_ANTHROPIC_BASE_URL` / `CLOUD_ANTHROPIC_API_KEY` / `CLOUD_ANTHROPIC_MODELS` | Anthropic 供应商配置 | 留空 |
| `CLOUD_GEMINI_API_KEY` / `CLOUD_GEMINI_MODELS` | Google Gemini 供应商配置 | 留空 |
| `PADDLEOCR_TOKEN` / `MINERU_API_KEY` | 云端 OCR 兜底凭证 | 留空 |

---

## 4. 可选集成说明

### 4.1 OCR 服务（PaddleOCR / MinerU）
视觉转写默认**首轮纯视觉盲读**，仅在模型遇疑难局部区域或全部兜底模型失败时按需调用 OCR：
- **方式 1（推荐）**：在前端工作台「服务设置」中填入密钥，程序以 `0600` 权限写入工作区的 `.kimi-code/skills/fnm-ai-convert/config.json`。
- **方式 2**：通过环境变量 `PADDLEOCR_TOKEN` 和 `MINERU_API_KEY` 注入。

### 4.2 Zotero 联动
- **本地读取（无需密钥）**：安装 Zotero 7，在 Zotero 设置中开启「允许本地其他应用与 Zotero 通信」（监听 `127.0.0.1:23119`）；如需自动读取 Citekey，推荐同时安装 Better BibTeX 插件。
- **标签与状态回写（Web API）**：可在工作台 Zotero 设置面板或 `~/.config/zotero/api.json` 配置 Zotero User ID 与 API Key。

### 4.3 发布到 Obsidian Vault
只需将插件配置 `publishRoot` 或环境变量 `PAPER_READER_PUBLISH_ROOT` 指向你的 Obsidian Vault 目标子目录（例如 `~/Documents/ObsidianVault/Books`）。流水线发布门禁会确保只复制验收后的成品 Markdown、双语版、原 PDF 与实际引用的附件，不污染 Vault。
