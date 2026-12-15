## DSH 现行模型配置规则（2026-10-22）

模型目录、默认模型、推理档位、连接与凭证统一来自 DSH Harness。阅读面板直接读取 sessionController.modelCatalog，程序调用由 llm.prepareCall 执行。任务中的 provider/model 必须保持 DSH 原始标识，不转换为旧别名，不查询或维护独立供应商表，不读取 .worker_env 作为模型凭证来源。转写和体例分析仅依次调用任务中已选择的主模型及兜底。术语与翻译的 LinguaGacha 仅临时连接 DSH，结束后恢复个人配置；独立 profiles 与模型安装命令已停用。审校按同一 DSH 目录执行待审分包。既有成果、预算、记录和任务选择保持不变。下文涉及固定默认模型、API 地址、独立安装命令或自行切换供应商的历史记录仅用于追溯，不再作为 DSH 执行规则。专用 PaddleOCR 与 MinerU 文档识别服务不属于可选对话模型目录。

## 2026-10-19 三阶段面板确认

DSH 阅读插件将处理分为转写、术语分析与翻译、审校与发布三个阶段。每个阶段开始前，用户须在面板选择相应模型并确认。转写与装配完成后停止，术语分析归入第二阶段；术语分析、翻译与译文校验完成后再次停止。会话中的继续推进或问题已经解决仅允许在已确认阶段内修复和续跑，不能代替面板确认下一阶段。最后一次面板确认包含审校通过后的发布，存在未解决问题时不得发布。阶段内可自主定位问题、修正结果和验证，保留输入、已完成结果、模型与预算，不逐步索要许可。以 document_pipeline task 返回的 phaseApproval 为准；旧任务没有记录时先等待面板确认。本节优先于下方历史阶段授权说明。

## 2026-10-19 阅读插件简化

DSH 文档任务默认先视觉转写；不要求整书双 OCR。需要辅助辨读时，编排模型查看原页图像，使用 document_pipeline ocr 选择页码和归一化区域坐标，由程序截取后调用 OCR。相同来源与区域复用结果和云端任务编号。缺少 OCR 不免除原页图像覆盖、结构和来源检查，不自动接受 OCR 文字。

哈希由程序维护，模型使用请求内短编号，不能要求模型计算或抄写版本哈希、段落统计和审校覆盖清单。默认一次转写加一次有具体问题的纠正，全部已配置视觉模型失败即停止整组重试。底层不在超时后隐式重发；补救仍需新增原页证据并沿用既有预算。术语失败保留完成记录，显式恢复时只处理缺失条目。审校只派发未完成或输入确实变化的分包。下方历史要求与本节冲突时采用本节。

## 2026-09-10 最新批准：有条件的一次第三轮

默认两轮内交付。仅在同一任务目录提交rescue_plan，且程序验证存在具体未解决问题和新增的相邻页或注释原页图像后，才允许第三轮定向纠正。目标页与补充页累计最多三次请求，失败、中断也计数。先保留已有交付快照；结束后只做程序检查与导出，不追加审核。具体约束见fnm-ai-convert/SKILL.md的可选第三轮，优先于下方历史两轮绝对上限描述。保留原完整Worker、结构化数据、全部检查与装配路径。

## 2026-09-10 最新澄清：保留可靠路径，限制修复轮次

默认使用 fnm-ai-convert/scripts/bounded_chapter.py，保留原v2正文／注释结构、完整Worker规格、全部程序检查和原装配器。每页最多首轮转写及一次问题修复；已有转写视为首轮结果。错误与超时消耗预算，禁止额外审核、隐藏重派和模型切换延长处理。检查未通过仍须如实保留，预算耗尽时导出独立待核查稿，不覆盖已有合格成果。bounded_convert.py只供缺少结构化转写时OCR应急导出，不再是默认可靠路径。

## 2026-09-10 用户授权的门禁维护

注号分歧不再触发 OCR 重建。统一结构化 hints，独立图像观察由 marker_review.py 执行；章级引用按次数与位置核查。已有正文、注释及整页复核先进入候选目录，未经校验不覆盖正式产物。新审计绑定当前文件哈希。具体维护流程见 fnm-ai-convert/SKILL.md 的 2026-09-10 说明，该说明优先于下方历史记录中的旧降级顺序。

# fnm-ai-convert 编排者约束（Kimi Code 读取）

