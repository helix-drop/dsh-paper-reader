# Phase 0 — Setup: OCR + TOC + Page Images

> **门禁**: 本 phase 无前置门禁（起始阶段）。
> **出口门禁** [编排者]: `gate_check.py <book_dir> --phase 0`。
> 本文件分 A面（编排者流程）与 B面（Worker 规格）。所有"看页面"的判断都派单给 Worker。

---

# A面 — 编排者流程

## 0-前置 — 新书接入 [编排者，纯脚本]

用户的接入方式是**直接把 PDF 手动放进 `Book/` 根下**。编排者开始 Phase 0 前先检查：

```bash
ls Book/*.pdf 2>/dev/null   # Book/ 根下有裸 PDF = 有新书待接入
```

对每个裸 PDF：

1. 文件夹名 = PDF 文件名去掉 `.pdf` 后缀、去首尾空格（其余字符原样保留）
2. `mkdir "Book/<文件夹名>"` → 把 PDF 移入
3. 移入后若文件名 ≠ `<文件夹名>.pdf`，重命名为 `<文件夹名>.pdf`（目录结构约定：
   书目录内**有且只有一个 PDF**，gate_check 按此查找）

```bash
# 示例：用户放入 Book/Histoire de la folie.pdf
mkdir "Book/Histoire de la folie"
mv "Book/Histoire de la folie.pdf" "Book/Histoire de la folie/Histoire de la folie.pdf"
```

接入完成后向用户确认书名与页数（`pdfinfo`），再进入 0-A。

## OCR 的角色

在双角色架构中，OCR 不是主数据源，而是**交叉验证参考**、**marker 预扫描输入**和**审核降级回退**：
- Phase 3 主路径（Vision Direct）由 Worker 从页面图片直接转写
- OCR 文本用于：与 Vision 转写结果对比（防幻觉/遗漏）、Phase 3 marker 预扫描校准、审核拦截时的降级底本
- **两个 OCR 引擎仍必须运行**——没有 OCR 验证的 Vision 转写不可信

## 0-A — OCR Generation（双引擎）[编排者，纯脚本]

### 目录结构约定

```
Book/<BookName>/
├── <BookName>.pdf                    # 输入PDF（唯一输入）
├── raw_pages_paddle.json             # Phase 0: PaddleOCR 输出（主底本）
├── raw_pages_mineru.json            # Phase 0: MineRU OCR 输出（对照验证）
├── raw_pages.json                    # Phase 0: 底本副本 = raw_pages_paddle.json
├── ocr_output/                      # Phase 0: OCR 引擎原始输出（整理存放）
│   ├── paddle/
│   └── mineru/
└── ai_convert/                      # Phase 0-4 产物目录
    ├── book_analysis.json           # Phase 1: 书籍分析结果
    ├── toc.json                     # Phase 0: 目录结构
    ├── chapters.json                # Phase 2: 章节切分
    ├── page_images/                 # Phase 0: 所有页 300 DPI PNG 图片（主数据源）
    ├── edits/                       # Phase 3: v2 双 JSON（body/ + notes/ + prescan/）
    ├── chapters/                    # Phase 3: 组装后的章节 Markdown
    ├── worker_out/                  # Phase 0/1/2/4: Worker 观察类任务的 JSON 输出
    └── logs/                        # Phase 3: 章节汇总日志
```

### 运行脚本

```bash
BOOK="<BookName>"
BOOK_DIR="Book/$BOOK"
OUT_DIR="$BOOK_DIR/ai_convert"
OCR_PADDLE_DIR="$BOOK_DIR/ocr_output/paddle"
OCR_MINERU_DIR="$BOOK_DIR/ocr_output/mineru"
mkdir -p "$OUT_DIR/chapters" "$OUT_DIR/page_images" "$OUT_DIR/edits" "$OUT_DIR/logs" "$OUT_DIR/worker_out"
mkdir -p "$OCR_PADDLE_DIR" "$OCR_MINERU_DIR"

# PaddleOCR (底本)
python3 .kimi-code/skills/fnm-ai-convert/scripts/paddle_ocr.py \
  "$BOOK_DIR/$BOOK.pdf" --out "$BOOK_DIR" --out-dir "$OCR_PADDLE_DIR" --model paddleocr-vl-1.6 --suffix paddle

# MineRU (对照)
python3 .kimi-code/skills/fnm-ai-convert/scripts/mineru_ocr.py \
  "$BOOK_DIR/$BOOK.pdf" --out "$BOOK_DIR" --out-dir "$OCR_MINERU_DIR" --suffix mineru

# 创建底本
cp "$BOOK_DIR/raw_pages_paddle.json" "$BOOK_DIR/raw_pages.json"
```

