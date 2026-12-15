## DSH 现行模型配置规则（2026-10-22）

模型目录、默认模型、推理档位、连接与凭证统一来自 DSH Harness。阅读面板直接读取 sessionController.modelCatalog，程序调用由 llm.prepareCall 执行。任务中的 provider/model 必须保持 DSH 原始标识，不转换为旧别名，不查询或维护独立供应商表，不读取 .worker_env 作为模型凭证来源。转写和体例分析仅依次调用任务中已选择的主模型及兜底。术语与翻译的 LinguaGacha 仅临时连接 DSH，结束后恢复个人配置；独立 profiles 与模型安装命令已停用。审校按同一 DSH 目录执行待审分包。既有成果、预算、记录和任务选择保持不变。下文涉及固定默认模型、API 地址、独立安装命令或自行切换供应商的历史记录仅用于追溯，不再作为 DSH 执行规则。专用 PaddleOCR 与 MinerU 文档识别服务不属于可选对话模型目录。

# lingua/ — LinguaGacha 翻译流水线（agent 操作手册）

本手册写给执行翻译任务的 AI agent。用户不亲自操作，所有步骤都应可以照本手册无人值守完成。
读完本手册即可干活，无需再考古 LinguaGacha 源码——关键机制都已实测并记录在文末。

## 0. 两个主入口

```bash
cd <PIPELINE_WORKSPACE>
./translate-book <书名>
./publish-book <书名> --title <中文书名>
```

`translate-book` 完成应用固化配置、收集全文 md、调用 CLI 翻译、译后校验和生成双语对照产物。`publish-book` 在校验通过后把纯译文、双语版和原文 PDF 发布到 Obsidian。双语对照版是标准翻译流程的必做产物。
`<书名>` 是 `Book/` 下的目录名（含空格需引号）。`translate-book` 退出码为 0，表示翻译及校验均已通过；退出码为 1，表示仍有硬性问题，必须读 `check_report.md` 并完成修复。完整路线见 §4。