## 维护者批准的脚本修订记录

- **2026-09-24（用户后续指令切换全局默认）**：全局转写默认改为 `mimo` / `mimo-v2.6-flash`，thinking开启，600秒。章节入口和旧修复入口从 `worker_call.DEFAULT_PROVIDER` 读取默认；DeepSeek保留为备选。此条覆盖同日早先的保持DeepSeek默认记录。

- **2026-09-24（用户指令加入MiMo配置）**：`worker_call.py` 增加 `mimo` provider，默认 `mimo-v2.6-flash`，可用 `--model mimo-v2.6-pro`；显式 thinking=enabled，单页请求，max_tokens=32768，单次600秒。密钥从私有 `.worker_env` 的 `MIMO_API_KEY` 读取。两轮控制器未指定 timeout 时读取 provider 时限，显式参数优先；其他 provider 仍120秒，可选第三轮仍最多120秒。全局 DEFAULT_PROVIDER=deepseek 不变。

- **2026-09-20（用户指令实施，born-digital 书《Heidegger und die Psychiatrie》驱动）**：
  新增 skill **fnm-textlayer-convert**（`.kimi-code/skills/fnm-textlayer-convert/`）——
  文字层分支：对嵌入文字层可靠的 born-digital PDF 不做逐页视觉转写，
  由 `tl_convert.py`（PyMuPDF 字号分层 + 版面几何，确定性、无模型参与）
  直接生成与视觉流水线同构的 v2 body/notes JSON、toc/book_analysis/
  chapters、raw_pages×3（文字层底本），并自写 worker_audit.jsonl 出处记录
  （写盘后记录，body_hashes 绑定）。之后 gate_check / verify_page_json /
  verify_output / assemble_chapter / finalize_* 全部原样复用。
  对 fnm-ai-convert 的三处最小接入改动：`page_json_schema.py` 的 mode 枚举
  新增 `text_layer`；`gate_check.py` 的 BODY_PROVENANCE_TASKS 新增
  `textlayer_extract`；`assemble_book.py` 的书级"装配 md 缺失或为空"检查
  新增精确豁免——md 内容恰好等于章题行（如 "Dokumente" 分节隔页章）时
  由 BLOCKED 降为 WARNING，其余情况维持 BLOCKED。后续扩展为经原图核实的
  多行 Markdown 章题隔页（扫描件同样适用）：仅接受归一化后与章题完全一致的
  纯标题内容，普通短章或空章仍维持 BLOCKED。
- **2026-09-20（用户指令实施）**：`worker_call.py` 新增 **deepseek** provider
  （DeepSeek API 直连，`api.deepseek.com/v1` OpenAI 兼容端点，deepseek-flash，
  key `DEEPSEEK_API_KEY` 已写入 `.worker_env`），同日用户指令设为
  **DEFAULT_PROVIDER=deepseek**（视觉输入与 temperature 参数均已实测通过）。
  openai（gpt-5.6-luna）退居备选，条目保留；`repair_chapter.py` 重试链改
  deepseek→kimi；FALLBACK_PROVIDER（kimi）与裁判链（xai→kimi）不变。
