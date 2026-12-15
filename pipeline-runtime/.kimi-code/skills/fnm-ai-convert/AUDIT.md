# fnm-ai-convert Skill 全量审计

> 2026-09-10 维护补记：下文保留 2026-07-07 的历史审计记录。当前规则以 SKILL.md、Phase 3/4 的更新及脚本为准。OCR 注号预扫描提供候选；独立图像审核记录每次出现的位置和数量。已有正文、注释、OCR 重建及 spotcheck 均先进入候选目录。候选采用须校验版本、转写来源、章节结构与图像证据；正文或定义内容变化额外要求不同模型审核。用户明确授权维护脚本时可以修改 scripts。真实测试报告记录于本次任务交付材料，历史审计不代表当前样本已全部通过。

> 审计日期:2026-07-07。反映当日全部加固与效率改造后的状态。
> 本文档是**描述性对照表**,不是规范来源——规范以 SKILL.md 与 phases/ 为准;
> 若本文与规范冲突,以规范为准并更新本文。

---

## 一、角色与动作清单

### 编排者(主 Agent)

| 阶段 | 动作 | 使用工具 | 明确禁止 |
|------|------|---------|---------|
| Phase 0 | 跑 OCR 双引擎、提取页图、TOC 候选渲染;派 T1/T2 观察任务;跑 phase 0 门禁 | paddle_ocr / mineru_ocr / extract_page_images / visual_toc / Agent 工具 / gate_check | 读取 page_images 页图 |
| Phase 1 | 派采样页观察任务;汇总写 book_analysis.json;跑门禁 | Agent 工具 / Write / gate_check | 亲自看图定书型 |
| Phase 2 | 派尾注区侦察;写 chapters.json;跑门禁 | Agent 工具 / Write / gate_check | — |
| Phase 3 | 尾注书:worker_call notes 预收集 → 截断对账(OCR 长度) → marker_prescan → worker_call body(每批自动 verify,BLOCKED 即停)→ 分诊修复 → `--resume` 续跑 → 章末对账/相似度核查 → finalize | worker_call / marker_prescan / verify_page_json / Edit(仅限修补权限表)/ finalize_chapter | 产出 body/notes JSON;Agent 派 P3;读页图;从 OCR 程序化构建(唯一例外=《OCR 重建协议》) |
| Phase 3 | 脚注书(per_page_bottom):**只跑 worker_call body**,页底定义由 BODY Worker 同批产出;绝不派 notes 任务 | 同上 | 同上 |
| Phase 4 | verify --all → similarity report 核查(waive/修复)→ verify_output 归零 → 确定性纠错扫描 → 派 SPOTCHECK 抽验 → 修正 → golden_diff(如适用)→ **finalize_book(整书装配)** → Final Summary | verify_page_json / verify_output / apply_corrections / Agent 工具 / golden_diff / finalize_book.sh | 读 golden/;手改 text 内容 |
| 全程 | 备份 notes(.bak 跟随每次合法修改刷新);审 similarity_report;写 waiver(带证据);停下报告脚本 bug | cp / Edit | 修改 scripts/;中途停下询问用户(除非 3 连败/脚本 bug) |

### Worker(按调度方式分两类)

**P3 API Worker**(worker_call → OpenCode Go / Kimi / Doubao,无状态、无文件系统、无工具):

| 类型 | 输入 | 动作 | 输出 |
|------|------|------|------|
| BODY | 本批页图(base64)+ 按书型选段后的 B面 + OCR 参考 + 衔接 + hints(通路一)+ 修复附注(重试时) | 五步法逐页:识图分区 → 取 OCR 底 → 转写正文 → 收页底定义 → 跨页对账 → 输出 | 紧凑 JSON:`body_pages[]` + `notes_definitions[]` |
| NOTES | 注释页图(base64)+ NOTES B面 | 逐条提取定义,跨页拼合,遇编号重置停止 | 紧凑 JSON:`definitions[]` + `issues[]` |

物理上不可能:跑脚本、写文件、批处理、覆盖数据(落盘/替换全部由 worker_call 完成)。

**观察子 Agent**(Agent 工具,P0/1/2/4;有 Read/Write 工具):

