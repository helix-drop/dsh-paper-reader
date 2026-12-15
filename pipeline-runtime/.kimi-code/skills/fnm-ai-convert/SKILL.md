---
name: fnm-ai-convert
description: >
  AI-driven PDF → Obsidian Markdown with footnotes/endnotes.
  Vision-first: AI reads PDF page images and transcribes directly to Markdown.
  OCR (PaddleOCR/MineRU) serves as fallible reference and content-moderation
  fallback. Pipeline: 5 phases with gate checks.
type: prompt
whenToUse: >
  当用户要求转换PDF书籍为Markdown、执行AI转写流水线、处理书籍脚注/尾注时。
  触发词: "convert book", "AI convert", "ai pipeline",
  "process book with ai", "用ai转换", "ai转书"
---
## DSH 现行模型配置规则（2026-10-22）

模型目录、默认模型、推理档位、连接与凭证统一来自 DSH Harness。阅读面板直接读取 sessionController.modelCatalog，程序调用由 llm.prepareCall 执行。任务中的 provider/model 必须保持 DSH 原始标识，不转换为旧别名，不查询或维护独立供应商表，不读取 .worker_env 作为模型凭证来源。转写和体例分析仅依次调用任务中已选择的主模型及兜底。术语与翻译的 LinguaGacha 仅临时连接 DSH，结束后恢复个人配置；独立 profiles 与模型安装命令已停用。审校按同一 DSH 目录执行待审分包。既有成果、预算、记录和任务选择保持不变。下文涉及固定默认模型、API 地址、独立安装命令或自行切换供应商的历史记录仅用于追溯，不再作为 DSH 执行规则。专用 PaddleOCR 与 MinerU 文档识别服务不属于可选对话模型目录。


# FNM AI Convert: PDF → Obsidian Markdown

## Obsidian 发布约束