- **2026-09-23（fnm-textlayer-convert 尾注书扩展 + 适用判定收紧，
  Biopolitics 误判事故驱动）**：
  - **适用判定收紧（保守、逐页全量）**：项目根新增 `census_borndigital.py`
    （可复跑，输出 census_borndigital.json）——逐页查整页栅格图（≥80% 页
    宽高，>2 页且 >1% 即扫描件，仅豁免封面 2 页）+ 文字层控制符/替换符
    乱码检测（Mad_acts 型 CID 乱码由此识别），两者都过才算 born-digital。
    实测教训：Biopolitics（130/368 页整页栅格、文字层满是 OCR 噪声
    "l8/Ici/écononiique"）曾被抽样法误判为"原生排版但转换粗糙"并在其上
    做了大量开发——**扫描件+OCR 文字层是本分支的头号误判源，判定宁枉
    勿纵**。全库普查结论：born-digital = Nomos《Heidegger und die
    Psychiatrie》、Madness and democracy、post-revolutionary、Porter 2002、
    Neuropsychoanalysis ×2（均仅封面 1-2 页栅格）；Biopolitics、Dialogue、
    Napoleon、Heidegger_en_France、Germany_Madness、The regulation of
    madness、The Psychiatric Society、民困愁城、Psychoanalysis in China
    全是扫描件；Mad_acts 文字层 CID 乱码。经用户逐本确认。
  - **book_end_notes 尾注通道**（Madness and democracy 驱动，19/19 章 +
    成书全绿）：书末大节按小体大写节题切分（连续节题行合并为多行题；
    节题判定=非定义起始+短行+（字号异于注文众数 或 全词 span 为 SC 字体
    ——引文内 SC 作者名不算）），含定义的节与带 note_pages 的章**按序
    位置对应**（节题文字可能印错——p313 把 Introduction 节题重印成
    "foreword"——节数与章数不符即硬失败，绝不猜测归属）；隔字大写书眉
    显式跳过。正文页"注区"行一律按 `orphan_zone_as_body` 留作正文
    （尾注书没有页底脚注，绝不黏到尾注定义上）。正文锚点改**章级恢复**
    （apply_inline_markers_chapter：候选全章收集、唯一才落锚、已有锚点
    ±3 字符排除、`!`=上标 1 的码点怪癖确认后支持）。
  - **分段加固**：基准行距改**按字号类**分别取（小字引文块不再污染
    页级基准）；上标行抖动豁免（含上标注码的行 y0 被顶高 ~3.5pt 形成
    （紧，松）间距对，松半不作分段证据；豁免只中和间距证据，缩进证据
    照常——Nomos p59 落款被并段的教训）。
  - **断词还原**（_wrap_join，本书自身词汇表判定，无外部依赖）：
    去连字符形态在书中出现 → 去（"pa-/tient"→patient）；带连字符形态
    行内出现 → 留（"time-/honored"）；x 内已含连字符看续接词是否完整词
    （"Being-toward-/death" 留、"self-understand-/ing" 去）；碎片 ≤2 字母
    或前缀根而续接词是完整词 → 去；同词斜体裂缝（"*médico-psycho-*"+
    "*giques*"）同判定并缝合强调。
  - **隔字大写书眉/标签**：7–12% 第二判定带（位置区之上浮动的书眉）——
    隔字大写行按**精确形态严格复发图**（不剥罗马数字）判书眉，不
    recurring 的章/部首页标签（"C H A P T E R VII"）归 subheading_h3 并
    按本书词汇表切词还原（"CHAPTERI"→"CHAPTER I"——间距风格携带不了
    词界，词汇表携带）；带外独立隔字大写行一律 h3。**剥离图（旧 7%
    复发图）不得加宽**——加宽会吃掉与书眉同文的首页题块（Nomos p140
    "Pain and Time¹"的注码随题块被当页眉吃掉的事故）。
  - **verify_textlayer_structure 新增 G4**（书眉泄漏硬检查：正文/引文段
    内出现 ≥4 个连续单字母大写 token 即 BLOCKED——书眉黏入段落是
    header_residue 证据链管不到的盲区，Madness 全书 114 处泄漏由此
    暴露并清零）；G3 普查认 `!` 字形（文字层把上标 1 编码为 `!` 的书）；
    G1 豁免压平图版标签段与短斜体题行的边界；G2 的整页图版早退改按
    figure_page issue 判定（嵌入图块页不再毒化跨页 prev_last_def 链）。
  - **嵌入图块**：图注锚定（"Fig./Abb. N"行 + 上方非正文字体标签行）→
    figure_caption + 阅读序压平标签段（记 figure_labels_flattened issue），
    Neuropsycho p206 网格图不再压成假散文。
  - 对照验证（Madness vs 视觉成品）：注文定义 12/12 注章编号精确一致，
    相似度 0.94-1.00；正文 301 页相似度中位 0.991，锚点集合 0 页分歧；
    **另修复视觉成品两处真实缺陷**（ch007^24、ch009^35 注文在页界被
    截断，文字层分支完整保留）。相似度匹配器在多节注页上的窗口误报
    经逐条对 PDF 文字层验证后 waiver（格式 `similarity_waived: [^N] …`）。
