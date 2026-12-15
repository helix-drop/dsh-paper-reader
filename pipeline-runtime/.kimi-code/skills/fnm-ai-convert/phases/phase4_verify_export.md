# Phase 4 — Verify + Export

> 当前默认控制器为 `bounded_chapter.py`。正常通过仍调用原装配器和Markdown检查；未通过则导出待核查稿及结构化原件，保持检查失败状态。以下检查继续适用，其中额外模型抽验或修复不能突破每页两轮预算。

> 2026-09-10 更新：章级校验同时生成 marker_review 报告。OCR 候选与正文分歧需要独立原图审核，不能以重跑 OCR 或修改候选数字消除。抽验应包含高风险页与无注号页，可运行 `marker_review.py <book_dir> <chapter_id> --sample 3 --provider xai`，使用与正文转写不同的模型。观察不完整、位置不符或数量不符时仍阻止导出。已有内容的修复先保存为候选，正文或注释内容变化还须通过 `candidate_review.py`，然后由 `candidate_workflow.py` 检查是否可采用。候选待核查不等于修复完成。

> **入口门禁** [编排者]: `gate_check.py <book_dir> --phase 3c` 必须 PASSED。
> 本文件分 A面（编排者流程）与 B面（Worker 规格）。

---

# A面 — 编排者流程

## 4.1 — 全书校验 [编排者，纯脚本]

### 4.1.1 章级 JSON 校验（v2 schema）

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/verify_page_json.py "$BOOK_DIR" --all
```

会跑每章的：body schema + 单页校验、notes 内部一致性、跨页 continues 配对、
body anchors ↔ notes definitions 1-1 对账、裸上标残留扫描、跨页断词检测。
同时对每章运行**双 OCR 交叉验证**（PaddleOCR + MineRU + 主 OCR，取最高匹配），
正文和注释相似度 < 0.70 时写入结构化报告
`ai_convert/similarity_report/chapter_NNN.json`（详见 Phase 3 §3.A4 的处理流程）。

**有 similarity_report 产出时**，必须在 4.2 视觉抽验**之前**完成编排者介入核查
（完整流程见 Phase 3 §3.A4 ①–⑥ + 修复流程）：
- 逐条对比 `flagged_pages` 和 `flagged_notes` 中的 OCR 原文 vs Worker 原文；
- 假阳性 → 立即写入 `similarity_waived` 到对应页 `metadata.issues`；
- 真实捏造 → 逐条重派 Worker；**仅当审核拒答**（审计日志可查）才从 OCR 重建；
- 全部处理完毕后重跑 verify 确认无残留 flag。
4.2 的视觉抽验应**优先覆盖** similarity_report 中已标记但尚未被 waive 的页面。

**新增门禁与对应处置**（这些是 2026-07 加的，报错文字与老门禁不同，别按老经验猜）：

| 报错关键词 | 含义 | 处置 |
|---|---|---|
| `filler standing in for a missing definition` | 定义是占位符（`[?] Definition not found`／`未找到`／`N/A`）。**填充比空缺危险**——空缺显眼，填充读起来像内容 | **重派该页**；仅当该页确因内容审核被拒（审计日志可查）才走 `recover_note_from_ocr.py --replace-illegible` |
| `note numbering gap at the chapter seam` | 注号在**章界**丢失。全书连续编号时，per-chapter 连续性两边都看不见 | 看页图定位缺号在哪页，**重派该页**；确属原书跳号则 `note_gap_waived` |
| `under-segmented as a whole` | **整章**欠分段，不是几页 | 整章重转，带明确的分段指令 |
| `edge continuity not checked` | 首/末页校验失败，章边缘**未检查**。**不要把"没报边缘错"当成通过** | 重派那一页，再重跑 |
| `covers only X of the OCR text` | 该页 8-gram 覆盖率偏低 | 先排除 OCR 版面顺序打乱／跨页归属漂移；确属漏字才重转 |
| `N 个 marker 不是对象（旧格式残留）` | 早期版本产出的裸整数／裸字符串 marker | 该页读入时会自动规范化；重跑 verify 即可，仍报则重派该页 |

### 4.1.2 章 Markdown 装配校验

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/verify_output.py \
  "$OUT_DIR/chapters/" --logs "$OUT_DIR/logs"
```

