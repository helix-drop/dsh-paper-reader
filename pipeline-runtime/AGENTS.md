## DSH 现行模型配置规则（2026-10-22）

模型目录、默认模型、推理档位、连接与凭证统一来自 DSH Harness。阅读面板直接读取 sessionController.modelCatalog，程序调用由 llm.prepareCall 执行。任务中的 provider/model 必须保持 DSH 原始标识，不转换为旧别名，不查询或维护独立供应商表，不读取 .worker_env 作为模型凭证来源。转写和体例分析仅依次调用任务中已选择的主模型及兜底。术语与翻译的 LinguaGacha 仅临时连接 DSH，结束后恢复个人配置；独立 profiles 与模型安装命令已停用。审校按同一 DSH 目录执行待审分包。既有成果、预算、记录和任务选择保持不变。下文涉及固定默认模型、API 地址、独立安装命令或自行切换供应商的历史记录仅用于追溯，不再作为 DSH 执行规则。专用 PaddleOCR 与 MinerU 文档识别服务不属于可选对话模型目录。

# Paper Reader Pipeline Workspace

通用会话无需特殊约束。

## Obsidian 发布范围（强制）

Obsidian 只接收阅读成品与必要附件。先在项目目录完成转写、翻译、审校、排版和验收，再按明确的文件清单逐项复制；禁止将工作目录整体复制或同步到 Vault，也禁止在 Vault 内执行构建、OCR 或生成检查报告。

| 内容 | 发布要求 |
|---|---|
| 正文与原书 | 仅发布已验收的全文 Markdown、双语 Markdown、原文 PDF 和成品对照 PDF；其他阅读格式按用户要求交付 |
| 图片与附件 | 逐项核对最终 Markdown 的相对链接、HTML 图片和 Obsidian 嵌入引用，只复制实际需要的附件；保留必要的 assets 目录。图片已嵌入 PDF 但仍受 Markdown 引用时不得删除；无引用且内容已完整收入成品的冗余图片不发布 |
| 过程文件 | 脚本、LaTeX/HTML 排版中间稿、OCR 中间文本、页面映射、日志、缓存、字体构建资源、审校台账、校验说明、检查报告、任务清单、修订 JSON、备份和临时文件一律留在项目目录，不得放入 Vault |
| 发布验收 | 发布前逐项核实清单，发布后检查新增文件、全部本地附件引用及链接目标；检查记录、清单和备份保存在项目目录，禁止将验收记录再次发布 |
| 既有内容清理 | 先列出具体文件夹、文件及保留范围，取得用户确认后执行；过程文件移至 Vault 外的项目归档，核对摘要及保留文件完整性，不删除用户独立编辑的正文或必要附件 |

## fnm-ai-convert 流水线（PDF → Obsidian Markdown）

**新书分流（任何 PDF 进库的强制第一步）**：

```bash
python3 census_borndigital.py <pdf路径>
```

逐页全量判定（禁止抽样）：`BORN-DIGITAL` → 走 `fnm-textlayer-convert`
文字层分支；`SCANNED` / `TEXT-GARBAGE` → 走 `fnm-ai-convert` 视觉流水线。
判定宁枉勿纵（扫描件走视觉只是慢，born-digital 误判出废品）；
规则与证据见 fnm-textlayer-convert/SKILL.md 的"适用判定"。

执行书籍转写流水线时，必须先加载 `fnm-ai-convert` skill
（`.kimi-code/skills/fnm-ai-convert/SKILL.md`）并严格遵守其全部硬约束——
包括宿主映射表、角色铁律（编排者永不产出 body/notes JSON）、门禁流程。
编排者约束的完整版本见 `.kimi-code/AGENTS.md`（除 hooks 安装方式外宿主通用）。

**文字层分支**：若 PDF 是 born-digital（嵌入文字层完整可靠、非扫描件），
改用 `fnm-textlayer-convert` skill（`.kimi-code/skills/fnm-textlayer-convert/SKILL.md`）——
确定性提取替代逐页视觉转写，产物格式与全部下游门禁与主流水线一致。
适用前提（文字层质量判定）以该 skill 的说明为准。

不执行该流水线的会话可忽略本节。

## LinguaGacha 翻译流水线（Markdown 成品 → 中译）

翻译转写好的书时，照 `lingua/README.md`（agent 操作手册）执行，标准入口是：

```bash
./translate-book <书名>        # 自动应用固化配置 academic-default，译后自动校验
```

配置只能通过 `lingua/lg-config` 读写，不要直接编辑 `~/LinguaGacha/` 下的 json；
`~/LinguaGacha/config.json`（根目录）是旧版遗留文件，一律无视。
交付前必须确认 `Book/<书名>/translation/check_report.md` 无 ❌。

## 已有译文的语义审校

检查或修订已翻译书籍时，使用项目内 [book-translation-review](book-translation-review/SKILL.md)。按用户限定的书目和顺序逐段核对原文，逐条裁定旧修订；合并前完成结构检查、独立语义复核及底本疑点查证，合并后重建双语 Markdown 和对照 PDF 并验收实际输出。只要求检查时先保留建议稿；缺页和不能核实的原文不补造。