- **2026-08-31（用户指令实施，The regulation of madness 实测驱动）**：
  `worker_call.py` 新增 **openai** provider（ChatGPT 订阅 OAuth，gpt-5.6-luna）——
  复用 opencode 登录态（`~/.local/share/opencode/auth.json` 的 openai 条），
  access token 过期/临期用 refresh_token 向 auth.openai.com/oauth/token 换新
  并写回（client_id `app_EMoamEEZ73f0CkXaXp7hrann`，与 xai 通路同构）；
  线路为 `wire: codex_responses`，直连 chatgpt.com/backend-api/codex/responses
  （SSE 解析 response.output_text.delta），**不走 codex app-server**（其系统
  提示与工具上下文开销大）。同日用户指令设为 **DEFAULT_PROVIDER=openai**；
  minimax 订阅到期不续（条目存档），gemini 保留可选。实测（本书 ch007-ch010
  约 100 页）：零幻觉前缀、零锚点误读、正确识别原书印刷的 39a 编号，批次
  一次通过率远高于 gemini-3.5-flash-lite。
- **2026-08-31（用户指令实施，Napoleon ◆ 注锚点错位事故驱动）**：
  - `verify_page_json.py` 新增 editor_symbol 锚点位置硬检查：锚点位于段首
    （text 偏移 0）即 BLOCKED——注码永远尾随被注文字，段首锚点意味着
    worker 看见了页底注文但漏抓了正文里的符号（ Napoleon p208 ◆ 漏抓、
    p209 被停放到下一段段首的事故）。全库回归仅命中该已知事故页，零误报。
  - `lingua/check_translation.py` 新增脚注完整性硬检查（校验 0）：单文件内
    定义 id 重复、正文标记缺定义均 ❌（分章锚点未命名空间化即拼接成单文件的
    事故由此拦截）；`build_bilingual` 目录对 `[[#标题]]` 链接对合并为指向
    "译文 | 原文"合并标题的单条（竖线转义 `\|`），修掉双语版目录断链。
  - `publish-book` 新增发布前锚点唯一性门禁（FULL/BFULL 脚注定义 id 重复
    即拒绝发布），防旧分章产物再进 Vault。

- **2026-08-30（用户批准试点）**：`worker_call.py` 新增 `gemini` provider
  （Google AI Studio OpenAI 兼容端点
  `generativelanguage.googleapis.com/v1beta/openai`，默认模型
  `gemini-3.5-flash-lite`，key `GEMINI_API_KEY` 已写入 `.worker_env`）。
  定位：**试点评估**，未入默认链与回落链。试点实测（Book/The regulation
  of madness t01, p040-042 英文尾注书）：3 页一批 10 秒完成、verify ok、
  斜体/成对引号/尾注锚点（[^27][^28]）保真，与 PDF 文本层逐句一致，
  **无版权拒收**（finish_reason=stop, refusal=null）。该书目录为试点
  最小脚手架（chapters.json 仅 t01），正式处理前需按 Phase 0-2 重建。

- **2026-08-05（用户指令实施）**：`worker_call.py` **opencode_go provider 暂时
  移除**（OpenCode Zen Go；恢复时在 PROVIDERS 补回条目即可）。连带调整：
  审核拒收/网络失败回落通道 `FALLBACK_PROVIDER` 改 **kimi**；
  `_pick_crosscheck_provider` 候选链缩为 xai→kimi；call_api 的
  OPENCODE_GO+kimi 温度特判与 main() 的 opencode_go batch/型号特判删除；
  `spotcheck_page.py` 默认 provider 改 kimi（choices 缩为 kimi/xai）；
  `repair_chapter.py` 重试链改 minimax→kimi。审核/网络回落在回落通道未配置
  时**降级不炸批**：审核拒收按视觉穷尽走 OCR 重建协议，网络失败留在原通道
  重试。KIMI_API_KEY 已由用户创建并写入 `.worker_env`（kimi/minimax 双通道
  实况 ping 验证通过）；OPENCODE_GO_API_KEY 保留在 `.worker_env` 备用。
  默认 provider 维持代码实际值
  **minimax**（MiniMax API 直连，`api.minimaxi.com/v1`，minimax-m3）；
  SKILL.md / phase3_transcription.md / 本文件同步清理。