| 规格块 | 任务 | 只允许写 |
|--------|------|---------|
| WORKER_SPEC_P0_VISION | TOC 页确认提取 / 章首页验证 | 指定输出 JSON |
| WORKER_SPEC_P1_SAMPLING | 采样页版面五问 | 指定输出 JSON |
| WORKER_SPEC_P2_NOTESCOUT | 尾注区章边界侦察 | 指定输出 JSON |
| WORKER_SPEC_P4_SPOTCHECK | 页图 vs 装配 md 逐项核对,**只报告不修改** | 指定报告 JSON |

统一禁令:跑 verify/gate/assemble、编批量脚本、改写原文、编造、删内容。

---

## 二、审查体系(检查什么、何时、什么级别)

### 按层排列(数据流经的顺序)

| 层 | 执行者 | 检查内容 | 级别 |
|----|--------|---------|------|
| L0 请求前 | worker_call | 图片存在;页号解析;批尺寸按模型;B面按书型确定性选段 | 硬失败 |
| L1 响应时 | worker_call | JSON 可解析;页数匹配;book_page 页号守卫(单页自动纠正,多页报错);超时纳入重试;落盘规范化(ctn 段尾跨页连字符自动剥离) | 硬失败/自动纠正 |
| L2 审计器(每批) | worker_call | 末段截断、prescan 缺 marker、transition 误判、覆盖率(<0.55 × **最瘦** OCR 源)、欠分段(>2000 字单段 + 多源 OCR ≥3 块,与 verify 同口径)、页底定义缺漏(先从顶层 notes_definitions 回填每页字段再判)、paragraph_summary **缺失或计数不一致**;另有书级信号 note_location_suspect(尾注书正文页返回 ≥2 条编号定义 → 提示 Phase 1 误判) | flag → 视觉重试 ×1 → 仍 flag → OCR 重建 + 跨模型 SPOTCHECK;例外:重试后仅剩 summary 缺失/不一致 → 机械推导而非重建 |
| L3 单页 verify(每批,进程内) | worker_call→verify_page_json | schema v2、text↔markers 一致、裸上标残留、跨页断词、paragraph_summary 算术一致、欠分段(带双 OCR 块数证据分级) | BLOCKED → 停止派发 |
| L4 章级 verify(章末) | 编排者 | 页面齐全、continues 配对(仅物理相邻页)、章边界闭合、body↔notes anchor 1-1、空壳页、体量对账(最瘦源分母)、**OCR 空页上出现大段内容**(跨书幻觉/图版页探测,BLOCK+waive 通道)、**双 OCR 相似度**(正文/注释,<0.70;短章 <5 页用绝对阈值 0.60)、尾注截断启发式、prescan hint 落实 | BLOCKED/SUSPICIOUS 阻断;WARNING 需编排者裁决;安全网崩溃 = BLOCKED(绝不静默) |
| L5 装配后 | verify_output | orphan/duplicate/empty 定义、跳号、裸上标、footnote 块格式、OCR 噪声 | 目标全类归零 |
| L5b 书级装配 | assemble_book(finalize_book.sh 串联) | 章 md 齐全非空、文件名唯一、章间页连续、similarity_report/actions 清零、单文件 anchor 命名空间化后零冲突 | BLOCKED 不出书;--allow-partial 仅出标注草稿 |
| L6 视觉抽验 | SPOTCHECK Worker | 每章 2-3 页:完整性、逐字忠实、注块落位、marker 一致、跨页合并、标题层级、页眉剥离 | 差异清单交编排者 |
| L7 评测 | golden_diff | 段落/注释匹配率、句级覆盖(有 golden 的书) | 记 Final Summary |

### 门禁(gate_check,级联;WARNING 不阻断级联,BLOCKED 阻断)

