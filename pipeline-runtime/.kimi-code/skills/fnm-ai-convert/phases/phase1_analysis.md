# Phase 1 — Book Analysis

> **入口门禁** [编排者]: `gate_check.py <book_dir> --phase 0` 必须 PASSED。
> **出口门禁** [编排者]: `gate_check.py <book_dir> --phase 1` 必须 PASSED。
> 本文件分 A面（编排者流程）与 B面（Worker 规格）。

---

# A面 — 编排者流程

## 1.0 TOC 预判断（快速初筛）[编排者]

先检查 toc.json 中是否有尾注相关条目，如 `note`。

- 有 → `book_type` 很可能是 `endnote_only` 或 `mixed`，`note_location` 很可能是 `book_end_notes`
- 无 → 可能是 `footnote_only` 或 `mixed`，需采样确认

## 1.1 采样选页 [编排者]

**采样范围**: 当前处理章节的 9 页（前 3 + 中间 3 + 末尾 3），不是全书。
中间页应选有脚注的页面（用 OCR 文本粗筛：含上标模式或 fnBlocks 非空的页优先）。

## 1.2 派单观察任务 [编排者 → Worker]

9 页拆成两批（5 + 4，遵守 ≤8 页/批）。每批 context = B面 `WORKER_SPEC_P1_SAMPLING`
全文 + 填好的模板（含每页的 OCR 参考摘录）。
Worker 输出写到 `$OUT_DIR/worker_out/sampling_batchN.json`。

## 1.3 汇总为 book_analysis.json [编排者]

综合 Worker 的逐页观察，写入 `$OUT_DIR/book_analysis.json`。
逐页观察之间冲突时：以多数页为准；仍不确定 → 加采样 3 页重派，绝不臆断。

```json
{
  "book_type": "footnote_only | endnote_only | mixed | no_notes",
  "note_numbering": "per_page | per_chapter | continuous | symbols",
  "note_location": "per_page_bottom | chapter_end_notes | book_end_notes | mixed",
  "endnote_definition_has_printed_number": true,
  "chapter_title_case": "preserve | upper",
  "language": "fr | en | de | zh | ...",
  "text_flow": "latin | cjk | mixed",
  "cjk_script": "traditional | simplified | mixed | null",
  "writing_direction": "horizontal | vertical",
  "quote_style": "curly | straight | guillemet | corner_bracket",
  "header_pattern": "regex or description",
  "footer_pattern": "regex or description",
  "footnote_separator": "horizontal line | blank line | none",
  "total_pages": 608,
  "ocr_footnote_quality": "good | partial | poor",
  "bibliography": {
    "kind": "book | paper",
    "title": "书名或论文名",
    "subtitle": "",
    "original_title": "Original Title",
    "authors": "作者（多人用分号分隔）",
    "translators": "",
    "publisher": "出版社（书籍）",
    "journal": "期刊名（论文）",
    "year": "2024",
    "volume": "",
    "issue": "",
    "isbn": "",
    "doi": ""
  },
  "worker_profile": "（可选）本书特殊体例的短文本，将由 worker_call 注入 P3 prompt 的 <<<BOOK_PROFILE>>> 位置"
}
```

**文字系统字段（跨页拼接与校验的行为依据，中文书必填）**：
| 字段 | 取值与影响 |
|------|-----------|
| `text_flow` | `latin`：拉丁文为主（拼接空格规则）；`cjk`：中文为主（**跨页拼接永不加空格**，欠分段检查降级）；`mixed`：混排（逐拼接点按两侧字符文字系统判定） |
| `cjk_script` | 中文书的字形：`traditional` / `simplified` / `mixed`；非中文书填 `null`。`traditional` 时 verify 可标记"繁体书引文被转简体" |
| `writing_direction` | `horizontal`（默认）/ `vertical`（竖排：行从上到下、列从右到左；页码/版式判定与拼接均按竖排规则） |
| `quote_style` | 原书引号字形：`curly`（“”）/ `straight`（"）/ `guillemet`（«»）/ `corner_bracket`（「」）——转写保真的依据 |
| `worker_profile` | （可选，3–8 行）本书**特殊体例**给 P3 Worker 的强指令——只写全局规格覆盖不到、且已从页图确认的事实（如"脚注跨页续段高发""题页为双行数字+标题"）。worker_call 会原样注入 B面 `<<<BOOK_PROFILE>>>` 位置（零容忍禁忌清单之后）。不写全局规则已有内容，不写推测。 |