- **2026-07-22（成品普查驱动的一轮，用户批准实施；HANDOFF-2026-07-22.md 有全过程）**：
  - `worker_call.py` 新增 `xai` provider（grok-4.5，B 方案直连）：`load_api_key`
    从 `~/.local/share/opencode/auth.json` 复用 opencode 登录态的 OAuth access
    token（实测可作 api.x.ai Bearer，文图均通），**过期/临期自动刷新**——
    `_xai_refresh` 用 refresh_token 向 auth.x.ai/oauth2/token 换新并写回
    auth.json（含 refresh 轮换处理与并发合并），已做过期实况演练验证。
    **结构判断最强但非可直接替代的主 worker**——p222 宽脚注区 notes 全对，
    但把注 150 开头漏进正文段；URL/数字串会幻觉（facebook eid 错 2 字符）；
    与 minimax 共享成对引文边距判盲（p088_1→body）。定位：spotcheck/结构仲裁。
  - `worker_call.py` 审计器降级链的跨模型配置调整（2026-07-22 用户裁决）：
    **ark/doubao 两个 ark 系 provider 退役**（订阅到期不续）——PROVIDERS 条目
    移除，repair_chapter 重试链改 opencode_go→kimi，spotcheck/docstring/文档
    同步清理；默认 provider 维持 opencode_go/minimax-m3。**grok 定位确定为
    纯裁判**：跨模型补救分支未保留（实测 grok 改写式通道会拍平已验证
    blockquote），`_pick_crosscheck_provider` 首选 xai 仅用于 SPOTCHECK。
    ⚠ 实测警示（p088 实况）：grok 经 spotcheck_page.py 的**改写式**通道会把
    已验证的 blockquote 拍平成 body（其边距判盲会污染成品）——grok 的裁决
    只应走**窄判定**通道（二元/结构化问题，编排者采信后动手），不应让它
    直接改写已验证内容。
  - `assemble_chapter.py` 标题检测重写：`_norm_loose`（NFKC+去空白+去标点）+
    `_strip_chapter_number` 变体比较，并识别双行题页（数字行+标题行拼接再比）——
    修掉 24 章标题注入成双（民困愁城 15 章已先以 chapters.json 数据对齐修复，
    Mad_acts 8 章、Heidegger ch007 由本修复解决）。
  - `verify_page_json.py` 新增页内 continuity 配对硬检查（非末段 ctn=true 必须
    邻段 cfp=true，互逆同查，四书回归零误报）；`_check_note_truncation` 新增
    无句末终止符 WARNING（跨语种终止符集、剥 markdown 修饰、引文式结尾豁免、
    editor_symbol 除外），并接通章 issues 的 waived 通道（含 anchor 即跳过）。
  - `verify_output.py` 新增 duplicate_chapter_title（章首 12 行归一化标题查重）
    与 header_residue（以 body JSON 的 header_removed/footer_removed 为证据集，
    12 行后正文行命中即报）——Heidegger ch013 书眉混入被该门禁独立复现。
  - `worker_call.py` 修 hints 死通路：`load_prescan` 兼容现行 marker_prescan
    输出（verdict/hints 键；旧 pathway/per_page_hints 兼容保留），hint 文本
    格式化为 `[^N]（…上下文…）`——**该通路此前从未在任何派单中生效过**。
  - `worker_call.py` SPEC_IF 扩容：`vertical`（writing_direction 已知非 vertical
    才裁）、`cjk`（language 已知非 zh 才裁），未知一律保留（fail-safe）；phase3
    B面竖排 46 行与 CJK 脚注特征已分别包裹。新增 `<<<BOOK_PROFILE>>>` 注入点
    （零容忍清单之后），内容取自 book_analysis.worker_profile（书级体例，数据
    非规格分叉）；民困愁城已播种跨页脚注续段强指令。
  - 默认 provider 文档对齐：DEFAULT_PROVIDER 以代码实际值为准；文档（本文件/
    SKILL.md/worker_call docstring）与代码保持一致。
  - 新增项目根工具（非 scripts/）：`product_census.py`（成品普查，只读）、
    `quote_kind_probe.py`（只读视觉探针，judge/measure 双模式）。
- **2026-07-18（Mad_acts 全书处理期间，经用户裁决）**：`verify_page_json.py`
  check 7（跨页缺口检测）——终止符集合加入 CJK 句末标点（`。！？；：”’」』】》`），
  并新增 `gap_waived:` waiver 通道（页界以无标点文言引文结尾时，经双 OCR /
  SPOTCHECK 确认边界精确后写入对应页 metadata.issues）。含中文引文的书籍
  （Mad_acts 类）跨页 SUSPICIOUS 误报由此处置，不得改派或绕过。
