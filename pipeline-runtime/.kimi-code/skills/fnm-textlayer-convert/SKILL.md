---
name: fnm-textlayer-convert
description: >
  Born-digital PDF（有可靠嵌入文字层、非扫描件）→ Obsidian Markdown 的确定性转换分支。
  不做逐页视觉转写：用 PyMuPDF 文字层（字体规格 + 版面几何）确定性生成与
  fnm-ai-convert 完全同构的 v2 body/notes JSON，之后原样复用其全部门禁、
  校验、装配与成书脚本。输出内容和方式与 fnm-ai-convert 无异。
type: prompt
whenToUse: >
  当 PDF 是出版社原生数字排版（文字层完整可靠、非扫描）时使用本分支。
  触发词: "文字层", "born-digital", "不是扫描", "text layer", "不需要逐页扫描"
---

# FNM Textlayer Convert：文字层 PDF 分支

## Obsidian 发布约束

遵守[项目发布规则](../../../AGENTS.md#obsidian-发布范围强制)。所有构建、转写、审校、校验及备份均在项目目录完成。只逐项发布验收后的阅读成品与最终 Markdown 实际引用的附件，禁止复制整个工作目录；脚本、中间稿、日志、缓存、审校记录、校验说明和备份不得进入 Vault。PDF 已嵌入的图片若仍受 Markdown 引用，必须保留。发布后核对文件清单与附件链接，验收记录留在项目目录。

## 适用判定（硬前提，保守执行）

仅当 PDF 满足以下条件时使用本分支，否则回到 fnm-ai-convert 视觉流水线。
**判定宁枉勿纵：有任何疑虑一律归扫描件。** 扫描件走视觉流水线只是慢；
born-digital 误判则正文被 OCR 噪声污染（"l8" 冒充注 18、"Ici" 冒充 "la"），
出的是废品。判定必须**逐页全量**（禁止抽样），用项目根目录的
`census_borndigital.py`（可复跑，输出 census_borndigital.json）。
**单本新书分流入口**：`python3 census_borndigital.py <pdf路径>` ——
直接给出 verdict（BORN-DIGITAL / SCANNED / TEXT-GARBAGE）、证据与去向；
用户丢来任何新 PDF，第一步一律先跑它。

1. **零整页栅格图**：逐页检查 `page.get_image_bbox()`，单张栅格图覆盖
   ≥80% 页宽高的页面 >2 页或 >1% 即扫描件（仅豁免封面/扉页 2 页）。
   **仅看文字层存在与否会被扫描件+OCR 文字层骗过**（实测教训 ×2：
   Dialogue avec l'insensé 43/43 页全是扫描图；Biopolitics 抽样时 9/27
   页整页栅格，其"文字层"是 OCR 输出，充满识别噪声——断词碎片、
   注码乱码为 `!`/`l`、`écononiique` 这类错字——这类书必须走视觉流水线）。
2. **有完整嵌入文字层**：`page.get_text()` 每页返回正常文本（非乱码、非
   CID 映射失败——Mad_acts 的文字层是 `(85C5…` 式的编码垃圾，同样不可用）；
   非栅格页中无文字页 >5% 即不合格。
3. **版式信息可靠**：字体名/字号/上标标志位能区分正文、注释、页眉页脚——
   先用 `prepare` 输出的字号分布人工确认分层清晰。
4. **非扫描件**。扫描件或文字层残缺一律走视觉流水线。

> 本分支是**确定性转换**：不调用任何模型生成内容，正文逐字来自 PDF 文字层。
> 转换方式不同，但产物格式与 fnm-ai-convert 完全一致，**全部原有门禁
> 一律适用、不得跳过**——gate_check（phase 0/1/2/章间/3c）、
> verify_page_json（页级+章级）、verify_output（md 层）、provenance 审计。

## 与 fnm-ai-convert 的关系

| 环节 | 视觉流水线 | 本分支 |
|------|-----------|--------|
| Phase 0 输入 | 双引擎 OCR + 页面图 | `prepare` 生成 raw_pages×3（文字层底本）；`extract_page_images.py` 照常生成页面图 |
| Phase 1 书型分析 | 子 Agent 观察 | `prepare` 自动检测字号分层并写入 book_analysis.json（人工确认） |
| Phase 2 章节切分 | TOC 视觉识别 | `prepare` 从 PDF outline 确定性生成 chapters.json |
| Phase 3 转写 | worker_call.py 逐页视觉转写 | `extract` 确定性生成 body/notes JSON（mode=text_layer） |
| Phase 4 校验/装配 | —— 完全复用，一字不改 —— | 同左 |
| 审计出处 | worker_call 写 worker_audit.jsonl | 本脚本写 task="textlayer_extract" 记录（含 body_hashes） |

## 操作流程

```bash
BOOK="Book/<书名>"   # 目录内含 <书名>.pdf

# 0. 准备：字号分层检测 + toc/book_analysis/chapters
python3 .kimi-code/skills/fnm-textlayer-convert/scripts/tl_convert.py "$BOOK" prepare
# → 人工检查打印的字号分布与章切分；必要时先改 book_analysis.json 的
#   text_layer_metrics 再往下走

# 1. 页面图（gate phase 0 硬要求；抽查对照也用得到）
python3 .kimi-code/skills/fnm-ai-convert/scripts/extract_page_images.py \
  "$BOOK/<书名>.pdf" --out "$BOOK/ai_convert/page_images"

# 2. 提取：body/notes JSON + raw_pages×3 + audit 记录
python3 .kimi-code/skills/fnm-textlayer-convert/scripts/tl_convert.py "$BOOK" extract

# 3. 结构门禁（本分支特有：分段/注区/普查三层硬检查）
python3 .kimi-code/skills/fnm-textlayer-convert/scripts/verify_textlayer_structure.py "$BOOK"

# 4. 门禁：phase 0/1/2
for p in 0 1 2; do
  python3 .kimi-code/skills/fnm-ai-convert/scripts/gate_check.py "$BOOK" --phase $p
done

# 5. 逐章收尾（与视觉流水线完全相同）：verify → assemble → 章间门禁
for ch in $(python3 -c "import json; print(' '.join(c['id'] for c in json.load(open('$BOOK/ai_convert/chapters.json'))))"); do
  bash .kimi-code/skills/fnm-ai-convert/scripts/finalize_chapter.sh "$BOOK" $ch || break
done

# 6. 全书收尾
bash .kimi-code/skills/fnm-ai-convert/scripts/finalize_book.sh "$BOOK"
```

## 提取规则（确定性启发式，全部可复核）

字号分层由 `prepare` 自动检测并记录在 `book_analysis.json.text_layer_metrics`：

- **页眉/页脚**：页面上缘 7% / 下缘 10% 区域 → 记入 `metadata.header_removed` /
  `footer_removed`（verify_output 的 header_residue 检查以此为准绳）。
  字号直方图统计同样排除这两个区域（页脚 DOI 字号否则会被误检为注号字号）。
  复发图扫描与第二判定带覆盖上缘 12%：**隔字大写书眉**
  （"I X . M O R A L   T R E A T M E N T"）常浮在 7% 线之下——7–12% 带内，
  隔字大写行按其**精确形态**（不剥罗马数字的严格复发图，≥3 页）判书眉；
  不 recurring 的同形态行是**章/部首页标签**（"C H A P T E R VII"、
  "P A R T O N E"），归 subheading_h3 并按本书词汇表切词还原
  （"CHAPTERVII"→"CHAPTER VII"——间距风格携带不了词界，词汇表携带）。
  带外任何位置的独立隔字大写行一律是标签（h3），永不进正文。
  非粗体大字号首页标题行（主导字号 ≥1.2× 正文、页上部 35%）→ h2
  （用大字号 span 而**非主导**字号的行不算——36pt 首字下沉不冒充标题）。
- **脚注区（fn zone）**：页底**连续的注号字号带**（自页底向上走，注文行可混
  字体族——但注区必须至少有一行正文字体族锚定，否则是小号正文页如
  编委名单/版权页）；注区起始高于页高 45% 且全无任何定义起始样式时
  整区判为正文；带上方的孤立小号行修剪回正文。注区尾允许一行越带短尾行
  （排版误差把定义末行排成引文号）。
- **注区字号检测**：先检出注号字号（小号数字 span、数字纯度校验——
  断词碎片会冒充），**注文字号取"与注号同行的主导字号"**（共现优于
  直方图众数）；引文号若与注文号重合则置 null（此时注带只封顶上不到
  正文字号）。
- **脚注定义起始**：小号数字 span（行首、左缘）或内联 `N. `/`N ` 开头
  （必须等于该页下一个期望编号——年份永远骗不进来；`I`/`l`/`!` 等
  文字层讹写字符仅在该页首条时可当 1）。
- **正文注码**：四种形态——字体上标标志位（Nomos）、Unicode 上标字符
  （¹²³…）、文字层把上标 1 编码为 `!`（字体码点怪癖，Madness 与
  Biopolitics 同款，位置经视觉成品比对确认）、内联裸数字（文字层把
  上标降成正文数字，如 Dialogue 的 "d'elle1."）。内联恢复分两层：
  per_page 书按本页定义集验证；尾注书（chapter_end/book_end）走
  **章级恢复**（apply_inline_markers_chapter）——候选在全章正文页
  收集，跨章页唯一才落锚；已被上标通道落锚的编号跳过，已有锚点
  ±3 字符内的候选排除；缺失/歧义各记一条章级 issue（不再按页刷屏）。
  注文内部的上标（交叉引用）保留为普通数字，不产生锚点。
- **书末尾注（note_location=book_end_notes）**：注文集中在书末一个
  大节，小体大写节题分行（"chapter i / la salpêtrière…"），编号每节
  重启。`extract` 预扫一次性处理：跳过位置/复发页眉与隔字大写书眉
  （"N O T E S T O …"），节题行判定 = 非定义起始 + 短行 +（字号异于
  注文众数 **或** 全部词 span 为 SC 字体——引文内的 SC 作者名不算）；
  连续节题行合并为多行题；含定义的节与带 note_pages 的章**按序位置
  对应**（节题文字可能印错——Madness p313 把 Introduction 的注节题
  重印成 "foreword"——节数与章数不符即硬失败，绝不猜测归属）。
  正文页上的"注区"行一律是小字正文（图注/对谈），记
  `orphan_zone_as_body` 保留为正文段，绝不黏到尾注定义上。
- **孤儿注文行**（注区首条无编号）：前条定义未完结（无句末符）→ 接续并记
  `continued_on_page`（跨章有效）；per_page 书且 ≤5 行且大写开头 → 推断为
  该页 1 号定义并记 `inferred_def_number`；前条已完结且 ≤5 行 → 接续但记
  `continuation_attached_after_closed_def` 待复核；大块（>5 行）→ 作为正文
  段保留并记 `orphan_zone_as_body`（小字正文如对谈页，绝不黏到脚注上）。
- **斜体/粗体**：flags + 字体名 → `*…*` / `**…**`；标题段落不包强调符号。
  行尾软连字符先移出强调标记再拼接，拼接后合并相邻同级强调
  （`*Psycho*­` + `*analyse*` → `*Psychoanalyse*`）。
- **标题**：粗体标志位 +（非正文字体族 或 字号超阈值）→ h2/h3。
  字体族条款捕获以正文小字号排印的小节标题（如 10.1pt 的 "4.2."）。
  非粗体大字号（主导字号 ≥1.2× 正文、页上部 35%）→ h2；非粗体小节题
  （主导字号 >1.02× 且 >1.05× 正文，如 Berkeley-Medium 的 12pt 节题——
  "Medium" 是该族的常规字重，粗体规则看不见）→ h3。一律看主导字号，
  36pt 首字下沉/51pt drop cap 不冒充标题。
- **首字下沉（drop cap）**：行内含 >2.5× 正文字号的 span 即进入下沉区；
  区内行的缩进（被下沉字母顶开的 x 偏移）与回归齐边都不作分段证据，
  齐边行到达时离区（Porter p011 的 51pt "T" 三段撕裂教训）。
- **插图整页（figure plate）**：栅格图覆盖 >40% 页面且全部文字行均为
  小字（<0.95× 正文）→ 整页按图版处理：全部文字合为 figure_caption 段
  （图注/版画铭文只有图像里有——文字层没有的内容如实不造，记
  figure_plate issue），不产生跨页衔接。G2 对 figure_page/figure_plate
  issue 的页早退（嵌图页不再适用早退）。
- **缩进引文块**：整段统一深边距（≥ 正文左边距+8）+ 主导字号 <0.98×
  正文 + ≥2 行 → blockquote（blockquote_size 只看字号差，同等字号
  纯缩进引文会漏成 body——post-revolutionary p132 型）。
- **分段**（按段跟踪自身几何，不是单一页面左边距）：
  - 垂直间距 > 1.28× 基准行距 → 新段。基准行距按**字号类**分别取
    最小复发间距（出现 ≥3 次的最小值；裸 min 会被上标幻影行骗，
    中位数会被半页都是段间距的书信页骗；页级单一基准会被同页
    小字引文块的密行距污染——每行判定时取前后行同类基准，跨类取大者）。
  - **上标行抖动豁免**：含上标注码的行其 y0 被上标 span 顶高 ~3.5pt，
    与相邻行形成（紧，松）间距对、合计 ≈2×行距——松的那半个不能作为
    分段证据（Madness p188 的 8.5+15.5；页首无入距可配对时直接查前行
    是否含小字号 span）。豁免上限与 G1 over-merge 同界（松半 ≤1.35×
    行距、对合计 ≤2.15×——gap+indent 双信号书里，真段距也会落在
    1.4× 档，豁免过宽会把真分段吃掉，post-revolutionary 32 处并段
    教训）。行 y0 一律取**主导字号 span 的顶缘**（上标 span/首字下沉
    不再抬行）。豁免只中和"间距证据"，缩进证据照常评估
    （Nomos p59 落款行教训：豁免不得短路缩进规则链）。
  - 首行缩进 → 新段；但当前段尚无齐边行且新行与该段已有行同 x →
    悬挂块续行（悬挂缩进列表项的文本边距恰好等于正文首行缩进）。
  - 齐边行跟上来的时机区分：段只有一行缩进行 → 是正文段（齐边续行并入）；
    段已有 ≥2 行缩进行 → 是悬挂块，齐边行另起新段。
  - 列表项标记 `a)` / `1.` 等（齐边 + 文本缩进）→ 必开新段，段边距取文本边距。
  - 右端对齐碎片（落款）后的齐边行 → 新段。
  - 行 x0 一律按非空白 span 计算（出版商会在落款行前放齐边空白填充 span）。
- **行内拼接**：行尾软连字符 U+00AD → 去除直拼；span 间水平空隙 > 4pt
  （地址栏 tab 位）→ 补一个空格（防词融合）。行尾硬连字符 + 小写开头
  → `_wrap_join` 用**本书自身词汇表**判定断词还是复合词：
  去连字符形态在书中出现过 → 去 `-` 直拼（"pa-/tient" → patient）；
  带连字符形态在书中行内出现过 → 留 `-`（"time-/honored"）；
  x 内已含连字符时看续接词是否完整词（"Being-toward-/death" 留，
  "self-understand-/ing" 去）；碎片 ≤2 字母或前缀根（under-/re-/de-…）
  而续接词是完整词 → 去；缀尾像词（-ing/-tion/-ment…）→ 去；
  其余保守留 `-`。同词斜体裂缝（`*médico-psycho-*` + `*giques*`）
  走同一判定，去连字符时强调缝重缝合成一个 span。
- **两栏表格**：行在栏界处有干净竖直空白通道（无 span 跨越）+ ≥3 行 +
  ≥3 行双栏齐全 + ≥2 行右栏远端不齐边（排除恰好不跨界的齐头散文）+
  全部行为正文字号（排除示意图浮动标签）→ markdown 表格。
  栏内换行按行距并回所属单元格。
- **整页图版**：非正文/非标题字体族占页面文字过半 **且** 矢量曲线图元
  超过 100（曲线文本路径的图表，如螺旋示意图）→ 整页按图版处理：
  图注行进 figure_caption，其余标签文字按阅读序合为一个**不可衔接**的
  body 段（二维布局无法线性化），记 figure_page issue 与 gap_waived。
  双条件缺一不可：front-matter 的第二种字体文本页（编委名单）无大量
  曲线，正文页内嵌小图（少量曲线）不触发。
- **图注与图内标签**：`Abbildung/Abb./Figure N:` 行 → figure_caption；
  嵌入正文页的小图浮动标签按阅读序保留为短段落（文字不丢）。
- **跨页衔接**：上页末段以非句末符结尾（先剥 `[^N]` 锚点、强调符和
  收尾引号/括号——`…»Für-alles-Seins«` 的引号后面谓语未完）且下页首段
  齐边起始 → 衔接；**词中断裂（行尾软连字符）一律衔接**。页末单行缩进块
  （书信落款）不衔接，记 layout 证据的 `gap_waived` issue；词中断裂却
  未能衔接的**不豁免**，留给 verify 报警。衔接时剥掉页尾软连字符与
  词汇连字符（后者由装配器 decide_join 依据页界证据恢复），
  同词斜体裂缝重新缝合。
- **章首题区**：作者署名斜体行在章题上方时，交换为题下署名（装配器只认
  首个 subheading_h2 为章题，不交换会注入重复标题）。
- **豁免留痕**：注文/页面相似度等误报经人工对照 PDF 文字层逐条核实后，
  写入 `ai_convert/textlayer_waivers.json`（章级进 notes issues，
  `"pages"` 键进对应页 metadata.issues），`extract` 生成时合并——
  豁免先于落盘，审计哈希始终覆盖最终内容。
- **raw_pages 三分**（文字层底本，门禁与拼接证据的数据源）：
  `raw_pages.json` = 仅正文（build_join_ctx 的页界连字符证据要求正文
  真正结束于页尾——页脚/注文尾随会毁掉证据）；`raw_pages_mineru.json`
  = 正文 + 注文区（模拟引擎行为）；`raw_pages_paddle.json` = 正文 +
  `footnotes` 字段（覆盖率分母的最瘦基线）。三者均取自分类后的原始行
  文本，不经过段落/表格重整。

## 与视觉流水线同样的铁律

- **审计与哈希**：body/notes JSON 只能由 tl_convert.py 生成/再生成；
  写盘后立刻写 worker_audit.jsonl（含 body_hashes）。之后任何内容改动
  必须改脚本再 `--force` 重跑（确定性重建），不得手改 JSON——
  手改会触发 provenance 哈希比对 BLOCKED。
- **门禁不可跳**：任何一章 verify/finalize 未过即停下查因；
  不得在 similarity_report/ 或 actions/ 有未处理项时进入下一章。
- **失败即报告**：启发式在某页给出荒谬结果（目录分部错误、注码对不上）
  时停下来报告，不用脚本蛮力压制门禁。
- **自检义务**：转换完成后编排者必须抽查成品——分段、首行缩进、
  页眉页脚清除、脚注锚点与定义对应、跨页衔接、斜体保留——
  对照原页（可经 worker_call.py spotcheck 派视觉复核）。

## 文件

- `scripts/tl_convert.py` — prepare / extract / all 三个子命令。
- 对 fnm-ai-convert 的三处最小接入改动（2026-09-20，用户授权）：
  `page_json_schema.py` mode 枚举加 `text_layer`；
  `gate_check.py` BODY_PROVENANCE_TASKS 加 `textlayer_extract`；
  `assemble_book.py` 书级"装配 md 缺失或为空"检查新增精确豁免
  （内容恰好等于章题行的分节隔页章由 BLOCKED 降为 WARNING）。