### 关键字段说明（编排者判定逻辑）

**`book_type`** — 书籍整体类型：
| 类型 | 说明 |
|------|------|
| `footnote_only` | 只有页脚注，每页/每章底部有注释 |
| `endnote_only` | 只有尾注，所有注释都在全书末尾，按章分组 |
| `mixed` | 两种都有：页底符号编辑注 + 书末/章末数字尾注 |
| `no_notes` | 全书没有脚注/尾注 |

映射规则：Worker 观察多数页 `note_position=page_bottom` 且 `markers=digits` → footnote_only；
多数 `none_visible` 且 TOC 有 notes 条目 → endnote_only；页底 symbols + 章/书末 digits → mixed。

**`endnote_definition_has_printed_number`** — 尾注定义是否含印刷编号前缀
（来自 Worker 的 `definition_starts_with_number` 字段）：
| 值 | 示例 |
|------|------|
| `true`（默认） | `[^1]: 1. Citation de Virgile...` |
| `false` | `[^1]: Voir Tom ROCKMORE...` |

**`chapter_title_case`** — 来自 Worker 的 `chapter_title_all_caps`：
`preserve`（默认，保留原书大小写）或 `upper`（全大写排印，如 `## LEÇON DU 10 JANVIER 1979`）。

**`note_numbering`** — 编号规则：
| 规则 | 说明 |
|------|------|
| `per_page` | 每页重新编号 → Phase 3 anchor 用 `[^p25_1]` 页前缀格式 |
| `per_chapter` | 每章从 1 开始 → anchor `[^1]` |
| `continuous` | 全书连续编号 → anchor `[^123]` |
| `symbols` | 只有符号标注 |

判定：对比相邻采样页的 marker 编号——下一页回到 1 = per_page；章内递增 = per_chapter。

**`note_location`** — 决定 Phase 3 的注释处理方式与 marker 预扫描通路：
| 位置 | Phase 3 处理 |
|------|----------|
| `per_page_bottom` | 同页封闭约束，逐页收定义；**marker 预扫描永久关闭** |
| `chapter_end_notes` | 章首预收集（NOTES delegate）+ 预扫描校准 |
| `book_end_notes` | 读 note_pages 范围预收集 + 预扫描校准 |
| `mixed` | 数字尾注预收集 + 每页收符号注 |

**`ocr_footnote_quality`** — OCR 对脚注的分离质量（来自 Worker 的 `ocr_footnote_match` 多数值）：
`good` / `partial` / `poor`。`poor` 时 Phase 3 marker 预扫描直接走通路二（不启用 hints）。