发布必须遵守[Obsidian 发布范围](../AGENTS.md#obsidian-发布范围强制)：只交付阅读成品及实际引用的附件，不复制工作目录；构建、审校、校验记录和备份全部留在项目内。发布后检查文件清单及附件引用，检查记录不得写入 Vault。

## 1. 前置检查（每次开跑前）

1. **GUI 未运行**：`pgrep -x LinguaGacha` 应无输出。GUI 在跑时配置写入会被拒绝
   （GUI 退出时会覆盖配置文件），先退出 GUI 再跑。
2. **API key 可用**：跑翻译/分析前，建议先用小样本文本跑一遍 `LinguaGacha --cli analyze|translate`
   并检查日志 `~/LinguaGacha/log/app.*.log` 无 `401 Request blocked by upstream provider`。
   若当前激活模型 key 失效，**必须先询问用户**再切换其他（可能产生额外费用的）通道。
3. **书已转写完**：`Book/<书名>/ai_convert/book/<标题>/` 下有 `*-full.md` 全文文件。
   没有此目录的书要么还没转写完，要么目录不标准（用 `--input-dir` 指定，见 §3）。
4. **源语言可确定**：`Book/<书名>/ai_convert/book_analysis.json` 的 `language` 字段
   （fr/en/de…）会被自动读取；缺失时必须显式 `--source FR` 等。

## 2. 固化配置（profiles）

翻译前 translate-book 默认执行 `lingua/lg-config apply academic-default`，
保证每次运行的模型与参数可复现，不依赖 GUI 里上次留下的状态。

默认 profile `academic-default` 使用 OpencodeGo 订阅通道的 deepseek-v4-flash；
`mimo-flash` / `mimo-pro` 使用 MiMo API 直连（api.xiaomimimo.com，mimo-v2.6-flash/pro，
thinking 显式开启，块 2000、上文 3 行、温度 0.3，与 academic-default 对齐；
模型条目由 `lingua/lg-config install-mimo` 安装，key 取环境变量 MIMO_API_KEY，
缺省读 `.kimi-code/skills/fnm-ai-convert/.worker_env`）；
`grok47` 使用 xAI Grok 4.7（api.x.ai，复用 opencode 的 xAI OAuth 登录态，
见 §2.4 的实测参数与凭证注意点）；
`codex-gpt56-luna-max` 使用 Codex 的 ChatGPT 订阅通道，分块为 2000 token；
`opencode-gpt56-luna-high`、`opencode-gpt56-luna-xhigh` 和 `opencode-gpt56-luna-max` 使用
OpenCode 的 ChatGPT 订阅通道；high 与 xhigh 分块为12000 token，max 分块为4000 token。xhigh 的单次请求时限为1800秒。各 profile
均携带3行上文，temperature 为0.3。临时换用
`--model <模型名>`，模型名可用 `lingua/lg-config models` 查看。

`lg-config` 是配置读写的唯一入口（直接改 json 容易踩 GUI 覆盖和备份缺失的坑）：

```bash
lingua/lg-config show                 # 当前激活模型 + 全局参数摘要
lingua/lg-config models               # 全部模型条目（key 打码）
lingua/lg-config use <模型名>          # 切换激活模型
lingua/lg-config apply <profile>      # 应用 lingua/profiles/<名>.json
lingua/lg-config set k=v              # 改全局项，如 preceding_lines_threshold=5
lingua/lg-config set-model <模型名> threshold.input_token_limit=3000
lingua/lg-config install-mimo [flash|pro]   # 安装 MiMo v2.6 模型条目（缺省两个都装）
lingua/lg-config install-xai [模型id]       # 安装 xAI Grok 条目（缺省 grok-4.7，token 复用 opencode 登录态）
lingua/lg-config restore              # 恢复最近一次自动备份
```

每次写入自动备份到 `~/LinguaGacha/userdata/config.json.bak-<时间戳>`（保留 10 份）。
新增 profile：在 `lingua/profiles/` 加一个 json，字段为 `note` / `activate_model_name` /
`global`（顶层键值）/ `model_overrides`（按模型名深合并）。

### 2.1 使用 ChatGPT 订阅运行 GPT-5.6 Luna

`lingua/codex_subscription_adapter.py` 在本机开放 OpenAI 兼容端点，把 LinguaGacha 的
`/v1/chat/completions` 请求转换成 `codex app-server` 调用。Codex 负责 ChatGPT 登录、
访问令牌刷新、模型发现和订阅额度统计；适配器不读取或保存 OAuth token。默认只监听
`127.0.0.1:8765`，本地接口 key 为 `codex-local`。

首次使用前确认 `codex login status` 显示 `Logged in using ChatGPT`，退出 LinguaGacha GUI，
然后安装模型条目并启动端点：

```bash
cd <PIPELINE_WORKSPACE>
lingua/lg-config install-codex-adapter
python3 lingua/codex_subscription_adapter.py
```

适配器优先调用 ChatGPT 桌面应用内置的 Codex，因为它与桌面模型目录同步；若该文件不存在，
才调用 PATH 中的 `codex`。启动日志必须列出 `gpt-5.6-luna`。另开终端执行健康检查：

```bash
curl -sS http://127.0.0.1:8765/health
curl -sS http://127.0.0.1:8765/v1/models \
  -H 'Authorization: Bearer codex-local'
```

正式翻译时显式选择订阅 profile：

```bash
./translate-book <书名> --profile codex-gpt56-luna-max
```

| 项目 | 固化值 |
|---|---|
| LinguaGacha 模型名 | `Codex-gpt-5.6-luna-max` |
| 发送给适配器的别名 | `gpt-5.6-luna-max` |
| Codex 实际模型 | `gpt-5.6-luna` |
| 推理强度 | `max` |
| 并发数 | `1` |
| 请求超时 | `900` 秒 |

Codex agent运行时会附带固定提示和工具定义，极短实测请求的输入统计仍约为一万 token；
相同前缀通常可以命中服务端缓存，但订阅额度和长文本吞吐仍需先用小样本评估。该通道若出现
模型不可用，应先更新 ChatGPT 桌面应用或 Codex CLI，不要改读 `~/.codex/auth.json`，也不要
把 ChatGPT access token写入 LinguaGacha 配置。

### 2.2 使用 OpenCode 的 ChatGPT 登录运行 GPT-5.6 Luna

`lingua/opencode_subscription_adapter.py` 提供另一个 OpenAI 兼容端点。它调用 OpenCode，
由 OpenCode 管理 ChatGPT OAuth 登录和令牌刷新。适配器不读取或保存 bearer token。它为每次
请求建立临时项目，使用精简的 translator agent，并禁用全部工具，避免附带 Codex agent 的
大段固定提示。默认只监听 `127.0.0.1:8768`，本地接口 key 为 `opencode-local`。

首次使用前在 OpenCode 中完成 OpenAI 登录，并确认模型目录包含 `openai/gpt-5.6-luna`：

```bash
opencode auth list
opencode models openai
cd <PIPELINE_WORKSPACE>
lingua/lg-config install-opencode-adapter high
python3 lingua/opencode_subscription_adapter.py
```

另开终端检查端点，并以 high 强度开始翻译：

```bash
curl -sS http://127.0.0.1:8768/health
curl -sS http://127.0.0.1:8768/v1/models \
  -H 'Authorization: Bearer opencode-local'
./translate-book <书名> --profile opencode-gpt56-luna-high
```

| 项目 | 固化值 |
|---|---|
| LinguaGacha 模型名 | `OpenCode-gpt-5.6-luna-high` |
| 发送给适配器的别名 | `gpt-5.6-luna-high` |
| OpenCode 实际模型 | `openai/gpt-5.6-luna` |
| 推理强度 | `high` |
| 并发数 | `1` |
| 请求超时 | `900` 秒 |

需要 max 强度时执行 `lingua/lg-config install-opencode-adapter max`，并使用生成的
`opencode-gpt56-luna-max` profile。max 使用4000 token分块和1800秒请求时限；实测 max 的单批
推理可能超过900秒，不能沿用 high 的时限。
OpenCode 的事件统计把可见文本与推理 token 分开；适配器
按 OpenAI Chat Completions 习惯，将两者合计为 `completion_tokens` 交给 LinguaGacha 记录。

### 2.3 OpenCode 通道的完整使用方法

OpenCode 适配器与翻译任务应在两个终端中分别运行。适配器进程必须在术语分析和正式翻译的
整个期间保持运行；终端关闭后端点随之停止，不会留下常驻服务。

| 终端 | 用途 | 命令 |
|---|---|---|
| A | 启动本地 OpenAI 兼容端点 | `cd <PIPELINE_WORKSPACE> && python3 lingua/opencode_subscription_adapter.py` |
| B | 检查端点 | `curl -sS http://127.0.0.1:8768/health` |
| B | 查看适配器模型 | `curl -sS http://127.0.0.1:8768/v1/models -H 'Authorization: Bearer opencode-local'` |
| B | 安装或更新 high 模型条目 | `lingua/lg-config install-opencode-adapter high` |
| B | 安装或更新 xhigh 模型条目 | `lingua/lg-config install-opencode-adapter xhigh` |
| B | 安装或更新 max 模型条目 | `lingua/lg-config install-opencode-adapter max` |

新书先用 high 做术语分析，整理术语表后再翻译：

```bash
cd <PIPELINE_WORKSPACE>

./translate-book "<书名>" --source EN --target ZH \
  --profile opencode-gpt56-luna-high --analyze

python3 lingua/curate_glossary.py --book "<书名>"

./translate-book "<书名>" --source EN --target ZH \
  --profile opencode-gpt56-luna-high
```

需要更强推理时，只替换 profile；不要修改适配器源码或读取 OpenCode 的认证文件：

```bash
./translate-book "<书名>" --source EN --target ZH \
  --profile opencode-gpt56-luna-max
```

`--source` 可以省略，但前提是 `ai_convert/book_analysis.json` 已记录源语言。正式翻译会自动
加载 `Book/<书名>/glossary.json`。若已有人工修订的术语表，`curate_glossary.py` 默认拒绝
覆盖；只有明确需要重新生成时才加 `--force`。

确认模型确实返回内容时，应查看当天的 `~/LinguaGacha/log/app.YYYYMMDD.log`。成功请求包含
`source=engine-worker`、任务耗时、文本行数、输入消耗、输出消耗，以及逐行 `SRC` / `DST`
对照。只有 SSE 心跳而没有 `engine-worker` 记录，不能算作成功返回。

```bash
rg '"source":"engine-worker"' ~/LinguaGacha/log/app.YYYYMMDD.log \
  | tail -n 3 | cut -c1-320
```

| 用量字段 | 含义 |
|---|---|
| 输入消耗 | LinguaGacha 提示、术语、上文、本批原文及 OpenCode agent 的输入 token |
| 输出消耗 | 可见输出 token 与 Luna 推理 token 的合计 |
| 订阅额度 | ChatGPT 订阅没有提供 token 到剩余额度的换算接口，日志数据只能用于任务间比较 |

2026-08-01 实测参考：《Mental Health in China》英文原文约 73,958 词。Luna-high 正式术语
分析使用 193,493 个输入 token 和 83,727 个输出及推理 token；正式翻译使用 135,045 个输入
token 和 147,630 个输出及推理 token，9 次请求全部成功，模型处理时间约 44 分 53 秒。

LinguaGacha 0.110.0 使用 `model_selection` 分别记录翻译、分析和代理模型。
`lg-config` 同时兼容较旧版本的 `activate_model_id`，不应手工写入任一字段。

### 2.4 使用 xAI Grok 本地适配器

`lingua/xai_subscription_adapter.py` 监听 `127.0.0.1:8769`，供 LinguaGacha 和 DSH 普通会话共用。使用 OpenAI Chat Completions 协议，保留流式输出、工具调用、图片与推理参数。启动后不立即调用生成模型，登录态在实际请求前检查。

```bash
lingua/lg-config install-xai-adapter
python3 lingua/xai_subscription_adapter.py
```

`install-xai` 保留为兼容别名，现在同样写入本地地址和 `xai-local` 占位凭证。模型条目不再保存短期 OAuth 令牌。适配器使用 OpenCode 的 xAI 登录态，临近过期时刷新并保存轮换后的刷新凭证；并发请求串行刷新，保护其他账号条目。认证失败只刷新并重试一次，额度与服务错误不自动重发生成请求。刷新凭证失效时停止请求并提示在 OpenCode 重新登录，不能自动绕过重新认证。

DSH 启动时复用或启动 xAI 与 OpenCode 本地适配器。普通模型列表提供 xAI 本地通道；转写 worker 的原有角色限制保持不变。维护入口在阅读面板的服务设置中，主任务面板不展开全部维护项。

- **实测参数（2026-10-02，Napoleon 后记 FR→ZH 驱动）**：grok 4.7 推理常开，
  默认档思考 token 约为可见输出的 30 倍，单块 9–11 分钟，默认对齐配置
  （块 2000 + 超时 600）会连续超时；`reasoning_effort` 参数有效（low 档
  直连思考量降为默认的 ~1/40）。profile `grok47` 固化了实测工作配置：
  **`reasoning_effort=low`、块 1000、超时 1800、上文 3 行、温度 0.3**——
  后记 19 行 4 块零失败共约 5.6 分钟（默认档 33.5 分钟），且对照原文
  质量不降（low 档是唯一译对 *a priori*→"乍看如此" 的版本；塞纳河/
  道德上/自由意志论/条件式等考点与默认档全对持平）。默认档仅当
  low 档在某本书上露出质量破绽时再回退使用。
- **定位**：质量分全场最高（术语精确、句法语义保留完整）。low 档
  速度进入可用区间（单块 1–2 分钟，整章约 6 分钟），可作高质量主力
  候选；但注意 token 一小时一续，全书级任务需先重装 token。

## 3. translate-book 完整参考

```
translate-book <书名> [选项]
  --source <码>          源语言（默认自动读 book_analysis.json；FR/EN/DE/…，ALL 表示混合）
  --target <码>          目标语言（默认 ZH）
  --glossary <文件>      术语表（默认自动挂 Book/<书名>/glossary.json，如存在）
  --input-dir <目录>     分章 md 所在目录（目录结构不标准时用，如 Dialogue avec l'insensé）
  --profile <名|none>    跑前应用的配置 profile（默认 academic-default；none = 不动配置）
  --model <模型名>       跑前切换激活模型（在 profile 之后生效）
  --pre-replacement <文件>        译前替换规则（送模型前清洗原文，默认无）
  --post-replacement <文件|none>  译后替换规则（默认引号统一 presets/post_replacement_zh_quotes.json）
  --analyze              术语分析模式：只提取术语候选，不翻译
  --dry-run              打印将执行的 CLI 命令，不改配置、不产生 API 消耗
```

产物结构（**用户约定：交付物一律是拼装好的全文 md，不给分章**——因此翻译对象
就是 `*-full.md` 单文件，骨架/目录/章标题在上下文中一起翻译，跨章上下文连续。
全文的脚注 ID 是章节前缀式 `[^c001-1]`，天然无跨章冲突；若手头只有旧的分章译文，
拼装时必须把各章 `[^N]` 重写为 `[^c00i-N]` 再连接，否则脚注 ID 跨章碰撞）：

```
Book/<书名>/translation/
  _src/            # 本次送翻的全文快照（*-full.md，每次重建）
  ZH/              # 纯译文（与 _src 同名同行数）
  ZH_bilingual/    # 双语对照版（脚注合并为同条：译文为主、原文缩进续行）
  analysis/        # --analyze 模式的术语候选导出
  check_report.md  # 译后校验报告
```

### 3.1 双语文件契约

| 层级 | 标准路径 | 内容归属 | 更新规则 |
|------|----------|----------|----------|
| 流水线产物 | `Book/<书名>/translation/ZH_bilingual/<原文件名>-full.md` | 由 `_src` 原文和 `ZH` 译文逐行合成 | 每次校验可以重建，不在这里直接编辑 |
| Vault 纯译文 | `<发布目录>/<中文书名>/<中文书名>.md` | 中文阅读版 | 重新发布时更新 |
| Vault 双语版 | `<发布目录>/<中文书名>/<中文书名>.bilingual.md` | FNM Notes 双栏视图的独立编辑版 | 首次发布创建；以后默认保留，只有 `--replace-bilingual` 才替换 |

Vault 双语版允许与纯译文及流水线产物中的中文内容不同。插件中的就地编辑只写入 Vault 双语版，不回填 `ZH/` 或 `ZH_bilingual/`。旧式 `<中文书名>-对照.md` 以及名称不匹配的 `*.bilingual.md` 不再作为标准文件名；首次发布发现唯一旧文件且尚无标准文件时，发布脚本复制旧文件完成迁移，同时保留旧文件。存在多个候选时停止发布，等待人工确认。

## 4. LinguaGacha 翻译与发布路线图

```mermaid
flowchart TD
    A[Book 中已有转写完成的全文文件] --> B{本书术语表是否已经核定}
    B -- 否 --> C[translate-book 术语分析]
    C --> D[curate_glossary 整理候选]
    D --> E[人工核对高频术语和冲突项]
    E --> F[生成本书 glossary.json]
    B -- 是 --> F
    F --> G[translate-book 正式翻译]
    G --> H[应用 profile 和模型配置]
    H --> I[重建 translation 下的原文快照]
    I --> J[LinguaGacha CLI 翻译全文]
    J --> K[生成 translation/ZH 纯译文]
    K --> L[校验并重建双语产物]
    L --> M[生成 check_report 和 ZH_bilingual]
    M --> N{check_report 是否没有红叉}
    N -- 否 --> O[修复问题译文]
    O --> L
    N -- 是 --> P[publish-book 发布]
    P --> Q[更新 Vault 纯译文和原文 PDF]
    P --> R{Vault 双语版是否已经存在}
    R -- 否 --> S[从 ZH_bilingual 创建双语版]
    R -- 是 --> T[保留 Vault 中的独立编辑版]
    R -- 明确要求替换 --> U[replace-bilingual 覆盖双语版]
    S --> V[FNM Notes 双栏阅读和就地编辑]
    T --> V
    U --> V
    V --> W[编辑只写 Vault bilingual 文件]
```

路线中的命令和产物如下。术语分析是新书的标准环节；已有经过人工核定的 `Book/<书名>/glossary.json` 时，可以直接进入正式翻译。

| 阶段 | 命令或入口 | 主要输入 | 主要输出 | 完成条件 |
|------|------------|----------|----------|----------|
| 转写检查 | 检查 `Book/<书名>/ai_convert/book/<标题>/` | `*-full.md` | 可供翻译的全文文件 | 至少存在一个全文文件，源语言可以确定 |
| 术语分析 | `./translate-book <书名> --analyze` | 全文文件、术语提示词 | `translation/analysis/glossary.json` | LinguaGacha 确实返回术语候选 |
| 术语整理 | `python3 lingua/curate_glossary.py --book <书名>` | 术语候选、master 术语表 | `Book/<书名>/glossary.json` 和整理报告 | 高频术语与冲突项已经人工核对 |
| 正式翻译 | `./translate-book <书名>` | 全文文件、本书术语表、profile | `translation/_src/`、`translation/ZH/` | CLI 完成全部翻译任务 |
| 校验与双语生成 | `translate-book` 自动调用 `check_translation.py` | `_src/` 与 `ZH/` | `check_report.md`、`ZH_bilingual/` | 红叉为零，警告已经逐条判断 |
| 问题修复 | 按 §5 修复后重跑 `check_translation.py` | 问题原文和译文 | 更新后的报告及双语产物 | 报告恢复为可发布状态 |
| 发布 | `./publish-book <书名> --title <中文书名>` | `ZH/*-full.md`、`ZH_bilingual/*-full.md`、原文 PDF | Vault 中的纯译文、双语版和 PDF | 发布脚本门禁通过 |
| 双栏编辑 | FNM Notes | Vault 中的 `<中文书名>.bilingual.md` | 独立修改后的双语版 | 只保存当前双语文件，不回写翻译管线 |

发布脚本在写入前检查 `translation/check_report.md`、`ZH/*-full.md` 和 `ZH_bilingual/*-full.md`。报告含有红叉，或任一全文文件缺失时，脚本立即停止。纯译文每次发布都会更新，并自动校正目录锚点。原文 PDF 存在时一并复制。另有锚点唯一性门禁：两个全文文件中脚注定义 id 重复（分章产物拼接的特征）即拒绝发布。

Vault 双语版首次发布时取自 `ZH_bilingual`。以后再次发布，脚本默认保留插件中的独立编辑内容。只有用户明确要求重置双语版时，才使用下面的命令：

```bash
./publish-book <书名> --title <中文书名> --replace-bilingual
```

中文书名以译文采用的正式书名为准。无法确定时，应在发布前向用户确认，避免产生错误目录和重复文件。

## 5. 失败处置

- **check_report 有 ❌**：不要整本重跑（CLI 每次都是全新任务，整本重跑 = 全部重新计费）。
  先用 `lingua/repair_footnotes.py prepare <工作目录> --book <书名>` 分诊：
  编号错位（数量一致）的行会被机械回填，只有真正丢标记的行才导出重翻。
  **已知模型缺陷（deepseek-v4-flash，2026-07 Napoleon 实测）**：
  1. 脚注定义行 `[^N]: …` 会系统性丢失行首 `[`（输出 `^N]:`），重翻也复现——
     直接机械修复（`^N]:` → `[^N]:`），不要浪费重翻；
  2. 超长行（>1500 字符）尾部可能被截断（连带吞掉行尾脚注标记），重翻同样复现——
     需要人工/agent 对照原文补译缺失尾部，拼回后重跑校验；
  3. 引注方括号（如 `[1809/2005]`）可能被改写，随手一并修复。
- **小量级修复优先人工**：`prepare` 导出 ≤10 行（尤其只是脚注错位、缺标记、尾部截断）时，
  由 agent 直接对照原文手工修改译文即可，**不要调用模型重译**。模型重翻既费钱又极可能复现同样的截断/错位；
  只有批量或行数较多时才走单文件 CLI 重译。
- **CLI 输出布局**：`--input` 传目录时，译文会落在 `<output-dir>/<输入目录名>/` 子目录下
  （translate-book 已自动摊平到 `ZH/`；手动单文件重翻时输出直接在指定目录）。
- **零散行重翻**：把问题文件单独送翻到临时目录，替换后重新跑校验：
  ```bash
  /Applications/LinguaGacha.app/Contents/MacOS/LinguaGacha --cli translate \
    --input "Book/<书名>/translation/_src/<问题文件>.md" --output-dir /tmp/lg_retry \
    --source-language <码> --target-language ZH \
    --prompt lingua/prompts/翻译提示词.txt \
    --text-preserve lingua/presets/text_preserve_markdown.json \
    --post-replacement lingua/presets/post_replacement_zh_quotes.json
  cp /tmp/lg_retry/<问题文件>.md "Book/<书名>/translation/ZH/"
  python3 lingua/check_translation.py --src-dir "Book/<书名>/translation/_src" \
    --dst-dir "Book/<书名>/translation/ZH" \
    --report "Book/<书名>/translation/check_report.md" \
    --bilingual-dir "Book/<书名>/translation/ZH_bilingual"
  ```
- **CLI finished 带 error**：通常是网络/额度问题。检查对应通道（OpencodeGo 订阅额度、
  阿里云余额），换 `--profile quality-qwen` 或 `--model` 走另一通道重跑。
- **模型请求返回 `401 Request blocked by upstream provider`**：当前 API key 被上游拒绝，
  不是 LinguaGacha bug。先查看日志 `~/LinguaGacha/log/app.*.log` 确认错误；如确认 key 失效，
  **向用户索要新 key 后再继续**，切勿在未告知用户的情况下切到按量付费通道。
- **analyze 输出空 glossary**：若日志中所有请求都返回 401/0 token，说明 API 未真正调用，
  解决 key/通道问题后重跑 analyze 即可，不要直接跳过术语表进入翻译。
- **配置被改乱**：`lingua/lg-config restore`。
- **GUI 正在运行**：退出 GUI 后重跑（脚本只警告不阻塞，但配置应用会失败）。

## 6. 资源文件格式（agent 需要生成/修改时）

四类资源共用同一 JSON 结构（也接受 .xlsx）：

```json
[{ "src": "...", "dst": "...", "info": "备注", "regex": false, "case_sensitive": false }]
```

- **术语表 glossary**：`src` 原文术语、`dst` 定译名、`info` 类型标注（理论概念/人名/著作文本…）。
- **译前/译后替换 pre/post-replacement**：字面替换；`regex: true` 时 `src` 按正则、`dst` 可用 `\1` 反向引用。
- **文本保护 text-preserve**：`src` **永远按正则**编译（giu 标志，`regex` 字段无效）。
  行首/行尾命中的保护段发送前摘除、译后回贴；行中命中的用于译文一致性校验。
  现行规则 `presets/text_preserve_markdown.json` 保护：`[^c001-1]` 式脚注标记、`#` 标题前缀、`>` 引用前缀。
- **提示词（已固化，勿改）**：`prompts/翻译提示词.txt` 与 `prompts/术语提示词.txt`
  是用户提供的两套提示词的逐字固化版，为本流水线的**唯一权威版本**，每次翻译/分析自动挂载。
  未经用户明确指示，agent 不得改写其内容。（历史来源是 `~/Linguagacha*.rtf`，仅作存档，不再参与流程。）
  2026-08-02 用户明确指示修订：`翻译提示词.txt` 新增"忠实优先 + 通顺自然"两条原则
  （译文忠实原文意思、不得为通顺改写原意；按中文语法特征调整语序等，冲突时以忠实为准）。

## 7. 关键事实（v0.110.0 补充实测，2026-08）

- CLI 入口：`/Applications/LinguaGacha.app/Contents/MacOS/LinguaGacha --cli translate|analyze`。
  参数只有 input/output-dir/两个语言码 + 五个资源文件（prompt/glossary/pre/post-replacement/text-preserve），
  **无模型与生成参数旗标**——那些全在配置文件里。
- 配置真身：`~/LinguaGacha/userdata/config.json`。
  **`~/LinguaGacha/config.json`（根目录）是旧版遗留，新版不读，勿参考勿修改**（里面还有明文 API key）。
- CLI 不继承 GUI 里保存的资源预设，资源必须显式传参（translate-book 已处理）。
- MD 逐行翻译：每行一个条目、行序不变、图片行与代码块自动排除、输出纯译文——
  因此原/译文可按行号一一对应，check_translation.py 和双语对照都建立在这个不变量上。
- stdout 是 JSONL 事件流（started/progress/finished），stderr 是人读日志；
  translate-book 已把进度渲染成可读行。
- 两份配置里的 API key 均为明文，任何输出/文档中引用配置时必须打码。

## 8. 问题登记簿（实测踩坑 → 固化对策）

2026-07 Napoleon 全书实战（deepseek-v4-flash，FR→ZH，2211 行）发现的问题及其固化位置。
新问题按同样格式追加登记。

| # | 问题 | 固化对策 | 所在 |
|---|---|---|---|
| 1 | 脚注定义行 `[^N]:` 系统性丢行首 `[`（输出 `^N]:`），重翻复现 | prepare 阶段机械补 `[`，不送重翻 | repair_footnotes.py |
| 2 | 超长行（>1500 字符）尾部被截断，重翻复现 | 校验器"疑似截断"检测（长度比+句数，阈值按语料自标定）；命中后须对照原文人工/agent 补译 | check_translation.py |
| 3 | 引注方括号数字被改写（`[1809/2005]`→`[1809年` / `[1809]`） | 校验器"引注数字串"检测（只比 ≥3 位数字，`[1800]→[1800年]` 不误报） | check_translation.py |
| 4 | Obsidian 双链 `[[目标]]` 被翻译 → 断链 | 文本保护规则原样保留 + 校验器 ❌ 级检测；需中文显示用 `[[目标\|译名]]` 别名 | text_preserve_markdown.json + check_translation.py |
| 5 | 术语分析器垃圾候选：介词当人名（de→德）、裸年份、二字缩写误伤常词（AN/an）、人名碎片 | 整理工具黑名单+词频过滤+碎片检测；异常新类型回填 STOPWORDS | curate_glossary.py |
| 6 | 分析器错译需跨书统一（délire→妄想、monomanie→单狂、folie→疯癫 等） | 敲定的译名回填 master 工作副本，后续书目自动继承 | glossaries/master_academic.json |
| 7 | 脚注编号错位（`[^6][^7]`→`[^5][^6]`） | prepare 阶段按原文序列机械回填 | repair_footnotes.py |
| 8 | CLI 把输入目录名保留为输出子目录 | 跑完自动摊平到 `ZH/` | translate-book |
| 9 | 编辑括号 `[lui]`、`[...]` 被译文消化 | 属正常翻译，校验器明确不检查（避免噪音淹没真问题） | check_translation.py |
| 10 | 译文比原文少最后一个空行（writer 不写尾空行）→ 假性行数不一致 | 校验器读入时对两侧做尾空行归一化 | check_translation.py |
| 11 | `[footnote-158]\1` 页脚注块前缀被模型吞掉（Dialogue 5 处） | 文本保护规则原样保留 + 并入 ❌ 级脚注 parity 检查 | text_preserve + check_translation.py |
| 12 | 整行漏翻（罕见：Dialogue 867 条目中 2 行原样返回） | "疑似未翻译" ⚠️ 捕获；正文行须人工/agent 补译，书目引用行保留原文属正常 | check_translation.py |
| 13 | 修辞性感叹被逐字直译（« et quelles archives » → "是什么样的档案啊"） | **实测非温度问题**：0.3/0.7/服务端默认产出相同直译，1.3 反而语句崩坏——温度 0.3 维持不动。**用户决定（2026-07-18）：不改提示词，维持现状**，此类个案由用户发现后逐句修正即可 | 已定案 |
| 14 | API key 失效导致 `401 Request blocked by upstream provider`，analyze/translate 都失败 | 跑前先用小样本文本验证；若 key 失效，向用户确认新 key 或授权切换模型后再继续 | §1 前置检查 |
| 15 | 超长行（>2000 字符）模型完全跑题/丢脚注，不只是尾部截断（Heidegger 2734 行中 L891、L2948 整句译文与原文无关） | 对 >2000 字符行单独人工/agent 重新翻译并拼回；必要时先拆行再译（需保持行数对齐） | 人工/agent 修复 |
| 16 | 模型把脚注标记里的 hyphen `-` 输出成 em-dash `—`（如 `[^c010—131]`） | 译后批量正则替换：`\[\^c(\d+)[\u2014—](\d+)\]` → `[^c$1-$2]` | 译后处理 |
| 17 | 少量脚注错位/截断行反复调用模型重译，既费钱又复现同样错误（post-revolutionary 仅 5 行却重跑两次模型均未解决） | 小量级修复（≤10 行）直接由 agent 人工对照原文修改译文；不调用模型重译 | §5 失败处置 |
| 18 | 二次修订通道（review-gemini 等模型润色轮）的四类系统性风险（2026-08-07 Dialogue avec l'insensé 348 条修订逐条复核实测）：①**擅自改术语表定译**——异化者←精神错乱者(aliéné)、偏执狂←单狂(monomanie)、人格解体←人格分裂(dédoublement)、病原学治疗←病因治疗、痴呆状态←白痴状态(idiotisme)、疯人院←收容所(asile)、精神病学家←精神病医师(aliéniste)、谵妄←妄想(délire) 等被成批改错；②**批注/合并残渣混入正文**——"（或：…）""应改为…""人我们""这那些"等修订批注留在成品里；③**语义反转/弱化**——双重否定被改出反义、关键状语（"后来居上""永别""中产生"）被改丢；④**源头轮漏译带"请补充"占位流入终稿**（第六章 11 行整段法文未译） | **交付前必须对修订队列逐条复核，禁止抽检**：全部修订 diff 逐条过，凡改动涉及术语表条目的对照 glossary 裁定；复核修复后必须重跑 `check_translation.py --bilingual-dir`（自动重建 ZH_bilingual）并重建对照 PDF，不能只改 ZH 就发 | 本节流程 |
| 19 | 分章双语产物直接拼成单文件，脚注 id 全文冲突（Napoleon 双语版 7 个 `[^1]` 互撞，2026-08-31 发现） | 校验器新增"脚注完整性"❌ 级检查（定义 id 重复/标记缺定义）；publish-book 发布前锚点唯一性门禁 | check_translation.py + publish-book |
| 20 | 双语版目录 `[[#译文]]`/`[[#原文]]` 两行并存且都断链（章标题合并为"译文 \| 原文"后原链接失配） | build_bilingual 把成对目录链接合并为指向合并标题的单条 `[[#译文 \| 原文]]` | check_translation.py |

### 8.1 二次修订后的强制收尾流程（Dialogue 2026-08 定案）

任何一轮模型二次修订 apply 之后、交付/发布之前，按此顺序执行，缺一步都不算完成：

1. **逐条复核**：修订队列全读（不抽检），裁定每类改动——模型改错的术语/语义改回，批注残渣清除，漏译补译。
2. **重跑校验**（同时重建对照版）：`python3 lingua/check_translation.py --src-dir _src --dst-dir ZH --report check_report.md --bilingual-dir ZH_bilingual`，确认 ❌ = 0，⚠️ 逐条人工判断（书目脚注保留原文、目录锚点属正常误报；"疑似截断"必须对照原文核实，不能当误报跳过——L117 真截断就是靠它揪出的）。
3. **重建对照 PDF**：`python3 bilingua-vertical-pdf/build_dual_pdf.py ...`（不带 `--revisions`），抽验 PDF 文本里已知问题词为 0（如 `pdftotext` 后 grep 残留占位符/错译术语）。
4. **Vault 同步**：纯译文 md 正常更新；已有 `.bilingual.md` 保留独立编辑内容，确认需要重置后才使用 `publish-book --replace-bilingual`；对照 PDF 按修订结果更新，同时清理项目目录里过时的旧 PDF。

## 9. 翻译模型实测对比（2026-10-02，Napoleon 后记）

完整记录（逐段对照原文的考点判定表、产物索引、复现命令）见
`lingua/bench/napoleon-postambule-20261002/REPORT.md`。蒸馏结论：

- **主力候选**：`grok47`（Grok 4.7 low 档）与 `mimo-pro` 并列——后记均约 5–6 分钟、
  校验全绿。Grok low 准确性全场最高（唯一译对 *a priori*），但 OAuth token
  旧直连配置每小时需更新令牌；本地适配器现已自动刷新，重新认证仍需用户完成。mimo-pro 用 API key 运维最省事，全书成本约 ¥5。
- **不可用**：`mimo-flash`（语义反转 + 术语表定译不守，学术书禁用）；
  `gemma-4-31b`（单点质量尚可但免费档 ~55 min/章、间歇 500，只配做疑难句仲裁）。
- **流水线价值实测**：术语表/上下文修掉了 flash 裸翻的 délire、日期、sectorisation
  错误和 pro 裸翻的 désaliéniste 错误，但拦不住差模型的语义反转——
  流水线放大好模型，救不了差模型。
- **Grok 推理档位**：推理常开，默认档思考量 ≈ 可见输出 30 倍（块 2000+超时 600 必挂）；
  `reasoning_effort=low` 提速 6 倍且实测质量不降，已固化进 `profiles/grok47.json`。
- MiMo 计费注意：**思考 token 计入输出计费**（pro 的思考约为可见译文 3–4 倍，
  占全书成本大头）。