遵守[项目发布规则](../../../AGENTS.md#obsidian-发布范围强制)。所有构建、转写、审校、校验及备份均在项目目录完成。只逐项发布验收后的阅读成品与最终 Markdown 实际引用的附件，禁止复制整个工作目录；脚本、中间稿、日志、缓存、审校记录、校验说明和备份不得进入 Vault。PDF 已嵌入的图片若仍受 Markdown 引用，必须保留。发布后核对文件清单与附件链接，验收记录留在项目目录。

## 当前默认：两轮交付，可选一次有新证据的补救（2026-09-10 用户批准）

默认使用 `scripts/bounded_chapter.py BOOK --chapter CHAPTER`。保留原有正文／注释v2 JSON、完整Worker规格、书型分流、OCR注号预扫描、页级审计、章节引用与定义对账、内容覆盖、段落衔接、来源与版本检查，以及原装配器和Markdown检查。两轮上限只约束模型生成及修复，不限制程序检查，不移除原检查项目。

运行前先保存OCR应急底稿。第一轮按原流程生成正文与注释，之后集中运行检查；第二轮只处理有问题的页面，再运行相同检查。每页的所有模型处理共用两次预算；已有转写视为第一轮成果，最多再修复一次。API拒答、超时和失败也消耗预算，禁用内部自动重派、未经任务配置的模型切换、OCR后再SPOTCHECK等隐藏调用。任务配置的最多两个兜底模型除外：它们在同一次页预算内、主模型失败后依次尝试，不另计轮次；只有主模型与已配置兜底全部失败才 OCR 抄写，已选定的视觉页不会因后续传输或解析失败被替换。独立视觉复核如另行调用也必须计入同一预算，默认控制器不再另派审核模型。

合格章节仍由原 `assemble_chapter.py` 装配，保留正常段落、注释及FNM sidecar。到达上限仍有问题时，全部检查结果保留为未通过，在独立目录导出待核查稿及被选择的正文／注释JSON；只有缺少可用结构化转写的页面才使用OCR应急文本。不能删除错误记录、假定检查通过或覆盖源书已有合格成果。输出位于 `ai_convert/delivery/chapter_CHAPTER/output/`，质量状态与交付状态分开记录。默认MiMo模型请求总时限600秒；其他provider未配置时限时使用120秒，命令行`--timeout`可覆盖。重复运行完成的同一任务默认不追加模型调用。

第二轮对已有内容采用局部纠正：按段落与注释定义记录OCR异文及来源版本，对齐不足时标为证据不足。相同OCR副本不增加独立票数；OCR多数意见不能自动覆盖转写。模型一次返回互相独立的改动组，每组使用原有程序门禁检查，拒绝新出现的阻断问题，保留其他有效改动。段落和注释没有出现在改动组中时原样保留。异页注释没有对应图像时不能改写；仅完全相同且已无引用的重复定义允许合并。注释页以及检查已发现缺文、缺少定义、段落结构或跨页衔接异常的正文页，第二轮继续使用原有完整Worker规格修复，不缩减为局部替换。局部Worker临时发现当前操作不能安全表达的问题时记录未解决；是否补救按下述第三轮条件决定。

交付目录同时保留逐处OCR比较、模型原始响应、各改动组的取舍及原因。程序检查通过只表示原有程序检查通过，不等于逐字正确。OCR与模型均无可用文字时，交付对应原页图像及缺失说明，不能仅输出空白或伪造文字；原页也缺失时明确记录无法恢复该页。第二轮故障仍保留已有正文和注释，缺少结构化文字时才使用OCR。

此前新增的 `bounded_convert.py` 降为OCR应急导出工具，不再承担默认转换。下文原有可靠规范继续适用；其中无限重派、未通过就不断修复和持续追加审核的旧描述受本节两轮上限约束。OCR准备及程序检查不计模型轮次，Phase 0/1/2的输入准备流程不变。


## 局部改字证据与写入恢复

局部修复逐组检查改字，整页 Worker 候选采纳时再检查一次。候选目录继承原 PDF 的路径和摘要，页面必须能按相同参数渲染成与转写输入逐像素一致的图像。仅可读、可见、无栅格图像、无已知 OCR 来源标记的原生文本可用于确定性核对；文件不明确、页面不匹配、乱码、隐藏文字或依赖不可用时，记录证据不可用，继续原可靠处理路径。原生文本不直接生成或改写正文。

核对只否决有唯一上下文支持的明确改字矛盾。周边引号样式和换行连字符可归一化，但不能据此判断被归一化掉的改字。上下文不足、重复或两种内容均无明确支持时记录不确定，不把缺少证据当作修改错误。OCR一致意见仍是辅助信息，不能代替原文证据。模型与OCR共同识别错误且没有可靠原文证据时，程序检查不能证明逐字正确。

结果分别记录已纠正、部分纠正、明确保留、不确定、候选拒绝和请求或处理失败。有效保留必须对应已读取图像及当前区域摘要，不将它计为请求失败，也不仅因同一OCR差异再提供补救建议；原有结构性问题继续阻断，内容版本变化后旧保留决定失效。

第二轮和第三轮共用写入事务，写入前备份正文、注释、预扫描和审计记录。部分写入失败或中断后恢复旧版本；内容已提交但状态尚未记录时，恢复程序识别已完成的提交。请求次数不会因回滚或重启补回。以上核对均不增加模型请求。

## 可选第三轮

默认两轮流程保持不变。需要补救时，在同一个交付目录使用 `--rescue-plan PLAN.json`，不要新建任务目录重置次数。`output/rescue_options.json` 列出当前可补救的问题、输入散列及可用的补充原页。计划必须指定schema_version=1、chapter、page、input_hashes、issue_ids、evidence及具体reason；evidence从available_evidence选择一至两项，内容为page与sha256。

控制器只接受当前仍存在的问题及此前没有送入该页请求的新原页图像。本实现支持本章相邻页和相关注释原页；同图副本、换模型、改提示词均不构成新增证据。明确拒答、认证故障或已经两次请求失败时，不继续补救。缺少条件、证据版本变化或任一参与页预算耗尽时继续交付原成果。

第三轮开始前保留两轮结束的交付快照。目标页及此次读取的补充页均在请求前持久化计次，每页累计最多三次，失败和中断同样消耗次数；补充页只提供证据，不据此重写其他页正文。第三轮请求时限最多120秒，沿用原完整Worker或局部修复路径及全部检查，结束后仅检查和导出，不追加审核或第四轮。`--checks-only` 永远不会启动补救。交付状态与质量状态仍分别记录。

## 最高优先级规则（硬约束，必须严格遵守）

> **逐章逐页处理原则**: 必须按章节逐一、按页逐一进行。
> 绝不允许编写自动化脚本批量处理。每一页都必须由多模态 Worker 亲眼读页面图片转写。
> 一页完成，验证通过，才能下一页。一章完成，门禁通过，才能下一章。
> **允许花费很长的时间，但绝不允许牺牲精细程度。**

> **精确转写原则**: AI 转写必须**逐字逐句忠实于原文**。
> 不允许改写、润色、翻译、概括、省略。看到什么写什么。
> 任何偏离原文的输出都是错误——即使"读起来更通顺"也不行。

> **内容完整性原则**: 移除操作只允许用于页眉、页脚、页码等噪声。
> 正文和脚注/尾注内容绝不允许删除——处理不了 = 保留 + 标注 `[?]`，绝不移除。

> **硬门禁原则**: 每一步都有程序检查，不通过门禁绝对不能继续。
> 程序说有问题，就必须停下来修复。不能抱着"先往下走回头再修"的想法。
> 每页写完都必须验证。注号分歧进入独立视觉复核，未解决前不得通过章末验收。

> **角色铁律（编排者 / Worker 分离）**: 编排者负责长上下文调度，**永不直接产出 body/notes JSON**；
> Phase 3 转写通过 **worker_call.py 直接调 API** 完成（默认 provider 与模型以脚本配置为准；禁止 Agent 工具派发 P3 任务）；
> Phase 0/1/2/4 的观察类任务仍通过 Agent 工具派给子 Agent 完成。
> Worker 交付失败 → 缩小批次重派；同一任务连续失败 3 次 → 停下向用户报告。
> **绝不允许以"Worker 不可靠"为由，退化为从 OCR 文本程序化构建内容 JSON**——
> 那正是本 skill 的前身项目失败的原因。唯一许可的例外通道见下方《OCR 重建协议》。
>
> **编排者禁止用 Edit 改 body/notes 的内容**：Edit 通道**只**允许改纯标志与豁免元数据
> （`kind`、`continues_from_prev`、`continues_to_next`、`metadata.issues` 等；**严禁手改 `paragraph_summary`**，程序会自动复算并绑定 `deterministic_summary_v1` 回执）。
> 在 DSH `reading-document` 宿主中，外部脚本执行由 `document_pipeline` 统一托管（不开放直接 Bash 调用）：原页核实后的正文文字、注号与跨页注释定义修补必须调用 `document_pipeline` 的 `source_edit` 或 `note_continuation` 自动生成 `worker_audit.jsonl` 加密回执，绝不手工无回执增删/改写正文段落或注释定义。
> （实测教训：文本模型编排者凭直觉直接 Edit body/notes 删段改字会破坏字节级审计指纹链并触发硬阻断。）

> **B面完整转发原则**: 每个 phase 文件分 A面（编排者流程）与 B面（Worker 规格）。
> Phase 0/1/2/4 派单时必须将对应 B面全文原封不动嵌入 Agent 工具的 prompt。
> Phase 3 的 B面由 worker_call.py 自动提取并适配为 API prompt，编排者无需手动转发。
> **禁止概括、改写、节选 B面**。skill 中 A面/B面 内容有重复是有意设计，不是冗余。
> 例外（确定性选段，非概括）：B面中以 `<<<SPEC_IF <条件> BEGIN/END>>>` 标记的块由
> worker_call.py 按 book_analysis 的确定性字段整块取舍（逐字保留或整块不发）——
> `per_page_bottom` 同页封闭约束仅脚注书发送；`hints` 仅本批有 prescan 提示时发送；
> `vertical` 竖排规则仅 writing_direction=vertical 时发送；`cjk` CJK 脚注特征仅
> language=zh 时发送；未知条件或字段未知一律保留（fail-safe）。**编排者与任何
> LLM 均不得手工取舍**。另有 `<<<BOOK_PROFILE>>>` 注入点：worker_call 用
> book_analysis.worker_profile 的书级体例文本原样替换（无该字段则整块消失），
> 位置在零容忍禁忌清单之后——书级事实是数据，不构成规格分叉。

---

## 宿主映射表（多宿主兼容）

本 skill 同时兼容 **Kimi Code** 与 **opencode** 两个宿主。本文与 phase 文件中的
工具名词是抽象名词，按下表映射到所在宿主的具体工具；除下表差异外，两宿主的
流程、规则、门禁**完全一致**：

| 抽象名词 | Kimi Code | opencode |
|---------|-----------|----------|
| Agent 工具（子代理派发） | Agent 工具 | task 工具（子代理名 `observer`，定义在 `.opencode/agent/observer.md`） |
| Read 工具（读文件/读图） | Read / ReadMediaFile | read |
| Write 工具 | Write | write |
| Edit 工具 | Edit | edit |
| Bash 工具 | Bash | bash |
| 事前拦截层（harness_guard） | `~/.kimi-code/config.toml` hooks（手动安装，见 `.kimi-code/AGENTS.md`） | `.opencode/plugin/harness-guard.ts`（项目内自动加载） |

- 观察 Worker：Kimi Code 中是 Agent 工具派出的子 Agent（继承 k2.7-code，原生多模态）；
  opencode 中是 `observer` 子代理（minimax-m3，原生多模态）。
- Phase 3 的 worker_call.py 直接调 HTTP API，与宿主无关，两边行为完全相同。

---

## OCR 重建协议（唯一许可的 OCR 构建通道）

"绝不从 OCR 程序化构建内容"的**全部例外只走这一条通道**。任何 OCR 重建必须
同时满足五条，缺一即违规（与前身项目的死因同类）：

0. **底本可支撑**（前置条件，worker_call 已自动把关）：重建靠"OCR 上标 → `[^N]` 锚点"
   + 引擎的脚注分区。若该页 OCR **既无任何上标、`footnotes`/`fnBlocks` 又全空**，
   重建产不出一个 marker，还会把脚注文字并回正文——**复制它本要修的那个缺陷**。
   `_ocr_rebuild_viable()` 对 `per_page_bottom` 书做此检测，不合格即拒绝重建并
   保留 flag（尾注书不受影响，其定义在独立页上）。
   > 实测（2026-07-19 民困愁城 ch001）：p37 的自动 OCR 重建把注释续文并进正文，
   > **并且整块正文丢失**。竖排 CJK 书 paddle/mineru 对页底脚注既丢上标又不分区。
   > 这类"文字在、分类错"的页应改用 `reclassify_footnote.py` 重分类，而非重建。

1. **前置**：该页/该条目已有 **≥2 次视觉转写尝试失败**（重派计数含跨模型核对；
   worker_call 审计器路径 = 首次转写 + 1 次带修复附注的视觉重试）。
   正文/注释捏造类维持更严的 **3 次**（见 Phase 3 §3.A4）。
2. **出处**：重建文本必须逐句可溯源到 OCR 底本（raw_pages_mineru / paddle）
   或 PDF 原始页。允许修正肉眼可辨的 OCR 错字（如 `ne`→`né`），**禁止**改变
   句子结构、补充 OCR 中没有的词句、编造任何内容。
3. **复核**：重建后必须重跑 verify，similarity ≥ 0.70（低于则写明理由
   `similarity_waived`）；审计器路径必须紧跟跨模型 SPOTCHECK 看图复核。
4. **留痕**：该页/条目 metadata.issues 写
   `"ocr_rebuilt: <原因>, attempts=<N>, source=<mineru|paddle|pdf>"`；
   ocr_rebuild_page.py / spotcheck_page.py 自动写 worker_audit.jsonl。

各场景（编者注定义缺失、捏造确认、体量漏转、审计器降级）均引用本协议，
不得另开条件。

---

## 混合调度架构（编排者 / Worker）

本 skill 使用两种 Worker 调度方式，按 Phase 分工：

| Phase | 调度方式 | 原因 |
|-------|---------|------|
| **Phase 3**（转写） | **worker_call.py** 直接调 API（默认 MiMo API + mimo-v2.6-flash，thinking开启；Kimi 仍可作为显式 provider 核对） | P3 任务量最大（每章 20+ 批次），Agent 工具串行阻塞 + Worker 自发探索导致 4 小时/章；API 直调 1-2 分钟/批 |
| **Phase 0/1/2/4**（观察） | **Agent 工具**派子 Agent | 任务少（每 phase 2-4 批），Agent 工具的探索开销可接受 |

| 角色 | 实现方式 | 职责 | 禁止 |
|------|---------|------|------|
| **编排者 (Orchestrator)** | 主 Agent | 读 skill、切分任务、调用 worker_call.py / 组装 Agent prompt、运行全部脚本与门禁、验证、装配、调度修复 | 直接产出 body/notes JSON；从 OCR 程序化构建内容 |
| **P3 Worker** | worker_call.py → MiniMax / Kimi / xAI API | 读页面图片（base64）、按 B面规格转写正文/提取注释、输出 JSON | 运行 verify / gate_check / assemble |
| **观察 Worker** | 子 Agent（Agent 工具） | 读页面图片（Read 工具）、按 B面规格观察/报告、用 Write 工具写 JSON | 运行 verify / gate_check / assemble；编写批量脚本 |

**P3 Vision 机制**: worker_call.py 默认将页面 PNG 编码为 base64，随 API 请求直接发送（非 `muse-ember*` 模型一律走单页 PNG `images` 路径，不受 `--input-mode pdf` 影响）。**仅当使用 `muse-ember*` 模型且开启 `--input-mode pdf` 时**，`pdf_batch_planner.py` + `bounded_chapter.py` 才启用按体例分层的原 PDF 切片多页批（整章优先 → `toc_subsections` 贪心装箱 → 空白/节末 ±2 页吸附均分；`no_notes` 30/35p/32K、`latin` 25/30p/30K、`cjk/vertical` 8/10p/20K、`notes` 3–4p/24K），落盘前自动执行跨页漂移/合拼检测（`detect_pdf_batch_page_drift`，漂移段不占预算直接回落单页 PNG），首轮有效页免受常规扫描 OCR 噪声误触发二轮重跑，仅阻断/严重失配/漂移页强制走单页 PNG 补跑。编排者只需提供页号，脚本自动处理输入加载、B面提取、prompt 构建、JSON 解析（含 `strict=False` 与引号感知抽取容错）和落盘。

**观察任务 Vision 机制**: 子 Agent 通过宿主内置的 Read 工具（见宿主映射表）直接读取 PNG 图片。

**P3 调度参数**（worker_call.py）:

1. 默认 provider 为 **mimo**（MiMo API 直连，mimo-v2.6-flash，thinking开启，body 与 notes 均适用；2026-09-24 起）。重派一律沿用原转写 provider/model（查 `worker_audit.jsonl`）。
2. MiniMax-M3 支持多图 batch，body/notes 每批 **≤ 3 页**；声明了更小 batch_size 的 provider 会自动降批。
   可用 `--batch-size N` 显式覆盖。
3. **仅尾注型书**（chapter_end / book_end / mixed 的数字尾注）notes 与 body 分开调用
   （`worker_call.py notes` 预收集 → `worker_call.py body`）。
   **脚注型书（per_page_bottom）只跑 body**：页底定义由 BODY Worker 同批产出
   （notes_definitions），一次转写同出正文与注释，**绝不派 notes 任务**。
4. 支持并行模式 `--parallel N`，多路同时发 API 请求（批首页衔接自动以上一页 OCR 末行补充）
5. 默认串行推进：worker_call **每批落盘后自动跑单页 verify**（`--no-batch-verify` 可关），
   BLOCKED 即停止派发；修复后用 `--resume` 续跑（跳过已通过 verify 且有 audit 记录的页）
6. 同一任务连续失败 2 次 → 可切 `--provider kimi` 或 `--provider xai` 核对 1-2 次；仍失败 → 停止或 OCR fallback
7. **绝不静默改道为 OCR 构建**（跨模型核对流程详见 Phase 3 A面）
8. worker_call.py 写入 `edits/notes/chapter_NNN.json` 时**按 `source_page` 替换**：重跑某页 notes 会自动删除该页旧定义，再写入新结果。
9. `--note-location` 与 `--anchor-scheme` 不传时自动读 book_analysis.json（权威来源，
   note_numbering=per_page 自动得到页前缀方案——裸 [^N] 撞号事故已在生产实测过）；
   显式传参才覆盖。

**观察任务派单参数**（Agent 工具）:

1. 每批 ≤ 8 页
2. 派单前自检：prompt 中不得存在未替换的 `{占位符}`
3. prompt = B面全文 + 填好的任务参数模板

**B面清单**（六个 Worker 规格块，全部以 `<<<WORKER_SPEC_* BEGIN/END>>>` 标记包裹）：

| 标记名 | 所在文件 | 用途 |
|--------|---------|------|
| `WORKER_SPEC_P0_VISION` | phase0 | TOC 页确认提取（T1）、章首页验证（T2） |
| `WORKER_SPEC_P1_SAMPLING` | phase1 | 采样页版面观察（五问） |
| `WORKER_SPEC_P2_NOTESCOUT` | phase2 | 尾注区章边界侦察 |
| `WORKER_SPEC_P3_NOTES` | phase3 | 尾注定义预收集 |
| `WORKER_SPEC_P3_BODY` | phase3 | 逐页正文转写（主任务） |
| `WORKER_SPEC_P4_SPOTCHECK` | phase4 | 页面图 vs 装配 md 抽验 |

---

## 双模式架构（每页处理模式，由 Worker 执行）

```
┌─────────────────────────────────────────────────────────────┐
│  每一页的处理决策 [Worker]                              │
│                                                     │
│  1. 用 Read 工具读页面图片                              │
│  2. 尝试 Vision Direct 转写                          │
│     ├─ 成功 → 用转写结果 + OCR 交叉验证               │
│     └─ 被审核拦截 → 切换 OCR Fallback                │
│         ├─ 读 OCR 文本                               │
│         ├─ 生成 edit JSON                            │
│         └─ apply 得到该页 markdown                   │
│  3. 输出该页 markdown 片段                           │
└─────────────────────────────────────────────────────┘
```

| 模式 | 触发条件 | 数据源 | 输出 |
|------|---------|--------|------|
| **Vision Direct（主路径）** | 默认 | PDF 页面图片 | AI 直接转写的 Markdown |
| **OCR Fallback（审核降级）** | 内容审核拦截 / 无法输出完整原文 | OCR 文本（底本）+ 页面图片 | AI 在 OCR 底本上直接修改 → Markdown |

> **OCR 文本在两种模式下都用于交叉验证**——Vision Direct 的转写结果必须
> 与 OCR 文本对比，确认无遗漏、无幻觉、无改写。

---

## Pipeline Architecture（门禁式 Phase 流程）

```
Phase 0 — Setup (OCR + TOC + Images)
  │  产物: raw_pages.json, toc.json, page_images/
  │  门禁: gate_check.py <book> --phase 0
  ▼
Phase 1 — Book Analysis
  │  产物: book_analysis.json
  │  门禁: gate_check.py <book> --phase 1
  ▼
Phase 2 — Chapter Segmentation
  │  产物: chapters.json
  │  门禁: gate_check.py <book> --phase 2
  ▼
Phase 3 — Per-Chapter Transcription  ← 最耗时（逐章逐页）
  │  产物: chapters/NNN/NNN.md, logs/NNN_page_log.json
  │  章间门禁: gate_check.py <book> --phase 3 --chapter NNN
  │  全部完成: gate_check.py <book> --phase 3c
  ▼
Phase 4 — Verify + Export
     产物: verify_report.txt 与 chapters/ 均保存在项目内；仅按发布清单复制阅读成品
     全书收尾: finalize_book.sh → ai_convert/book/<书名>/（索引 + 章文件 +
     必产出全书单文件 <书名>-full.md：目录头 + 按章序拼接，见 Phase 4 §4.5.1）
```

### 强制规则

1. **不允许跳步**: Phase N 门禁不通过，不能做 Phase N+1
2. **Phase 3 逐章处理**: 一章完成 → 过章间门禁 → 再做下一章
3. **Phase 3 逐页处理**: worker_call.py 每批 ≤ 3 页，逐页读图转写
4. **禁止自动化转写**: 编排者与 Worker 都不可编写批量转写脚本；
   编排者绝不从 OCR 文本程序化构建 body/notes JSON
5. **OCR 交叉验证**: Vision Direct 结果必须与 OCR 对比
6. **规格唯一来源**: B面规格只存在于本 skill 的 phase 文件中。
   **禁止在书目录下生成任何 spec 分叉文件**（如 `ai_convert/phases/*.md`）——
   曾导致 Worker 读到过期 schema 全部验证失败。发现遗留分叉必须删除（Phase 0 检查）
7. **B面原文转发**: 观察任务 Agent prompt = B面标记间全文（一字不改）+ 填好的参数模板；P3 由 worker_call.py 自动提取 B面
8. **golden/ 是评测禁区**: 书目录下的 `golden/` 是人工校对的评测对照，
   编排者与 Worker **绝不读取**
9. **scripts/ 只读**: 编排者**不得修改** skill 的 `scripts/` 下任何脚本。
   普通书籍转写遇到脚本 bug 时报告；用户明确授权维护脚本时，可修改并运行真实页回归测试
10. **门禁硬检查（provenance + 报告清零）**: 章间与出口门禁自动验证
    (a) 每个 body JSON 都能在 `worker_audit.jsonl` 找到出生记录
    （worker_call / ocr_rebuild / spotcheck 自动写入；手写内容无记录 → BLOCKED；
    全章零记录仅当列入 `provenance_baseline.json`——人工授权的遗留章清单——
    才降为 WARNING，否则 BLOCKED）；
    (b) 上一章的 `similarity_report/` 与 `actions/` 文件已处理清空
    （核查 waive/修复后重跑 verify 即自动删除）。任一不满足不能进入下一章
11. **账本只读**: `worker_audit.jsonl`、`raw_pages*.json`、
    `provenance_baseline.json` 对编排者只读（hooks 拦截一切直写/重定向/内联
    python 写入）——伪造出生记录或 OCR 底本 = 旁路整个防线，定性同伪造内容
12. **修复链演练**（维护者规则）: 新增或修改修复链脚本
    （ocr_rebuild / spotcheck / resymbol 等）后，必须用真实页端到端演练一次并
    核对 audit 记录——从未被触发过的安全网视同不存在
    （实测教训：spotcheck 的模板 bug 潜伏至首次真实调用才暴露）

### Phase 文件索引

| Phase | 文件 | 核心职责 |
|-------|------|---------|
| 0 | [`phases/phase0_setup.md`](phases/phase0_setup.md) | OCR 双引擎、TOC 视觉识别、PNG 提取 |
| 1 | [`phases/phase1_analysis.md`](phases/phase1_analysis.md) | 书籍类型、note_location、语言、页眉模式 |
| 2 | [`phases/phase2_segmentation.md`](phases/phase2_segmentation.md) | 章节边界、尾注页范围、层级标题 |
| 3 | [`phases/phase3_transcription.md`](phases/phase3_transcription.md) | Vision Direct 转写 + OCR Fallback + 脚注处理 |
| 4 | [`phases/phase4_verify_export.md`](phases/phase4_verify_export.md) | OCR 交叉验证、脚注完整性、输出到文件夹 |

---

## 分类：工具 / 数据源 / 产物

### 工具（程序脚本）

所有工具都在 `.kimi-code/skills/fnm-ai-convert/scripts/`：

| 脚本 | 职责 | 调用时机 |
|------|------|----------|
| `worker_call.py` | **P3 Worker 调度**：直接调 MiMo API（默认 mimo-v2.6-flash，base64 图片 + B面 prompt）→ JSON 输出 + audit log；支持 `--provider` / `--model` / `--batch-size` 覆盖 | Phase 3 所有 BODY/NOTES 任务 |
| `harness_guard.py` | **Hook 守卫**：拦截编排者越权（读图片、写 body/notes JSON、Agent 派 P3） | PreToolUse hooks |
| `page_json_schema.py` | 定义 BODY_PAGE_SCHEMA + CHAPTER_NOTES_SCHEMA（v2）+ LEGACY（v1兜底） | 被`verify_page_json.py`导入 |
| `verify_page_json.py` | **逐页 + 章级硬校验**：schema、anchor 唯一性、裸上标、跨页断词、body↔notes 对账、**双 OCR 交叉验证**、**尾注跨页截断启发式检测** | 每页写完、每章末必跑 |
| `marker_prescan.py` | **marker 预扫描校准**：OCR 候选 vs 权威集合，三指标判定双通路 | Phase 3 每章 NOTES 预收集后（仅尾注型书） |
| `assemble_chapter.py` | **章装配**：读 body+notes+book_analysis → 按 book_type 渲染 md | 每章 Phase 3 末跑 |
| `finalize_chapter.sh` | **收尾单命令**：verify → assemble → 章间 gate | 每章收尾必用 |
| `gate_check.py` | **阶段门禁**：检查上游产物完整性 | 每个Phase入口 |
| `paddle_ocr.py` | 调用 PaddleOCR API | Phase 0 |
| `mineru_ocr.py` | 调用 MineRU API | Phase 0 |
| `visual_toc.py` | 扫描 TOC 候选页，渲染 PNG | Phase 0 |
| `extract_page_images.py` | PDF → 每页 300 DPI PNG 图片 | Phase 0 |
| `read_chapter_pages.py` | 提取章节 OCR 文本，双 OCR 对照 | Phase 3 每章开始 |
| `apply_corrections.py` | 可选批量全局纠错 | Phase 4 |
| `verify_output.py` | 装配后 md 质量扫描 | Phase 4 |
| `assemble_book.py` | **整书装配**：书级检查（章齐全/页连续/报告清零）→ 目录索引 + 按序章文件 + **必产出全书单文件 full.md**（目录头 + 章序拼接，anchor 按章命名空间化） | Phase 4 全书收尾 |
| `finalize_book.sh` | **全书收尾单命令**：gate 3c → verify --all → verify_output → assemble_book | 全部章完成后 |

---

### 数据源（输入）

| 类型 | 位置 | 用途 |
|------|------|------|
| **原始输入** | `Book/<BookName>/<BookName>.pdf` | 唯一原始输入 |
| **PaddleOCR 底本** | `Book/<BookName>/raw_pages_paddle.json` | 主底本 + 交叉验证 |
| **MineRU 对照** | `Book/<BookName>/raw_pages_mineru.json` | 交叉验证 |
| **页面图片** | `Book/<BookName>/ai_convert/page_images/` | **AI视觉转写的主数据源** |

---

### 产物（输出）

| 阶段 | 产物 | 位置 |
|------|------|------|
| **Phase 0** | `toc.json` | `ai_convert/` |
| **Phase 1** | `book_analysis.json` | `ai_convert/` |
| **Phase 2** | `chapters.json` | `ai_convert/` |
| **Phase 3** | 逐页 body JSON | `ai_convert/edits/body/` |
| **Phase 3** | 章 notes JSON | `ai_convert/edits/notes/` |
| **Phase 3** | 章节 Markdown | `ai_convert/chapters/` |
| **Phase 4** | 验证报告 | `ai_convert/verify_report.txt` |
| 全程 | 审计账本（append-only，编排者只读） | `ai_convert/worker_audit.jsonl` |
| 全程 | 遗留章授权清单（人工写入，编排者只读） | `ai_convert/provenance_baseline.json` |
| 全程 | 无源产物隔离区（被定性为来路不明的文件移入此处备查，命名 `<原名>.spurious-<类型>`） | `ai_convert/quarantine/` |

---

## 环境注意事项

### 代理 / VPN 直连要求

所有国内 API（MineRU、PaddleOCR）必须**直连**，不得经过代理。

### 混合调度架构（宿主通用）

- Phase 3 通过 **worker_call.py** 直接调 API（与宿主无关），支持以下 provider：
  - **deepseek**（备选）：`https://api.deepseek.com/v1`（OpenAI 兼容），模型 `deepseek-flash`
  - **mimo**（默认）：`https://api.xiaomimimo.com/v1`，默认 `mimo-v2.6-flash`，可显式指定 `mimo-v2.6-pro`；thinking开启，600秒
  - **openai**：`https://chatgpt.com/backend-api/codex`（responses/SSE），模型 `gpt-5.6-luna`，复用 opencode 登录态的 OpenAI OAuth（自动刷新写回 auth.json）
  - **kimi**：`api.kimi.com/coding/v1`，模型 `kimi-k2.7-code`（兼作审核拒收回落通道）
  - **gemini**：AI Studio OpenAI 兼容端点，模型 `gemini-3.5-flash-lite`
  - **xai**：`api.x.ai/v1`，模型 `grok-4.5`（复用 opencode 登录态自动刷新；仅作跨模型裁判，不做主转写）
  - ~~minimax~~（订阅 2026-08 到期不续，条目存档）、~~opencode_go~~（2026-08-05 暂时移除，恢复时在 PROVIDERS 补回条目即可）
- API Key 存放在 `.kimi-code/skills/fnm-ai-convert/.worker_env`（git 不追踪）
- Phase 0/1/2/4 仍使用 Agent 工具派子代理（Kimi Code：子 Agent 继承 k2.7-code；
  opencode：`observer` 子代理 = minimax-m3），均原生多模态
- **harness 防护**（可选）：`harness_guard.py` 拦截编排者越权行为。
  Kimi Code 经 `~/.kimi-code/config.toml` hooks（手动安装，详见 `.kimi-code/AGENTS.md`）；
  opencode 经项目内 `.opencode/plugin/harness-guard.ts`（自动加载，无需安装）

### opencode 宿主注意事项

- 配置在项目根 `opencode.json`：编排者默认 `volcengine-anthropic/kimi-k2.7-code`，
  observer 子代理 `volcengine-openai/minimax-m3`（`attachment: true` 已声明）
- 编排者模型的 `limit.output` 勿超过 16384——opencode 会在配置值上放大 max_tokens，
  32768 会被 ark 端点（上限 32768）拒绝
- ark 是国内端点，须绕开本机代理：把 `ark.cn-beijing.volces.com` 加入 NO_PROXY，
  或以 `env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY` 启动 opencode
- 子代理只能经 task 工具派发；`opencode run --agent observer` 会回落主 agent
- task 派单时，必须在 `prompt` 参数中**原文保留** `<<<WORKER_SPEC_* BEGIN/END>>>` B面全文，
  并在调用描述中显式指定 `agent: observer`。自然语言描述如"读取图片转写"会被 opencode 主 agent
  误解为直接执行或 fallback，导致第一次派单失败或触发 harness 拦截。标准格式见下。

**opencode 观察任务标准派单格式（以 Phase 1 采样为例）**：

```text
用 task 工具派给 observer 子代理，参数如下：
- agent: observer
- prompt: 以下字符串原文（含 WORKER_SPEC 标记，不得截断）：

<<<WORKER_SPEC_P1_SAMPLING BEGIN>>>
…B面全文…
<<<WORKER_SPEC_P1_SAMPLING END>>>

【任务类型】P1 — 采样页版面观察
【书目录】<PIPELINE_WORKSPACE>/Book/ExampleBook
【本批页面】15,16,17,18,19
【页面图片】
<PIPELINE_WORKSPACE>/Book/ExampleBook/ai_convert/page_images/page_015.png
<PIPELINE_WORKSPACE>/Book/ExampleBook/ai_convert/page_images/page_016.png
…
【输出文件】<PIPELINE_WORKSPACE>/Book/ExampleBook/ai_convert/worker_out/sampling_batch1.json
```

### 依赖

```bash
pip install pypdfium2 requests jsonschema
# 系统工具：pdfinfo (poppler)
```

### 模型能力要求

- Phase 3: worker_call.py 直接调 MiMo API（默认 `mimo-v2.6-flash`，thinking开启），base64 图片随请求发送；`gpt-5.6-luna`（openai）、`kimi-k2.7-code`、`gemini-3.5-flash-lite`、`grok-4.5`（xai，仅裁判）等仍可通过 `--model` / `--provider` 显式调用
- Phase 0/1/2/4: 子 Agent 通过 Read 工具读取 PNG 图片（模型原生多模态支持）
- **不走任何外部视觉 API 或 MCP vision**

---

## 常见错误

| 错误 | 检测信号 | 处置 |
|------|---------|------|
| 编排者从 OCR 程序化构建 JSON | md 出现断词残留、跨页硬断段 | 停止，删除产物，回到 worker_call.py 逐页视觉转写 |
| P3 用 Agent 工具而非 worker_call.py | harness_guard 拦截 / 耗时过长 | 改用 worker_call.py 命令 |
| 观察任务 Agent prompt 含未填占位符 | Worker 处理了错误的页 | 派单前自检 `{`；作废该批重派 |
| B面被概括转发（观察任务） | Agent prompt 远短于 B面全文 | 原文嵌入 B面重派 |
| 书目录出现 spec 分叉 | `ai_convert/phases/*.md` 存在 | 删除；规格唯一来源是 skill |
| notes/body 混在一次调用 | Worker 无视先后顺序 | 分开调用（`worker_call.py notes` + `worker_call.py body`） |
| 编写脚本批量转写 | 出现"批处理/循环转写"脚本 | 删除，回到 worker_call.py 逐页读图转写 |
| 一次处理多章 | 上下文出现第二章节标题 | 停下，过章间门禁后再做下一章 |
| 改写/润色原文 | 同一句话措辞与 OCR/图片不同 | 以图片原文为准重写 |
| 捏造/幻觉内容 | `similarity_report/` 中 flagged | 编排者核查；真捏造 → 重派 Worker |
| 尾注跨页截断 | `verify_page_json.py` 报 `unclosed French quote` / `ends with ...` / `possible cross-page truncation` | 用 `--batch-size 2`（或 3）把当前页与下一页一起重跑 notes |
| body JSON 无 audit 出生记录 | gate 报 `没有 worker_audit.jsonl 出生记录` | 用 worker_call.py 重跑该页恢复出处；绝不手写补文件 |
| similarity_report/actions 未处理就收尾 | 章间门禁 BLOCKED `存在未处理的 similarity_report/actions` | 按 Phase 3 §3.A4 ①–⑥ 逐条核查（waive 或修复），重跑 verify 清空后再过门禁 |
| paragraph_summary 与段落数不符 | verify 报 `paragraph_summary mismatch` | 分段经 OCR 确认无误 → 重算 summary（元数据修复）；分段可疑 → 重派该页 |
| Phase 2 漏切 toc export 条目 | 全书门禁全过但内容缺失（verify --all / provenance / assemble 均以 chapters.json 为准，切分遗漏全链路静默） | gate_phase2 覆盖检查会 BLOCKED（chapter/post_body）或 WARNING（front_matter）；补切分续编 id + `role_hint: "post_body"` 后重跑 |
| 跨页 continuity 修复误改 summary | 修完反而报 `paragraph_summary.continues_to_next=X but last paragraph has Y` | 两套检查语义不同：跨页配对用 `_first/_last_continuable_para`（**跳过 caption/heading**），summary 一致性用 `paragraphs[0]`/`paragraphs[-1]`（**含 caption**）。延续段前/后有 figure_caption 时，summary 的 from/to 应对齐首尾 caption（多为 False），只需改正文段的 `continues_*` 配对——别动原本自洽的 summary |

---

## 执行方式

处理一本书时（本节写给**编排者**）：
1. Read 本文件了解全局规则、混合调度架构和双模式架构
2. 依次 Read 并执行每个 Phase（phase0 → phase1 → ... → phase4）
3. 每进入新 Phase 前，Read 对应 phase 文件全文：A面是你的流程，
   B面是 Worker 的规格（P3 的 B面由 worker_call.py 自动提取，你无需手动转发）
4. **不要一次性读取所有 phase 文件**——当前 Phase 完成后再读下一个
5. Phase 0/1/2/4 派单：Agent 工具，prompt = B面全文 + 填好的模板 + 图片路径
   Phase 3 派单：`worker_call.py body/notes` 命令，只需提供页号
6. Worker 返回后立即跑对应验证脚本，失败页单独重派；你自己永远不补写内容
7. **不要中途停下询问**：完成当前章的装配与章间门禁之前绝不暂停；
   全部完成后输出 Final Summary


## 2026-09-10 门禁维护：注号冲突、引用实例与候选保护

本节为用户授权的维护变更，优先于旧版自动降级说明。OCR 是候选来源，不能作为必须补齐的答案。

| 环节 | 当前规则 |
|---|---|
| 预扫描 | 共用 marker_evidence.load_hints，执行书型与 OCR 质量分流；保持结构化候选；重复候选不去重。重新生成须 --refresh，旧版自动归档 |
| 注号冲突 | marker_review_required 及 hint_not_confirmed 进入独立视觉复核，不触发带 OCR 答案的重试或整页 OCR 重建 |
| 视觉复核 | marker_review.py BOOK CHAPTER --pages PAGE --provider xai；只给原图，不给 OCR 或正文；逐次记录数字与前后文，不改正文 |
| 抽验 | marker_review.py BOOK CHAPTER --sample 3 自动选择章首章末及确定性样本；无注号页也能记录完整的零引用结果 |
| 章级验收 | 重新对比当前引用实例与观察结果；检查数字、次数和位置；跨页候选转待复核，不再仅凭附近同号自动放行 |
| 引用与定义 | 每次引用有独立 occurrence_id；印刷值与定义标识分开；相同定义的兼容别名映射到同一 note_id；不得为通过门禁伪造别名 |
| 修复写入 | 已存在的正文或注释先写入 ai_convert/candidates；正文文字、段落或定义变化保留为候选，不自动覆盖；仅通过校验的注号或元数据修正可自动采用 |
| OCR 与整页复核 | ocr_rebuild_page 和 spotcheck_page 在正式目录调用时先生成候选；OCR 候选必须继续完成视觉复核，不能直接采用 |
| 版本追踪 | 新审计记录绑定正文及变更注释哈希；候选采用记录修改前后版本；提交事务未完成时门禁阻断 |

疑难候选保留目录与具体阻断原因。不得删除冲突记录、编辑 OCR 底本或填写无证据豁免使其通过。
已保存的独立观察只证明对应原图的观察结果；每次 verify 都与当前正文重新匹配。图像、证据或新审计覆盖的产物变化时，不沿用旧版通过状态。


含正文或定义变化的候选可运行 candidate_review.py CANDIDATE_BOOK --provider kimi，使用不同模型逐项对照原图审核。审核记录绑定候选、原图及原版本哈希。全部内容检查通过后，再运行 candidate_workflow.py CANDIDATE_BOOK 尝试采用；引用冲突、结构错误和来源变化仍然阻断，内容审核不能豁免这些问题。