| 类别 | 含义 |
|------|------|
| `orphan_ref` / `orphan_def` | 正文/NOTES 区 anchor 与定义不匹配 |
| `duplicate_ref` | 同 anchor 在正文出现多次 |
| `empty_def` | NOTES 区某条定义为空 |
| `ref_gap` / `notes_region_gap` | 编号跳号 |
| `bare_superscript` | 残留 `¹²³⁴⁵⁶⁷⁸⁹` |
| `bad_footnote_block` | `[footnote]` 块格式错 |
| `suspect_bare` | 句末数字疑似漏标 anchor |
| `empty_quotes` / `empty_brackets` | OCR 噪声残留 |

**目标：每类计数归零**。

### 4.1.3 确定性纠错扫描（已知视觉/OCR 误读模式）

对装配后 md 扫描下列高风险模式（来自 golden 处理经验），命中即列入修正清单：

| 模式 | 正确形态 | 说明 |
|------|---------|------|
| `<sup>e</sup>`、`°`、`º`、`®` 接在罗马数字/数字后 | 序数 `XVIIIe` `XIXe` `2e` `1re` | 法语序数上标误读（`n°` 编号除外，保留） |
| `Xvr` `xvm` `xvurr` 等 | `XVI` `XVIII` 等 | 装饰性罗马数字误读 |
| 词中 `- `（连字符+空格） | 拼回完整词 | 断词残留（`reven- dications` → `revendications`） |
| `réτribué` 类希腊字母混入 | 按上下文修正 | 字形混淆 |
| 段首小写字母（正文段） | 与上一段合并 | 跨页段落漏合并的可见残留（改源 JSON 的 continues_* 后重装，不直接改 md） |
| 连续 3+ 空行、`*NOTES*` 残留 | 清理 | 装配噪声 |

只修**能由 PDF 或上下文确认**的错误；有争议的位置派 SPOTCHECK 任务复核。

## 4.2 — 视觉抽验 [编排者调度 + Worker]

对每章选 2-3 页（优先：有编辑注的页、跨页段落的页、章首页），
派 SPOTCHECK 任务：context = B面 `WORKER_SPEC_P4_SPOTCHECK` 全文 + 模板
（附页面图片路径 + 该页对应的装配 md 片段）。
Worker 只报告差异，不改任何文件。编排者汇总 discrepancies 进入 4.3 修正。

## 4.3 — 修正 [编排者]

### 4.3.0 — 阻断诊断顺序（**先读这一条，否则十有八九在修假象**）

**页级校验失败会让章级对账成片产生假阻断。** 一页 schema 不过就被剔出页集，
它上面的 marker 于是全都"不存在"，章级对账立刻报出一串
`anchor [^N] defined in notes but never referenced in body`。这些 anchor 明明
好端端在正文里。verify 自己在 WARNING 里说了 `orphan-anchor errors may be
artifacts`，但 BLOCKED 排在输出前面，很容易直接扑上去修表象。

实测四例，每次都是同一个形状：

| 案例 | 报了几条 | 真实缺陷 |
|---|---|---|
| 民困愁城 ch020 | 2 | **1 个** marker 漏登记 markers[] |
| Biopolitics ch011 | 9 | **4 处** paragraph_summary 算术不符 |
| Biopolitics ch001 | 8 | **3 处**（旧格式 marker／regions 漏登／连续性） |
| Heidegger ch015 | 13 | **整章欠分段**（4 页只是露出水面的部分） |

**所以顺序是：**

1. 先看输出里有没有 `failed per-page validation` 或 `edge continuity not checked`。
   **有就先修页级**，别看后面那堆 orphan。
