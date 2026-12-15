# 结果与复核记录

## DSH 块级协议

新 document_pipeline 任务每包返回以下结构；程序维护版本和数量，模型无需提供这些字段。candidate_decisions 对包内已有候选逐项裁定，定位字段同样使用 blockId。没有修改或疑点时返回空数组。

```json
{"packet":"001","status":"pass","patches":[{"blockId":"B0001","edits":[{"old":"原译中的唯一片段","new":"修订片段"}],"reason":"原文依据"}],"candidate_decisions":[],"glossary_decisions":[],"unresolved":[]}
```

以下行级协议仅供旧独立脚本使用。

每包保存一个 `results/NNN.json`。审阅者输出 JSON 数据，说明仅放在 reason、candidate_decisions 或 unresolved，不能混进正文。

```json
{
  "packet": "001",
  "checked_lines": [1, 3, 5],
  "body_count": 1,
  "patches": [
    {
      "line": 5,
      "base": "translation",
      "edits": [{"old": "唯一旧片段", "new": "修订片段"}],
      "reason": "根据该行原文说明语义或表达问题"
    }
  ],
  "candidate_decisions": [
    {"line": 5, "decision": "reject", "reason": "旧候选改变否定关系，拒绝候选后修正原译"}
  ],
  "unresolved": []
}
```

| 字段 | 约束 |
|---|---|
| checked_lines | 与包中全部非空行完全相等，无重复，不得只填有修改的行 |
| body_count | 与包内 classify=body 的行数相等；标题、注释、目录和图像不计正文 |
| patches | 每行至多一项，base 为 translation 或 candidate；依次执行 edits，每个 old 在当前文本中恰好出现一次 |
| accept | 最终文本等于候选；候选与原译不同时须有显式 base=candidate、edits=[] 的 patch |
| reject | 保留原译或以 translation 为基础修正，不能从已拒候选开始应用 |
| revise | 必须提供 patch，说明根据原文怎样改候选或原译；不能仅标为 revise 而没有修订 |
| candidate_decisions | 包中每条 candidate 必须且只能出现一次，不得裁定不存在的候选 |
| unresolved | 写明原文疑点、所需证据或不能确定的术语，不编造答案 |

超过300字的行尽量仅替换不超过80字的唯一旧片段。整行原语补译等确有必要时可以整行替换，但需明确补译理由，逐句核对内容并独立复核。

assemble 只应用显式 patches；候选的裁定不是隐式写入指令。结果与门禁报告都保存在审校目录。全部追加修改应记录原文依据、旧文、新文、原因及是否合并；建议稿变动后重新运行结构检查与全文校验，不能沿用旧通过结论。

独立复核记录建议用下列字段，不要求固定文件名：

```json
{
  "reviewer": "独立审阅者",
  "items": [
    {"line": 5, "source_read": true, "status": "pass", "reason": "否定、主体及限定范围均保留"}
  ],
  "new_error_types": [],
  "pattern_rescan": []
}
```

模式回查记录需包含搜索表达式、全部命中行及逐处结论。修订发现新问题后回查原文与实际最终稿，避免把已经修正的条目重复应用。
