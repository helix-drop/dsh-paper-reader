# 轻量云服务器部署指南

云端服务既可作为超轻量**书库同步服务**（单进程 Node.js，日常内存约 30–50 MB），也可按需开启**云端流水线执行引擎（方案 A）**，让电脑关机后云服务端继续在后台跑转写、术语分析、段落翻译、分包审校并直接发布到云书库。

---

## 方式一：Docker Compose 一键部署（推荐）

内置 Node 24 与 `pypdfium2`，手机/汉王墨水屏点击「查看原 PDF 第 N 页」时可按需秒级渲染单页高清 PNG；内置跨平台无头翻译与审校引擎（无需 macOS LinguaGacha）。

```bash
cd dsh-paper-reader/sync-server
# 生成并写入强随机同步密钥
echo "SYNC_TOKEN=$(openssl rand -hex 24)" > .env
docker compose up -d --build
```

- 查看生成的 Token 与运行日志：
  ```bash
  cat .env
  docker compose logs -f paper-reader-sync
  ```
- 如果你有域名并希望自动启用 HTTPS：
  1. 修改 `sync-server/Caddyfile` 中的域名；
  2. 取消 `docker-compose.yml` 中 `caddy` 服务的注释并运行 `docker compose up -d`。

---

## 开启云端流水线执行（方案 A，可选）

开启后，在 PC 端 DSH 工作台「新增任务」或任意任务详情页中，均可将执行位置切换为 **☁ 云服务端**。所有云端流水线接口均受 `SYNC_TOKEN` 根密钥保护（手机配对设备无权触发）。

### 1. 配置云端 LLM API（任选其一）

- **方式 A（推荐，界面配置）**：先在 PC 端「云同步」完成绑定，再打开处理流水线左下角「**服务设置 → 云端流水线执行引擎**」，勾选启用并添加 OpenAI 兼容 / Anthropic / Gemini 供应商的 Base URL、API Key 与模型列表（点击「测试连通」验证后保存，密钥以 `0600` 权限保存在云服务器 `/data/cloud-pipeline-config.json`）。
- **方式 B（环境变量配置）**：在 `sync-server/.env` 中写入：
  ```bash
  CLOUD_PIPELINE_ENABLED=1
  CLOUD_OPENAI_BASE_URL=https://api.openai.com/v1
  CLOUD_OPENAI_API_KEY=sk-...
  CLOUD_OPENAI_MODELS=gpt-4.1,gpt-4o
  # 可选：Anthropic / Gemini / OCR
  # CLOUD_ANTHROPIC_API_KEY=sk-ant-...
  # CLOUD_GEMINI_API_KEY=AIza...
  # PADDLEOCR_TOKEN=...
  # MINERU_API_KEY=...
  ```

### 2. 如需云端直接转写 PDF（完整 15 阶段）

- Markdown 任务、已转写原文的术语分析 / 段落翻译 / 分包审校与发布**开箱即用**，无需额外依赖。
- 仓库与 Docker 镜像**已内置完整的 `pipeline-runtime/` 脚本**；若需云端直接执行 PDF 视觉转写与文字层提取：
  1. 在 `.env` 中设置 `ENABLE_PDF_PIPELINE=1`（构建镜像时自动安装 `pymupdf` 与 `requests`）；
  2. 重新构建并启动：`docker compose up -d --build`（无需手动拷贝或挂载脚本；仅在需要覆盖自定义脚本时，才需挂载 `./pipeline-scripts:/pipeline-scripts:ro` 并设置 `CLOUD_PIPELINE_SCRIPTS_DIR=/pipeline-scripts`）；
  3. 推荐云主机内存 **2 GB 以上**（无需 GPU，模型与 OCR 均走 API 调用）。

---

## 方式二：直接 Node.js + systemd 运行（无 Docker）

1. 在云主机安装 Node.js 22+（以及可选 `pip3 install pypdfium2 pillow` 用于单页 PDF 渲染，如需云端 PDF 转写再加 `pymupdf`）：
   ```bash
   cd dsh-paper-reader
   npm ci --omit=dev
   ```
2. 启动测试：
   ```bash
   SYNC_TOKEN="你的强随机密钥" PORT=4180 node sync-server/server.mjs
   ```
   （若未传 `SYNC_TOKEN`，首次启动会在 `sync-server/data/sync-token.txt` 自动生成。）
3. 配合现有 Nginx 反向代理（建议设置 `client_max_body_size 0;` 与 `proxy_request_buffering off;` 以支持超大原书 PDF，同时服务端内置 8 MB 分片上传）。

---

## 在 PC 端与移动端接入

1. **PC 端 DSH 插件**：打开文献库右上角「**云同步**」，填入 `https://你的域名`（或 `http://IP:4180`）与 `SYNC_TOKEN`，点击「**立即后台同步**」；如需云端执行流水线，进入「处理流水线 → 服务设置」启用云端引擎即可。
2. **手机 / 汉王 APK**：打开 App「**设置**」Tab，输入电脑端生成的 6 位动态配对码，即可拉取书库并离线精读。