2. 页级干净后重跑 verify，看还剩什么——多数情况下少一大半。
3. 剩下的才逐条重派对应页（见 4.3.1）。

### 4.3.1 — 修复手段：**重派该页**

检出的缺陷**一律通过重派对应页解决**，不做下游的机械修补：

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/worker_call.py body \
  "$BOOK_DIR" <chapter> --pages <页号>
```

重派后**必须重跑 triage 与 verify**——重转本身会引入新缺陷（实测一次重派 9 页
冒出 7 个假锚点，把 `(22)` 这类括号页码引注和「參見註腳166」这类交叉引用当成了
上标；一个混进注号区间的假锚点就让连续性门禁报出两百多个"缺号"）。

> ⚠️ **重派必须用与原转写相同的 provider/model。** 查 `worker_audit.jsonl`，看**该页
> 最后一次** `task=body` 记录的 `provider`/`model`——不是全书众数，也不是当前默认值。
> 一本书里各页来路可以不同（民困愁城实测：doubao-pro 181 页、minimax-m3 75 页、
> ark 11 页，还有 9 页曾由已停用的 doubao-lite 转过、后被 minimax-m3 覆盖）。
> 若该书**没有审计日志**（2026-07 中旬前转的书都没有），先拿 1 页试点并与现有文本
> 逐字比对，确认没有斜体/引号/上标退化再批量跑。实测 Mad_acts：原书用
> `opencode_go / minimax-m3`，改用 `doubao-seed-2.0-pro` 重派同一页——目标问题
> 没修好，反而**丢掉全部斜体标记、把直引号改成弯引号**（两者都是规格明令保留的）；
> 换回 minimax-m3 后目标问题一次修好、排版标记全部保留。
> **这类退化没有任何门禁会报**——斜体和引号字形不在任何一致性检查的覆盖范围内，
> 只能靠"用对模型"从源头避免。重派前先查审计日志，这一步不能省。

**唯一例外：内容审核拒答。** 模型拒绝处理该页内容时，重派多少次都是同一结果，
此时才允许从 OCR 底本重建：

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/recover_note_from_ocr.py \
  "$BOOK_DIR" <chapter> <page> --anchor '[^N]' \
  --moderation-page <page> --from-text '…' --to-text '…' --evidence '…'
```

该工具会去 `worker_audit.jsonl` 查证该页确有 `moderation_refusal` 记录**且回落
通道同样拒答**，查不到就拒绝执行。**网络失败、限额、超时、转写质量差都不是理由**
——那些重派就能解决。

> ⚠️ 曾经存在 `reclassify_footnote.py` / `renumber_note.py` / `insert_marker.py`
> 三个直接改写 body/notes 的工具，**已于 2026-07 停用**（移入 `scripts/_retired/`）。
> 停用原因见该目录 README：它们的立论「重派通常重犯同样错误」只有一本书一次经验
> 支撑，而同期的自动推断规则实测更差——连续性规则全语料 65 处提议只有 1 处能从
> 底本证实，其余误判于无标点古文引文块、被写进正文的书眉、书名页与章节边界。
> `triage_chapter.py --apply` 同时停用，该工具现在只检测、只报告。

### 4.3.3 — 通用原则

- 数据问题（缺定义、anchor 错号）→ 改 body / notes JSON（元数据字段），
  重跑 `assemble_chapter.py <book> --chapter <NNN>`
- **text 内容修改必须经 Worker 视觉确认**（派单页 BODY 或 SPOTCHECK 任务），绝不手改
- 段落断裂 → 改对应页 `continues_*` 字段
- 修正方式**只增不减**——不删除内容
- `assemble_chapter.py` 幂等，可重复运行

### 4.3.4 — 可选批量纠错

对**全局性、机械性**错误（4.1.3 确认的模式），用 `apply_corrections.py` 做有序 find/replace：

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/apply_corrections.py \
  "$OUT_DIR/chapters/" corrections.json