| 门禁 | 检查 |
|------|------|
| phase 0 | raw_pages/toc/page_images 存在;**三方页数一致**(PDF=Paddle=MineRU);hooks 在场(WARNING) |
| phase 1/2 | book_analysis 字段与枚举合法;chapters 结构;toc↔chapters ±5 页漂移(WARNING) |
| phase 3 --chapter N | 上一章 md 存在(顺序强制)+ 上一章全页 verify + **provenance**(每个 body JSON 有 audit 出生记录;全章零记录仅当列入 provenance_baseline.json 遗留清单才降 WARNING,否则 BLOCKED)+ **报告清零**(similarity_report/actions 已处理) |
| phase 3c / 4 | 全书上述检查 |

---

## 三、修补方式(权限、证据、留痕)

| 修补类型 | 谁执行 | 前置条件 | 留痕 |
|---------|--------|---------|------|
| 机械级元数据(非法枚举归一、marker 字段格式、pid 零填充、编号笔误、按 paragraphs 重算 paragraph_summary) | 编排者 Edit | 经 OCR 对照确认(重算 summary 时) | — |
| 语义级元数据(翻转 continues_*、改 kind 分类) | 编排者 Edit | **必须持在案证据**:SPOTCHECK 报告或双 OCR 一致 | `metadata_fix: <字段> <旧>→<新>, evidence=<spotcheck\|dual-ocr>` |
| text 内容 | **只能 Worker 视觉转写**(重派/重试) | — | audit 记录 |
| 视觉重试(审计器内置) | worker_call 自动 | 任一 audit flag | `audit_retry_cleared` / 修复附注入 prompt |
| paragraph_summary 机械推导 | worker_call 自动 | 视觉重试后**仅剩** summary 缺失(分段本身另有 OCR 交叉核验) | `paragraph_summary_derived` 入页 issues |
| notes 快照 | worker_call 自动 | 每次写 notes 前滚动 `.bak`(替代已废止的人工备份纪律) | `.bak` 文件 |
| OCR 重建 | ocr_rebuild_page + spotcheck_page | 《OCR 重建协议》四条:≥2 次视觉失败(捏造类 3 次)、出处可溯、事后 similarity ≥0.70、留痕。重建页自动:邻页推导 continues 标志、派生 summary、上标转 `[^N]`(多位一体) | `ocr_rebuilt: <原因>` + audit 记录;**spotcheck 失败 → 页 issues 记 `spotcheck_failed: UNCONFIRMED`(verify 可见)** |
| 误重建恢复 | 编排者 | `.vision` 侧车(覆盖前自动保存)存有原视觉版本 | `cp page_NNN.json.vision page_NNN.json` + Edit 补理由(实测:两页 1.01/0.98 覆盖率的完美内容曾被假旗误重建,侧车一键找回) |
| 假阳性豁免(waiver) | 编排者 Edit | 逐条核查后才可写;证据写进理由 | 正文页:`similarity_waived:` / `volume_waived:` / `under_segmentation_waived:` 入页 metadata.issues;注释:`similarity_waived: [^N] <理由>` 入 notes 顶层 issues |
| 符号注重排 | resymbol_chapter(章末统一) | 全部 editor_symbol 定义就绪 | body/notes 两侧同步 |
| 全局机械纠错 | apply_corrections | 仅确定性模式(4.1.3 清单) | corrections.json |
| 无法修复 | `[?]` 占位交人工 | 所有通道穷尽 | issues 说明 |

**铁律**:占位定义绝不入 notes(原书天然缺号 = 什么都不做);修复只增不减;过期 .bak 必须跟随合法修改刷新。

---

## 四、产物与书籍规格

### 产物清单(路径、写入者、约束)

