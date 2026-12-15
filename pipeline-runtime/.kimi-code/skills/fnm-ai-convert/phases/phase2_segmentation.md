# Phase 2 — Chapter Segmentation

> **入口门禁** [编排者]: `gate_check.py <book_dir> --phase 1` 必须 PASSED。
> **出口门禁** [编排者]: `gate_check.py <book_dir> --phase 2` 必须 PASSED。
> 本文件分 A面（编排者流程）与 B面（Worker 规格）。
> 本 phase 主体是数据工作（toc.json + book_analysis.json）；只有尾注区边界侦察需要 Worker。

---

# A面 — 编排者流程

## 2.1 章节边界 [编排者]

基于 toc.json 的 role_hint 构建每章的 start/end page:

| role_hint | 切分行为 |
|-----------|---------|
| `chapter` | **主切分** — 每个 chapter → 独立 `.md` |
| `front_matter` | 噪声页（封面/版权/插图列表）**不导出**；实质内容（Preface 等）须导出，见下 |
| `post_body` | **必须导出** — 附录/尾声/后记均为实质内容，见下 |
| `container` | **不切分** — 其子 chapter 才切分 |
| `endnotes` | **不切分** — 内容分配到各章 |
| `back_matter` | **不导出**（References / Index） |

```
章 N 范围 = [该条目 target_pdf_page, 下一个 export 条目 target_pdf_page - 1]
最后一章 end_page = endnotes/back_matter 的 target_pdf_page - 1
```

> **覆盖性硬门禁**：出口门禁会逐条核对 toc.json 中每个 chapter / post_body
> 条目是否落在 chapters.json 某条目页范围内，未覆盖即 BLOCKED
> （front_matter 未覆盖为 WARNING）。下游全链路（verify --all / provenance /
> assemble_book）均以 chapters.json 为唯一真相来源——切分阶段漏掉的内容
> 不会再被任何后续门禁发现，必须在出口处拦截。
> 确属不应导出的条目：把 toc.json 该条目 role_hint 改为 `back_matter`，
> 不得留着 export 角色绕过门禁。

### 章节 ID 约定（与 golden 对齐，强制）

- ID 按**导出顺序**三位零填充连续编号：`001`, `002`, `003` …
- **第一个主章节（chapter）= `001`**，主章编号必须连续——这是 golden_diff
  对齐的基础，任何非主章内容都不得顶乱主章编号。
- `container`、`endnotes`、`back_matter` 不进入 `chapters.json`。
- **`post_body` 是 chapters.json 的正式条目**：id 紧接主章序列续编
  （如主章到 `013`，则附录 = `014`、尾声 = `015`），并标注
  `"role_hint": "post_body"`。之后 Phase 3/4 对其与主章完全同构：
  worker_call 转写、finalize_chapter.sh 收尾、章间门禁、provenance、
  全书装配均自动覆盖，无需任何特殊通道。
- **`front_matter` 实质内容**（罕见）：优先并入相邻首章页范围随章导出；
  确需独立成文的（篇幅长且与首章不连续），作为 chapters.json 首条目、
  使用非数字 id（如 `"fm1"`）——golden_diff 只对齐数字 id 主章。
- 主章不要用 "intro" 之类的非数字 ID——会导致 golden_diff 全部匹配失败。

## 2.2 尾注书的 note_pages [编排者调度 + Worker 侦察]

对于 `book_type == "endnote_only"` 或 `"mixed"`：

1. 从 toc.json 的 endnotes 条目得到尾注区的大致页范围
2. 派 NOTESCOUT 任务（B面 `WORKER_SPEC_P2_NOTESCOUT`，≤8 页/批）覆盖整个尾注区，
   Worker 逐页报告：章标题、首末注号、编号重置点
3. 编排者依据返回结果切出每章的 note_pages 范围：
   - **每章编号从 1 重置** → 正常"编号回绕"，是章边界信号
   - **一页可含多章注释** → 注号从大跳小（92→1）或页内出现章标题 = 章边界，
     该页同时记入两章的 note_pages
   - 常见格式："Notes to Chapter 3"、"Notes to pages 45-78"、"### 1. Chapter Title"