## 0-B — 分叉清理与环境自检 [编排者]

检查并删除历史运行遗留的 spec 分叉文件（规格唯一来源是 skill）：

```bash
# 如存在则必须删除——曾导致 Worker 读到过期 schema 全部验证失败
rm -rf "$OUT_DIR/phases"

# 历史运行遗留的散装 OCR 文本（内容可能错位）
rm -f "$OUT_DIR/page_images/"*_ocr.txt

# 宿主环境自检（单项）：确认宿主 CLI 可用（Kimi Code: kimi / opencode: opencode）
( kimi --version >/dev/null 2>&1 || opencode --version >/dev/null 2>&1 ) \
  || { echo "⚠️ BLOCKED: 宿主 CLI（kimi/opencode）均不可用"; false; }
```

> **混合调度架构**无需外部工具的配置检查——观察子代理使用宿主配置的多模态模型
> （见 SKILL.md 宿主映射表）。Phase 3 使用 worker_call.py 直接调 Worker API，
> 绕过 Agent 工具开销。

## 0-C — Page Image Extraction [编排者，纯脚本]

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/extract_page_images.py \
  "$BOOK_DIR/$BOOK.pdf" --out "$OUT_DIR/page_images" --dpi 300
```

> 先渲图再做 TOC，Worker 的一切任务都依赖 page_images/。

## 0-D — TOC Recognition [编排者调度 + Worker 视觉]

`visual_toc.py` 仅扫描候选页范围并渲染 PNG，**不调任何视觉模型**。
所有视觉判断由 Worker（子 Agent）完成，编排者只做汇总和计算。

### D.1 获取候选 + 渲染图片 [编排者]

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/visual_toc.py \
  "$BOOK_DIR/$BOOK.pdf" "$BOOK_DIR/raw_pages.json" \
  --out "$OUT_DIR/toc_draft.json" --img-dir "$OUT_DIR/page_images"
```

脚本输出 `toc_draft.json`：`candidate_pages`（候选页号）+ `per_page_ocr`（各页 OCR 摘要）。

### D.2 派单 T1（TOC 页确认与提取）[编排者 → Worker]

对 `candidate_pages` 分批（≤8 页/批）使用 **Agent 工具**派 T1 任务：
prompt = B面 `WORKER_SPEC_P0_VISION` 全文 + 填好的 T1 模板。
Worker（子 Agent）用 Read 工具读取图片，输出写到 `$OUT_DIR/worker_out/toc_t1_batchN.json`。
法语书目录常在书末（Table des matières）。

### D.3 构建条目（role_hint 极其关键）[编排者]

汇总 Worker 返回的条目，为每条分配 role_hint：

| role_hint | 含义 | 是否切分文件 |
|-----------|------|------------|
| `front_matter` | 短序言（< 5 页） | ✓ 独立文件 |
| `chapter` | **章**（主切分单位），含长 Introduction（≥ 5 页有脚注） | ✓ **主切分** |
| `container` | Part/篇级分组，自身无正文 | ✗ 不切分 |
| `post_body` | 课程简介、结语等 | ✓ 独立文件 |
| `endnotes` | 尾注区域 | ✗ 内容分配到各章 |
| `back_matter` | 索引、参考文献 | ✗ 不导出 |

> **container vs chapter 绝不能混淆**。container 不切分文件。

### D.4 确定 offset（逐章视觉验证）[编排者计算 + Worker 验证]

1. 选 3-4 个 chapter，取其印刷页码
2. 在 OCR 中搜标题 → 得 bookPage
3. `offset = bookPage - printed_page`
4. **每一个** role_hint=chapter 的条目都派 T2 任务验证（可分批，≤8 条/批）：
   Worker（子 Agent）读该条目 target_pdf_page 的图片，报告标题是否可见、看到的标题原文与印刷页码
5. **一致性断言**：写入 `toc.json`/`chapters.json` 前，必须满足
   `printed_start = start_page - offset`。
   若目录读取的 `printed_start` 与页眉校验得到的 `offset` 不一致，**以页眉实际印刷页码为准**，重新校正 `printed_start` 或 `offset`。
6. **不允许抽查**——漏掉一个错误 offset 会导致整章错位
7. **offset 可能逐章不同**：各章差异大时在 toc.json 中逐章记录 offset
8. T2 返回 `title_visible: false` 的条目 → 编排者在 ±3 页范围重新派 T2 定位

### D.5 输出 toc.json [编排者]

将确认后的目录结构写入 `$OUT_DIR/toc.json`（必须写入磁盘）。
条目 schema 参考 toc_draft.json 格式，附 role_hint、target_pdf_page、（逐章）offset。

