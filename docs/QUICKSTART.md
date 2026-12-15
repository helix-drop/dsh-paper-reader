# 快速上手指南（Quickstart）

本指南帮助你在全新环境中完成 `dsh-paper-reader` 的安装、工作区初始化与启动。你可以根据使用场景选择以下任意一种运行模式：

- **模式 A**：作为 **DSH（DeepSeek Harness）** 插件挂载使用（完整编排会话 + 本地/云端双引擎）
- **模式 B**：脱离 DSH 启动**独立本地 Web 工作台**（界面预览、接口调试、文献库与流水线验证）
- **模式 C**：部署**自托管云同步 & 云端流水线服务**（跨设备同步 + 关机后台跑完整 15 阶段）
- **模式 D**：构建 **Android / 墨水屏移动阅读器 APK**

---

## 1. 环境前置要求

| 依赖 | 最低版本 | 说明 |
|---|---|---|
| **Node.js** | `>= 22.0.0` | 必需（使用内置 `node:sqlite` 与 ES Modules） |
| **Python** | `>= 3.10` | PDF 页面普查、单页渲染、视觉转写与校验脚本所需 |
| **pip 依赖** | 见 `requirements.txt` | `pymupdf`、`pypdfium2`、`pillow`、`requests` |
| **Docker（可选）** | 任意现代版本 | 仅模式 C 使用 Docker Compose 部署时需要 |
| **LinguaGacha（可选）** | macOS 应用 | 本地 CLI 翻译；Linux/Windows 或未安装时可直接使用内置跨平台无头翻译引擎 |

---

## 2. 克隆源码并安装依赖

```bash
git clone https://github.com/helix-drop/dsh-paper-reader.git
cd dsh-paper-reader

# 1. 安装 Node.js 依赖
npm ci

# 2. 安装 Python 依赖（建议使用虚拟环境）
python3 -m pip install -r requirements.txt
```

---

## 3. 初始化独立工作区并体检

本插件遵循**源码与个人数据分离**原则：书籍、论文、SQLite 任务库与 OCR 密钥均存放在独立工作区中，不会污染代码仓库。

```bash
# 使用当前操作系统的默认用户数据目录初始化工作区
npm run init:workspace

# 或指定任意自定义工作区路径
npm run init:workspace -- --dir /path/to/your/paper-reader-workspace
```

默认工作区路径：
- **macOS**：`~/Library/Application Support/DSH/PaperReader`
- **Linux**：`~/.local/share/dsh-paper-reader`（支持 `XDG_DATA_HOME`）
- **Windows**：`%LOCALAPPDATA%\DSH\PaperReader`

初始化完成后运行一键环境体检：

```bash
npm run doctor
# 如使用了自定义工作区：
npm run doctor -- --dir /path/to/your/paper-reader-workspace
```

看到 `✓ 基础环境检查通过！` 即说明环境准备就绪。

---

## 4. 按需选择运行模式

### 模式 A：挂载到 DSH（DeepSeek Harness）宿主

1. 构建或直接本地链接插件包：
   - **本地开发链接**：在 DSH 宿主工作区中通过 `link:` / `file:` 指向本仓库目录；
   - **独立压缩包安装**：先运行 `npm run pack:plugin` 生成 `dist/local-paper-reader-0.1.0.tgz`，再由宿主安装。
2. 在 DSH 的 Cordis 配置（参考 [cordis.patch.yml](../cordis.patch.yml)）中挂载 `@local/paper-reader`：
   ```yaml
   - insert:
       - id: paper-reader
         name: '@local/paper-reader'
         config:
           # 可选：覆盖默认工作区与发布目录
           pipelineWorkspace: /path/to/your/paper-reader-workspace
           workspace: /path/to/your/paper-reader-workspace/papers
           publishRoot: /path/to/your/published-books
           # 非 macOS 或未安装 LinguaGacha 时建议开启内置无头翻译引擎
           headlessTranslation: true
   ```
3. 重启 DSH 后即可在左侧导航看到「双语精读工作台」，模型目录与凭证由 DSH Harness 统一管理。

### 模式 B：脱离 DSH 启动独立 Web 工作台预览

```bash
# 如使用自定义工作区，可通过环境变量指定
PAPER_READER_WORKSPACE=/path/to/your/paper-reader-workspace npm run preview
```

在浏览器访问 `http://127.0.0.1:4173/`，即可体验文献库、任务管理、参数抽屉与双语对照阅读器。

### 模式 C：Docker 一键部署云同步与云端流水线

仓库已内置完整的 `pipeline-runtime/`，无需从本机额外拷贝脚本：

```bash
cd sync-server
cp .env.example .env
# 编辑 .env，填入强随机 SYNC_TOKEN（可用 openssl rand -hex 24 生成）
docker compose up -d --build
```

- 完整云端配置与反向代理指南见 [sync-server/DEPLOY.md](../sync-server/DEPLOY.md)。
- 在 PC 端工作台右上角「云同步」填入服务器地址与 `SYNC_TOKEN` 即可绑定。

### 模式 D：构建 Android / 墨水屏阅读器 APK

- 仓库内置 GitHub Actions 自动构建工作流（`.github/workflows/build-android-apk.yml`），Fork 仓库后在 Actions 页面即可一键触发构建并下载 APK。
- 本地手动构建步骤见 [mobile-app/BUILD-APK.md](../mobile-app/BUILD-APK.md)。

---

## 5. 下一步阅读

- 全部配置项与环境变量：[CONFIGURATION.md](CONFIGURATION.md)
- 独立打包、前端构建与自定义改造：[PACKAGING-AND-CUSTOMIZATION.md](PACKAGING-AND-CUSTOMIZATION.md)
- 15 阶段流水线原理与排障手册：[PIPELINE-MANUAL.md](PIPELINE-MANUAL.md)