| 产物 | 路径 | 写入者 | 约束 |
|------|------|--------|------|
| PaddleOCR 底本 | `<book>/raw_pages_paddle.json` | paddle_ocr.py | 页数=PDF |
| MineRU 对照 | `<book>/raw_pages_mineru.json` | mineru_ocr.py | 页数=PDF |
| 主 OCR | `<book>/raw_pages.json` | Phase 0 | — |
| 页图 | `ai_convert/page_images/page_NNN.png` | extract_page_images(300 DPI) | 编排者禁读 |
| TOC | `ai_convert/toc.json` | 编排者(汇总 T1/T2) | chapter 条目须有 target_pdf_page |
| 书籍分析 | `ai_convert/book_analysis.json` | 编排者(汇总 P1) | 见下方规格枚举 |
| 章节切分 | `ai_convert/chapters.json` | 编排者(汇总 P2) | id/start_page/end_page 必填;note_pages 为 [起,止] 区间 |
| 逐页正文 | `ai_convert/edits/body/page_NNN.json` | **仅 worker_call / ocr_rebuild / spotcheck** | schema v2;必须有 audit 出生记录 |
| 章注释 | `ai_convert/edits/notes/chapter_NNN.json` | 同上(按 source_page/anchor 替换) | schema v2;顶层 issues 承接 Worker 报告与 waiver |
| prescan | `ai_convert/edits/prescan/chapter_NNN.json` | marker_prescan | 仅提示用,绝不自动改 marker |
| 审计日志 | `ai_convert/worker_audit.jsonl` | worker_call / ocr_rebuild / spotcheck 自动 append | provenance 门禁的依据;**对编排者只读(hooks 拦截)** |
| 遗留章授权清单 | `ai_convert/provenance_baseline.json` | **人工授权写入** | 零记录章的唯一豁免通道;对编排者只读 |
| 无源产物隔离区 | `ai_convert/quarantine/` | 编排者(移入,不删除) | 命名 `<原名>.spurious-<类型>`,备人工复查 |
| 相似度报告 | `ai_convert/similarity_report/chapter_NNN.json` | verify 自动生成/清除 | 存在 = 未处理 = 门禁 BLOCKED |
| 行动文件 | `ai_convert/actions/chapter_NNN.json` | verify 自动生成/清除 | 同上 |
| 章 Markdown | `ai_convert/chapters/NNN-Title/NNN-Title.md` | assemble_chapter | 可直接入 Obsidian |
| 页日志 | `ai_convert/logs/NNN_page_log.json` | assemble_chapter | — |
| 验证报告 | `ai_convert/verify_report.txt` | Phase 4 | — |
| 评测对照 | `<book>/golden/` | **人工**(评测禁区) | 只有 golden_diff.py 可读 |

### 书籍规格(book_analysis 关键字段与分支)

| 字段 | 枚举 | 决定什么 |
|------|------|---------|
| book_type | footnote_only / endnote_only / mixed / no_notes | 装配渲染表选择 |
| note_location | per_page_bottom / chapter_end_notes / book_end_notes / mixed | 预收集策略、B面选段(同页封闭约束)、安全网分流、worker_call 默认值来源 |
| anchor 方案 | per_chapter `[^N]` / per_page `[^pNNN_k]` / continuous `[^N]` / 符号 `[^*]…` | anchor 唯一性规则与重排 |
| endnote_definition_has_printed_number | true/false | NOTES 区渲染 `[^N]: N. text` vs `[^N]: text` |
| ocr_footnote_quality | good/poor | poor → prescan 跳过直接通路二 |
| 注释 kind | endnote_num / page_footnote_num(仅逐页重置编号)/ editor_symbol | 渲染成 NOTES 区 / 段后 footnote 块;kind 误标会把注释渲染成死文本 |

---

## 五、防御性 Harness 全景

### 事前拦截(harness_guard.py,PreToolUse hooks,6 action)

| action | 拦截 |
|--------|------|
| read_media | 编排者读页图 |
| write | 直写 body/notes JSON;写 scripts/;写 golden/;写账本(worker_audit.jsonl / raw_pages*.json / provenance_baseline.json) |
| edit | 改 scripts/;改 golden/;改账本(body/notes 元数据修复放行) |
| read | 读 golden/ |
| bash | 重定向/tee/sed -i/内联 python 写 body-notes JSON 与账本;golden/ 读写(golden_diff.py 除外);scripts/ 改删 |
| agent | ① 检出 WORKER_SPEC_P3 规格 → 拦;② 结构化判据:涉及 page_images//edits/ 却无任何 WORKER_SPEC_* B面全文 → 拦;③ P3 专属措辞(p3-body/p3-notes/逐页正文转写/尾注定义预收集)→ 拦。**不使用**"worker"等通用词——合法观察派单的 B面本身就含这些词(旧关键词表会误杀全部合法派单,2026-07-07 修正) |