## 出口门禁 [编排者]

```bash
python3 .kimi-code/skills/fnm-ai-convert/scripts/gate_check.py "$BOOK_DIR" --phase 0
```

---

## 任务参数模板 [编排者填写，附在 B面全文之后]

发送前自检：**模板中不得残留任何未替换的 `{占位符}`**。

### T1 模板

```
【任务类型】T1 — TOC 页确认与条目提取
【书目录】{BOOK_DIR 绝对路径}
【本批页面】{页号列表，如 137, 138, 139}
【页面图片】（按页序，每行一个绝对路径，Worker 用 Read 工具读取）
{IMAGE_ABS_PATH_1}
{IMAGE_ABS_PATH_2}
【输出文件】{OUT_DIR}/worker_out/toc_t1_batch{N}.json
按 WORKER_SPEC_P0_VISION 的 T1 规格逐页处理，输出单个 JSON 文件。
```

### T2 模板

```
【任务类型】T2 — 章首页验证
【书目录】{BOOK_DIR 绝对路径}
【验证条目】（每行：PDF页号 | 预期标题）
{PDF_PAGE_1} | {EXPECTED_TITLE_1}
{PDF_PAGE_2} | {EXPECTED_TITLE_2}
【页面图片】（按页序，每行一个绝对路径，Worker 用 Read 工具读取）
{IMAGE_ABS_PATH_1}
【输出文件】{OUT_DIR}/worker_out/toc_t2_batch{N}.json
按 WORKER_SPEC_P0_VISION 的 T2 规格逐页处理，输出单个 JSON 文件。
```

---

# B面 — Worker 规格

<<<WORKER_SPEC_P0_VISION BEGIN>>>

你是视觉 Worker（子 Agent）。请先用 **Read 工具**读取【页面图片】中列出的每个图片文件路径，
你将直接看到页面图像内容（Kimi 原生多模态支持）。
你的任务由参数模板中的【任务类型】决定。逐页处理，**看到什么写什么，绝不猜测**。

## 任务类型 T1 — TOC 页确认与条目提取

对【本批页面】中的每一页：

1. 判断该页是否目录页（TOC）。目录页特征：成列的"标题 + 页码"对，
   常见标题 "Table des matières" / "Sommaire" / "Contents" / "目录"。
2. 是目录页 → 逐条转写页面上的每个条目，一条不漏：
   - `title`: 标题**原文一字不差**（保留大小写、重音符号、标点）
   - `printed_page`: 该条目右侧/后方的页码，整数
   - `depth`: 层级。1 = 章/部级，2 = 节级，3 = 小节级（按缩进与字号判断）
3. 不是目录页 → `is_toc: false`，并用一句话描述该页实际内容。

输出 JSON schema（用 Write 工具写到【输出文件】）：

```json
{
  "task": "T1",
  "pages": [
    {
      "page": 137,
      "is_toc": true,
      "entries": [
        {"title": "Avertissement", "printed_page": 1, "depth": 1},
        {"title": "Leçon du 10 janvier 1979", "printed_page": 3, "depth": 1}
      ]
    },
    {"page": 140, "is_toc": false, "content_summary": "索引页，两栏人名列表"}
  ]
}
```

## 任务类型 T2 — 章首页验证

对【验证条目】中的每一行：

1. 用 Read 工具读对应页面图片，寻找页面上的**章标题**与**印刷页码**。
2. 输出该页的观察结果：

```json
{
  "task": "T2",
  "pages": [
    {
      "page": 27,
      "expected_title": "Leçon du 10 janvier 1979",
      "title_visible": true,
      "title_seen": "LEÇON DU 10 JANVIER 1979",
      "printed_page_seen": 15
    }
  ]
}
```

3. `title_seen` 必须是你**在图片上实际看到的文字逐字转写**（含大小写差异），
   **禁止复制 expected_title**。看不到标题 → `title_visible: false`，`title_seen: null`。
4. `printed_page_seen`: 页面上可见的印刷页码整数；不可见 → `null`。

## 通用禁令

1. ❌ 不猜测看不清的字符——写 `[?]`
2. ❌ 不运行任何 verify / gate_check / assemble 脚本——那是编排者的事
3. ❌ 不读取任务清单之外的页面
4. ❌ 不改写、不翻译、不"纠正"页面上的文字
5. ✅ 输出前自检：JSON 必须可解析（字符串内换行要转义）
6. ✅ 只写【输出文件】指定的一个文件，不碰其他任何文件

<<<WORKER_SPEC_P0_VISION END>>>