```

> 仅用于确定性全局替换；涉及内容判断的修正必须改源 JSON 后重装。

## 4.4 — Golden 评测（有 golden/ 对照的测试书必做）

```bash
python3 Book/golden_diff.py "$BOOK_DIR"            # 全书
python3 Book/golden_diff.py "$BOOK_DIR" --chapter 001   # 单章
```

指标记入 Final Summary。章节匹配率为 0 → 先检查章节 ID 约定（Phase 2）是否被违反。

**度量口径注意（实测教训）**：
- 段落匹配率对"超长段落型 golden"（如 Heidegger，golden 段落为多页巨块）失真，
  此类书以内容级指标为准
- difflib 全文相似度在散布微差（标点/断词风格）下有对齐脆性，会系统性低估
  （实测 80.7% 实为句级覆盖 87%）；跨章横向比较用**句级覆盖率**
  （golden 切句后 exact + 前缀命中占比）更稳健
- golden 自身存在制作缺陷（已实证三例：注区复制污染、段落压扁、局部漏文）——
  分数异常时先按图终审定责，再归因管线

## 4.5 — Export 与整书装配

章级产出位于 `$OUT_DIR/chapters/`，每章一个子文件夹 + 同名 `.md`，可直接拖入 Obsidian vault。

```
ai_convert/chapters/
├── 001-Avertissement/001-Avertissement.md
├── 002-LECON-DU-10-JANVIER-1979/002-LECON-DU-10-JANVIER-1979.md
└── …
```

**全书收尾单命令**（gate 3c → verify --all → verify_output → assemble_book，
分步断头面同 finalize_chapter 逻辑压缩为一条命令）：

```bash
bash .kimi-code/skills/fnm-ai-convert/scripts/finalize_book.sh "$BOOK_DIR" [--title "书名"]
```

产出 `ai_convert/book/<书名>/`：
- `00-<书名>.md` — 目录索引（Obsidian MOC，含每章 pdf 页范围与装配报告头）
- 按 chapters.json 顺序复制的全部章文件
- `<书名>-full.md` — **全书单文件（必产出，见 §4.5.1）**

**书级检查**（assemble_book 内置，任一 BLOCKED 不出书）：
章 md 齐全非空、文件名唯一、章间页码连续（间隙 WARNING——章间空白页属正常；
重叠 BLOCKED）、similarity_report 与 actions 已清零、
全书单文件命名空间化后 anchor 冲突必须为零。
`--allow-partial` 出带缺章标注的**草稿预览**（缺章与未清报告降为
WARNING(draft)，索引头标注"部分装配"）——草稿不是交付物。

### 4.5.1 — 全书单文件拼接与核验 [编排者，纯脚本]

`<书名>-full.md` 是**必产出交付物**，由 assemble_book.py 自动生成（无需任何 flag）。
文件结构（目录与章节顺序均以 chapters.json 为准）：

1. `# 书名`
2. `## 目录` — 每章一条 `[[#章标题]]（pdf 页范围）`，与 `00-<书名>.md` 索引同序；
   章标题重复时只有首个条目带链接；草稿模式下缺章以 `~~NNN（缺失）~~` 标注
3. 全部章节按 chapters.json 顺序拼接，章间以 `---` 分隔；
   footnote anchor 按章命名空间化（`[^N]` → `[^cNNN-N]`，refs 与 defs 同步机械重写）
   防跨章冲突

装配完成后编排者**必须核验**（任一不满足 → 修复后重跑 finalize_book.sh）：
1. assemble_book 输出行 `目录 N 条 / 章节 N` 两数相等
2. `head -40 <full.md>` 目视确认：目录条目按 chapters.json 顺序、每条页范围正确
3. 正式交付（非 --allow-partial）时目录中不得有 `（缺失）` 条目

> ❌ **禁止手工拼接**：绝不允许用 `cat` 或自写脚本把章文件连起来——
> anchor 未命名空间化会跨章冲突。全书单文件的唯一许可通道是 assemble_book.py。