- **2026-07-18（多语言加固，用户指令实施；Mad_acts 与 Biopolitics 双语回归验证）**：
  - `assemble_chapter.py` 拼接逻辑重写为证据驱动 `decide_join`：
    CJK↔CJK 直拼、CJK↔拉丁加空格、`[^` 锚点直拼、拉丁按 OCR 页界连字符证据
    （软连字符直拼 / 词汇连字符保 `-` / 无证据加空格）。原"字母+小写直拼"
    启发式废止（Mad_acts 309 处、Biopolitics 多处融合词已修复）。
  - `page_json_schema.py` 新增 `normalize_body_page`（pid 前缀重推导、
    markers 字符串→对象、regions 非法枚举映射、paragraph_summary 派生），
    已挂入 worker_call.write_body_pages / spotcheck_page / ocr_rebuild_page
    三个落盘路径（真实页端到端演练通过）。
  - `worker_call.py` 新增 `numbering_rewind_suspect` 审计（per_chapter 编号
    倒退=幻视信号）与 `anchor_source_conflict` 保护（重跑批不得覆盖非重跑页
    的已有 anchor 定义——p201 捏造 [^1] 覆盖 p154 真实定义类事故根绝）。
  - `verify_output.py` refs 判定改为"全部锚点减去行首定义"（修表格行内
    `[^7]:` 误判 orphan_def/ref_gap）；EMPTY_QUOTES 排除项加 `*` 与 CJK。
  - `verify_page_json.py` `_normt` 保留 CJK 并归一 OCR 系统性字形异体
    （癎→癇 等），中文书相似度对账不再被掏空。
  - B面（phase3）新增：页底无编号续段合并规则（跨页脚注左半截）、
    英语序数上标非 marker、引号/汉字字形保真、表格转写模板、
    竖排书特别规则（阅读序/旋转拉丁文/左下注文区/目录列序）。
  - `book_analysis.json` 新增 `text_flow/cjk_script/writing_direction/
    quote_style` 字段（phase1 schema + P1 采样观察项同步）。
- **2026-07-18 竖排书试点结论（Book/民困愁城，377 页竖排繁体）**：
  双引擎 OCR 竖排阅读序与繁体字形均正确，但注文分离 poor
  （注文混入 markdown 正文流，无独立 footnotes 字段 → `ocr_footnote_quality:
  "poor"`，marker 预扫描永久通路二）；P3 视觉转写经 MiniMax-M3 实测可行
  （p100-102 含注 65/66 捕获正常）；旋转拉丁文段标点保真是已知风险点。
  该书 `chapters.json` 现有 t01 试点章（p100-102），正式处理前需重切。

## 强制规则

### 1. P3 Worker 调度：必须用 worker_call.py

所有 Phase 3 的 BODY 和 NOTES 转写任务**必须**通过 `worker_call.py` 脚本调度：

```bash
# 整章一条命令（每批自动 verify，BLOCKED 即停；note_location 自动读 book_analysis）
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py \
  body <book_dir> <chapter_id> --pages 089-108

# 修复后续跑（跳过已通过 verify 且有 audit 记录的页）
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py \
  body <book_dir> <chapter_id> --pages 089-108 --resume

# Notes 批次（仅尾注型书需要；脚注书绝不派 notes）
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py \
  notes <book_dir> <chapter_id> --pages 109,110,111

# 并行（≥12 页的章；批首页衔接自动用上一页 OCR 末行）
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py \
  body <book_dir> <chapter_id> --pages 089-108 --parallel 3

# MiniMax-M3 失败 2 次后，切 Kimi 核对
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py \
  body <book_dir> <chapter_id> --pages 108 --provider kimi --model kimi-k2.7-code
```

默认模型由 DSH 当前选择提供；任务执行沿用该任务已经确认的主模型与兜底顺序。

**禁止使用 Agent 工具派发 P3 Worker 任务。** Agent 子代理会自发探索（重读 SKILL.md、
运行 verify 脚本、调试输出），3 页任务耗费 32 步 12 分钟。worker_call.py 直接调 API，
无探索空间，同样 3 页在 1-2 分钟内完成。

### 2. 当前任务内的自主核查与修复

DSH 编排者可以直接读取当前任务的原页图片和 PDF，可以依据原页证据创建或编辑任务内的正文、注释、结构、术语和审校结果。定位问题、修复、验证和续跑属于已有任务授权，不按 diagnose、transcribe 或 verify 等阶段重复确认。子代理按问题分工，不要求复制整份规格才能派发。