4. 记录每章 `note_pages: [start_pdf_page, end_pdf_page]`

> **注意**：note_pages 是**预估范围**，Phase 3 转写时若发现 body 页混入注释列表
> （或反之）按 phase3 B面的交替处理规则修正。

## 2.3 层级标题 [编排者]

TOC 中的节/小节标题记为 `toc_subsections`（Phase 3 转写中会追加正文内发现的标题）。

## 输出 [编排者]

写入 `$OUT_DIR/chapters.json`:

```json
[
  {
    "id": "001",
    "title": "Introduction",
    "start_page": 18,
    "end_page": 37,
    "note_pages": null,
    "toc_subsections": [
      {"title": "Psychological Interiority", "page": 18, "depth": 2}
    ]
  },
  {
    "id": "002",
    "title": "1. The Perils of Imagination",
    "start_page": 38,
    "end_page": 77,
    "note_pages": [348, 355]
  }
]
```

## 出口门禁 [编排者]

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/gate_check.py "$BOOK_DIR" --phase 2
```

---

## 任务参数模板 [编排者填写，附在 B面全文之后]

发送前自检：**不得残留未替换的 `{占位符}`**。

```
【任务类型】P2 — 尾注区章边界侦察
【书目录】{BOOK_DIR 绝对路径}
【本批页面】{尾注区页号列表}
【页面图片】（按页序，每行一个绝对路径）
{IMAGE_ABS_PATH_1}
【输出文件】{OUT_DIR}/worker_out/notescout_batch{N}.json
按 WORKER_SPEC_P2_NOTESCOUT 规格逐页侦察，输出单个 JSON 文件。
```

---

# B面 — Worker 规格

<<<WORKER_SPEC_P2_NOTESCOUT BEGIN>>>

你是视觉 Worker。页面图片已随本次调用直接提供（原生多模态输入）。
任务：这些页面属于全书的**尾注区**。逐页侦察章边界信号。
**只报告结构，不转写注释全文**（全文提取是 Phase 3 的任务）。

## 每页报告

```json
{
  "page": 348,
  "chapter_headings_seen": ["Notes to Chapter 3"],
  "first_note_number": 22,
  "last_note_number": 41,
  "number_resets": [
    {"last_before_reset": 92, "restart_at": 1, "position": "页面中部，紧跟标题 'Notes to Chapter 4' 之后"}
  ],
  "issues": []
}
```

## 侦察方法

1. **chapter_headings_seen**: 页面上所有像章分组标题的文字，**原文逐字转写**
   （如 "Notes to Chapter 3"、"Notes to pages 45-78"、"1. La bombe Sartre"）。没有 → `[]`。
2. **first_note_number / last_note_number**: 该页第一条和最后一条注释定义的印刷编号。
   注释定义特征：以"数字 + 句号 + 空格"开头的条目（如 `22. Ibid., p. 75.`）。
3. **number_resets**: 页内出现编号从大跳小（如 …92 之后出现 1）→ 记录重置点及其
   在页面上的位置描述。没有 → `[]`。
4. 该页看起来根本不是注释列表（是正文/索引/空页）→ 全部数字字段填 `null`，
   在 `issues` 里写一句实际内容描述。

## 输出

全部页合成一个 JSON 文件，用 file 工具写到【输出文件】：

```json
{"task": "P2", "pages": [ {…page对象…}, {…} ]}
```

## 禁令

1. ❌ 不转写注释定义全文——只记编号和标题
2. ❌ 不猜测：编号被裁切/模糊 → 该字段填 `null` + issues 说明
3. ❌ 不运行任何脚本；只写【输出文件】这一个文件
4. ✅ 输出前自检 JSON 可解析

<<<WORKER_SPEC_P2_NOTESCOUT END>>>