## 出口门禁 [编排者]

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/gate_check.py "$BOOK_DIR" --phase 1
```

---

## 任务参数模板 [编排者填写，附在 B面全文之后]

发送前自检：**不得残留未替换的 `{占位符}`**。

```
【任务类型】P1 — 采样页版面观察
【书目录】{BOOK_DIR 绝对路径}
【本批页面】{页号列表}
【页面图片】（按页序，每行一个绝对路径）
{IMAGE_ABS_PATH_1}
【每页 OCR 参考】（用于 ocr_footnote_match 判断；截取该页 OCR 的脚注区/fnBlocks 部分）
--- page {N} ---
{OCR_EXCERPT_N}
【输出文件】{OUT_DIR}/worker_out/sampling_batch{N}.json
按 WORKER_SPEC_P1_SAMPLING 规格逐页观察，输出单个 JSON 文件。
```

---

# B面 — Worker 规格

<<<WORKER_SPEC_P1_SAMPLING BEGIN>>>

你是视觉 Worker。页面图片已随本次调用直接提供（原生多模态输入）。
任务：对【本批页面】逐页观察版面结构并回答固定问题。**只观察、只报告，不转写正文。**

## 每页必须回答的观察项

对每一页输出一个观察对象，所有字段必填（不适用填 `null`）：

```json
{
  "page": 30,
  "note_position": "page_bottom | chapter_end_heading | none_visible",
  "note_markers_seen": "digits_superscript | symbols | both | none",
  "marker_examples": ["² 紧跟在 'Walpole' 之后", "* 紧跟在 'politique' 之后"],
  "header_content": "6 | Naissance de la biopolitique",
  "footer_content": null,
  "page_number_location": "header_outer | header_center | footer_center | footer_outer | none",
  "separator_style": "horizontal_line | blank_gap | notes_heading | none",
  "definitions_at_bottom": 2,
  "definition_starts_with_number": true,
  "chapter_title_on_page": false,
  "chapter_title_all_caps": null,
  "text_script": "latin | cjk_traditional | cjk_simplified | mixed",
  "writing_direction": "horizontal | vertical",
  "quote_glyphs_seen": "curly “” | straight \" | guillemet «» | corner 「」 | none",
  "ocr_footnote_match": "good | partial | poor"
}
```

## 观察方法（逐项）

1. **note_position**: 页面底部（分隔线以下）有没有小字号注释块？
   有 → `page_bottom`。页面是 "NOTES" 标题开头的整页注释列表 → `chapter_end_heading`。
   都没有 → `none_visible`。
2. **note_markers_seen**: 正文中寻找**字号明显小于正文、位于基线上方**的标记。
   数字（¹²³）→ `digits_superscript`；符号（* † ‡）→ `symbols`；两种都有 → `both`。
3. **marker_examples**: 每种标记举 1-2 例，格式"标记 + 紧邻的词"。逐字转写所见。
4. **header_content / footer_content**: 页面最顶部/最底部窄条里的文字原文。没有 → `null`。
5. **page_number_location**: 页码在哪。外侧=靠书口，`none`=本页无页码。
6. **separator_style**: 正文与页底注释之间是什么：细水平线 / 一段空白 / "NOTES"标题 / 无。
7. **definitions_at_bottom**: 页底注释块里有几条独立定义（按起始标记数）。没有 → `0`。
8. **definition_starts_with_number**: 页底/注释页的定义是否以 "1. " "2. " 这类印刷编号开头。
   本页无定义 → `null`。
9. **chapter_title_on_page / chapter_title_all_caps**: 本页是否有章标题；有的话是否全大写排印。
10. **text_script**: 页面正文的文字系统：纯拉丁 → `latin`；纯繁体中文 → `cjk_traditional`；
    纯简体中文 → `cjk_simplified`；中英混排或繁简混排 → `mixed`。
11. **writing_direction**: 文字行走向：横排（行从左到右）→ `horizontal`；
    竖排（行从上到下、列从右到左）→ `vertical`。
12. **quote_glyphs_seen**: 页面上实际出现的引号字形（弯引号/直引号/法文引号/中文角引号）。
13. **ocr_footnote_match**: 对比【每页 OCR 参考】——你在图上看到的页底定义，OCR 里都有吗？
    全有且独立成块 → `good`；部分有/混在正文里 → `partial`；基本没有 → `poor`。

## 输出

全部页的观察对象合成一个 JSON 文件，用 file 工具写到【输出文件】：

```json
{"task": "P1", "pages": [ {…page对象…}, {…} ]}
```

## 禁令

1. ❌ 不转写正文段落——本任务只做版面观察
2. ❌ 不猜测：看不清的字符写 `[?]`，判断不了的字段填 `null` 并在
   `"issues": ["..."]` 里说明
3. ❌ 不运行任何脚本；只写【输出文件】这一个文件
4. ✅ 输出前自检 JSON 可解析

<<<WORKER_SPEC_P1_SAMPLING END>>>
