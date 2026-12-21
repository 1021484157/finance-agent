# 主动压缩与上下文恢复

长研究会反复对照原表和更正公告。刚读完材料就压缩，可能很快又要把同一批内容读回来。一直等到上下文接近上限，压缩又可能发生在比对进行到一半的时候。

我们沿用 SDK 的压缩机制，同时给研究 Agent 一个选择时机的入口。**程序提供当前上下文和预算信息，模型判断接下来的工作是否还依赖眼前的原文。**

## 把提醒、申请和生效分开

普通对话使用 SDK 的会话续接和自动压缩。公开专题在此基础上增加了主动压缩。两条路径共用 SDK 的摘要能力。

| 阶段 | 当前实现 |
| --- | --- |
| 提醒 | 工具成功后，`PostToolUse` 根据最近一次请求的输入量、研究计划和实读进度，按需提供片段覆盖范围与已压缩次数 |
| 申请 | 模型通过 `request_compaction` 提交需要保留的证据编号和后续查证事项。程序检查原文能否回读、是否还有至少两项不同的查证任务、剩余额度能否支持续办 |
| 执行 | 当前轮结束后，应用在同一研究会话发送 `/compact`，要求保留结论、反证、证据编号、日期、页码和未决问题 |
| 确认 | 应用检查这个会话是否产生手动压缩事件。只收到工具受理回执，或命令正常返回，都不足以确认已压缩 |

当前每个专题最多受理一次主动压缩。已经发生自动压缩、正在纠正报告或进入收尾阶段时，程序会跳过主动申请，给后续取证和交付保留预算。

## 恢复进度，按需回读证据

摘要负责交代研究思路。程序另行保存当前计划、已打开的文档、读页位置和剩余额度，恢复时提供这些信息。需要精确核对时，模型可以按证据编号取回原文。

这套设计保留了恢复细节的途径。摘要仍可能遗漏信息，模型也可能没有意识到需要回读。评估时要分开观察压缩是否真实发生、哪些信息已经不可见、模型有没有重新取得证据。

<details>
<summary>代码入口</summary>

- `src/finance_agent/agent/deep_research/compaction.py` 定义提醒、申请条件和主动压缩完成的判断。提醒通过 [SDK 工具执行后的 Hook](https://code.claude.com/docs/en/agent-sdk/hooks) 返回。
- `src/finance_agent/agent/deep_research/runner.py` 负责轮间发送压缩命令并续办。`src/finance_agent/agent/deep_research/hooks.py` 负责按需恢复研究状态。这里区分 [SDK 自动压缩](https://code.claude.com/docs/en/agent-sdk/agent-loop#automatic-compaction) 与 [SDK 手动压缩](https://code.claude.com/docs/en/agent-sdk/skills#compact-history-with-compact)。
- `src/finance_agent/agent/deep_research/plan.py` 中的 `context_snapshot` 提供进度和读取位置。已归档片段可以通过 `get_collection_status` 回读。

</details>

## 参考资料

按发布日期倒序排列。

- **2026-10-14**　[LangChain · Deep Agents 的上下文管理](https://www.langchain.com/blog/context-engineering-deep-agents-remember)　方案对照  
  区分单次工具返回过长与整段历史持续增长，分别用范围读取和会话压缩处理。

- **2025-10-15**　[Lance Martin · Manus 上下文工程访谈笔记](https://rlancemartin.github.io/2025/10/15/manus/)　方案对照  
  区分两种操作的时机。单次返回过长时保留原件位置，整段历史累积后再考虑压缩。

- **2025-09-29**　[Anthropic · 上下文工程](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)　设计借鉴  
  在会话之外保存重要进度和原件位置，压缩后据此恢复查证。

- **2025-07-18**　[Manus · 可恢复的压缩](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)　设计借鉴  
  保留通往原件的路径。专题通过证据编号重新取回已归档的片段。

[← 返回主页](../README.md)