已装入 `~/.kimi-code/config.toml`(绝对路径——相对路径会在其他项目 cwd 拦死一切);
未装时 gate phase 0 给 WARNING。guard 模式为项目特定,其他项目自然放行。

### 事后审计(即使 hooks 不在场也兜底)

- **provenance 门禁**:body JSON 无 audit 出生记录 → BLOCKED(有记录章节);全章零记录仅当列入 provenance_baseline.json(人工授权)才 WARNING,否则 BLOCKED;audit 文件缺失但有 body 文件 → BLOCKED。
- **报告清零门禁**:similarity_report / actions 未处理 → 章间 BLOCKED。
- **安全网自证**:similarity/volume 检查崩溃 → BLOCKED 而非静默消失。

### 协议层(书面硬约束)

- 《OCR 重建协议》:OCR 构建的唯一许可通道,四条件缺一即违规。
- B面完整转发 + SPEC_IF 确定性选段(仅脚本按字段整块取舍,LLM 不得手工取舍)。
- 修补权限两级制(机械级/语义级+证据)。
- golden/ 评测禁区;scripts/ 只读;规格唯一来源(禁 spec 分叉)。
- 停止条件:同一任务 3 连败、脚本 bug、无法裁决的 BLOCK → 停下报告用户;其余不中途询问。

### 已知残余风险(诚实记录;2026-07-07 二审后状态)

**已关闭**
- ~~全章零 audit 仅 WARNING~~ → provenance_baseline 机制:不在人工授权清单的零记录章 BLOCKED。
- ~~paragraph_summary 缺失仅 WARNING~~ → 新页由审计器 flag → 视觉重试 → 仍缺则机械推导留痕;遗留页维持 WARNING。
- ~~账本可伪造~~ → worker_audit / raw_pages / baseline 对编排者只读(hooks)。
- ~~Agent 关键词可绕/误杀~~ → 结构化判据(内容路径 × B面在场)+ P3 专属信号。

**接受(设计代价,已量化)**
1. "手稿边注"块不按书型门控——无可靠检测字段,门控错误比 ~600 chars 的成本更贵;fail-safe 保留全量。
2. SPOTCHECK 裁决依赖二手报告——编排者禁看图的亮线代价;分歧协议(三判两胜)缓解。
3. 视觉重试后机械推导 summary——"先数后写"对屡次漏交的 Worker 退化为事后推导,但分段质量另有 OCR 块数交叉核验兜底。
4. hooks 依赖 Kimi Code 运行时在场——绕过 hooks 的路径由 provenance/报告清零门禁事后兜底;两层同时失效才会漏。
5. 观察类 Worker(P0/1/2/4)产物(toc/book_analysis/chapters)无 provenance 机制——由结构门禁 + toc↔chapters 漂移检查 + note_location_suspect 探测器部分覆盖;全覆盖需为观察任务另建 audit 通道,当前收益不足。

**流程性教训(已成文为强制规则 12)**
- 修复链新脚本必须真实演练:spotcheck 模板 bug(str.format 遇字面 JSON 大括号必崩)潜伏至首次真实调用才暴露——"从未被触发的安全网视同不存在"。

**2026-07-08 Napoleon 端到端测试增补(详见 Book/Napoleon/TEST_OBSERVATION.md)**
- 覆盖率/体量对账分母统一改用**最瘦非平凡 OCR 源**——最长源(MineRU markdown 内嵌脚注区)在脚注密集书上把 1:1 完美转写假旗成漏转并触发误重建(实测 vision/paddle=1.01 被重建)。
- 校验公式补边角:单段横贯整页(cfp∧ctn∧complete=0∧len=1)不再被加法公式双计;B面补两条段落计数消歧措辞。
- ingestion 层(paddle/mineru)七项网络与规模健壮性修复:本地切片上传、批级续跑、轮询/下载重试、状态大小写、失败 chunk 自动重提交、batch_meta NameError、上传超时可配。
- "key 存在 ≠ key 可用":跨模型核对的 provider 选择只探测 key 存在性,401 的 doubao key 曾使 spotcheck 链静默失效——无效凭证应从 .worker_env 移除。