原始输入、凭证、程序规则、预算和执行审计记录保持保护；修正结果后必须由程序重新验证，不能改写状态或验收报告冒充成功。改变目标、输入、模型、预算上限或外部发布需要用户明确授权。已有批量转写仍使用 bounded_chapter.py，不另建并行转写绕过预算。此处授权规则替代本文件中与其冲突的角色限制。

### 4. 审计追踪（provenance，已实现为硬门禁）

worker_call.py 每次调用自动写入 `ai_convert/worker_audit.jsonl`；
ocr_rebuild_page.py（task=`ocr_rebuild`）与 spotcheck_page.py（task=`spotcheck`）
也各自写入。**gate_check 的章间/出口门禁会验证每个 body JSON 都有对应的
audit 记录**：有记录章节中出现无记录页面 → BLOCKED（用 worker_call.py 重跑
该页恢复出处）；全章零记录 → WARNING（早于审计机制的遗留章节，人工确认）。

门禁同时验证上一章的 `similarity_report/` 与 `actions/` 文件已清空
（未处理的可疑/阻断项不允许带入下一章）。

gate_phase2 另有 **toc→chapters 覆盖硬检查**：toc.json 中每个
chapter/post_body 条目必须落在 chapters.json 某条目页范围内，未覆盖
即 BLOCKED（front_matter 未覆盖为 WARNING）。下游 verify --all /
provenance / assemble 均以 chapters.json 为唯一真相来源，切分遗漏
会在全链路静默——必须在 Phase 2 出口拦截。确属不应导出的条目，
把 toc.json 该条目 role_hint 改为 `back_matter`，不得绕过。

### 5. 审计器降级顺序（worker_call 内置）

每批落盘后自动审计（截断/缺 marker/低覆盖/欠分段/transition 误判）。
flag → 先带修复附注**视觉重试 1 次** → 仍 flag → OCR 重建 + 跨模型
SPOTCHECK（按 SKILL.md《OCR 重建协议》）。绝不在首个 flag 直接改道 OCR。

## hooks 配置（已于 2026-07-07 安装；未安装时 gate_check 会给 WARNING）

在 `~/.kimi-code/config.toml` 末尾添加（事前拦截层；即使未安装，
provenance 门禁也会事后抓到越权产物）。
**⚠️ command 必须用绝对路径**——config.toml 是全局配置，相对路径在其他
项目 cwd 下会因 python3 找不到文件而 exit 2，误拦一切工具调用；
guard 的拦截模式是项目特定的，在其他项目中不匹配即放行：

```toml
[[hooks]]
event = "PreToolUse"
matcher = "ReadMediaFile"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py read_media"
timeout = 5

[[hooks]]
event = "PreToolUse"
matcher = "Write"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py write"
timeout = 5

[[hooks]]
event = "PreToolUse"
matcher = "Edit"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py edit"
timeout = 5

[[hooks]]
event = "PreToolUse"
matcher = "Read"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py read"
timeout = 5

[[hooks]]
event = "PreToolUse"
matcher = "Bash"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py bash"
timeout = 5

[[hooks]]
event = "PreToolUse"
matcher = "Agent"
command = "python3 <PIPELINE_WORKSPACE>/.kimi-code/skills/fnm-ai-convert/scripts/harness_guard.py agent"
timeout = 5
```

拦截范围：
- `read_media`：页面图片（编排者禁看图，SPOTCHECK 经 worker_call 派发）
- `write`：body/notes JSON 直写、scripts/ 写入、golden/ 写入、
  账本文件（worker_audit.jsonl / raw_pages*.json / provenance_baseline.json）
- `edit`：scripts/、golden/、账本文件（body/notes 的元数据 Edit 修复仍允许）
- `read`：golden/（评测禁区）
- `bash`：重定向/tee/sed -i/内联 python 写 body/notes JSON 与账本文件；
  golden/ 读写（golden_diff.py 除外）；scripts/ 的修改与删除
- `agent`：P3 Worker 任务派发（必须走 worker_call.py）；结构化判据——
  prompt 涉及 page_images/ 或 edits/body|notes 却未携带任何 WORKER_SPEC_*
  B面全文 → 拦截