## 4.6 — Final Summary

```
处理完成：
  总页数: N
  章节数: N
  注释定义总数: N（编号 N / 编辑符号 N）
  Vision Direct 页数: N
  OCR Fallback 页数: N
  marker 预扫描: 通路一 N 章 / 通路二 N 章（各章 coverage/dup_ratio/noise）
  定向修复次数: N（缺号找回 N / 多号复核 N）
  verify_output 残留: 0
  视觉抽验 discrepancies: N（已修 N）
  golden_diff: （如适用）章节匹配 N/N，段落相似度 …
  装配验证: N 章全部通过
  全书单文件: <书名>-full.md（目录 N 条 = 章节 N，anchor 冲突 0）
```

---

## 任务参数模板 [编排者填写，附在 B面全文之后]

发送前自检：**不得残留未替换的 `{占位符}`**。

```
【任务类型】P4 — 页面图 vs 装配 md 抽验
【书目录】{BOOK_DIR 绝对路径}
【本批页面】{页号列表，≤8}
【页面图片】（按页序，每行一个绝对路径）
{IMAGE_ABS_PATH_1}
【每页对应 md 片段】
--- page {N} ---
{该页在装配 md 中对应的文本片段}
【输出文件】{OUT_DIR}/worker_out/spotcheck_batch{N}.json
按 WORKER_SPEC_P4_SPOTCHECK 规格逐页核对，输出单个 JSON 文件。
```

---

# B面 — Worker 规格

<<<WORKER_SPEC_P4_SPOTCHECK BEGIN>>>

你是视觉 Worker（原生多模态）。页面图片已随本次调用直接提供。
任务：逐页对照**页面图片**（原书事实）与【每页对应 md 片段】（转换产物），
核对下列清单并**只报告差异，绝不修改任何文件**。

## 每页核对清单

| 检查项 | 判定标准 |
|--------|---------|
| `content_complete` | 图片上的正文内容 md 里都有（无漏段、漏句） |
| `text_faithful` | md 文字与图片逐字一致（无改写、无润色、无编造） |
| `footnote_blocks_placed` | 图片页底的符号注（* † ‡）在 md 中以 `[footnote] \X …` 块挂在对应段落之后 |
| `markers_match` | 图片正文中的上标标记与 md 中的 `[^N]` 位置、数量一致 |
| `crosspage_merge` | 页首/页尾的跨页段落在 md 中正确合并（无硬断段、无重复、无漏字、无 `- ` 断词残留） |
| `heading_levels` | 章/节标题层级与大小写正确 |
| `header_footer_removed` | 页眉、页脚、页码没有混入 md 正文 |

## 输出格式

```json
{
  "task": "P4",
  "pages": [
    {
      "page": 30,
      "checks": {
        "content_complete": "ok",
        "text_faithful": "ok",
        "footnote_blocks_placed": "fail",
        "markers_match": "ok",
        "crosspage_merge": "na",
        "heading_levels": "ok",
        "header_footer_removed": "ok"
      },
      "discrepancies": [
        "图片页底有编辑注 '* M. F. : l'échec'，md 中对应段落之后没有 [footnote] 块"
      ]
    }
  ]
}
```

- 每项填 `ok` / `fail` / `na`（本页不适用）
- 每个 `fail` 必须在 `discrepancies` 里给出一条**具体**描述：引用图片上的原文 +
  md 中的实际形态（或缺失）。禁止"似乎不对"这类模糊表述。

## 禁令

1. ❌ 绝不修改 md、JSON 或任何文件——只写【输出文件】这一个报告
2. ❌ 不猜测：看不清的位置在 discrepancies 里注明 `[?]`
3. ❌ 不运行任何 verify / gate_check / assemble 脚本
4. ✅ 输出前自检 JSON 可解析

<<<WORKER_SPEC_P4_SPOTCHECK END>>>
