# Agent 架构

主助手通过 Claude Agent SDK 组织模型与工具的多轮交互。应用保留任务状态，校验账户变更和证据引用。用户确认研究范围后，独立研究 Agent 负责取证和报告交付。

| 模块 | 设计说明 |
| --- | --- |
| 主助手 | [多轮对话与任务状态](../../../docs/tasks.md) · [条件策略与历史回放](../../../docs/replay.md) |
| 研究记忆 | [分层研究记忆](../../../docs/wiki.md) · [大文件阅读与证据回溯](../../../docs/documents.md) |
| 深度研究 | [研究计划与报告交付](../../../docs/research.md) · [主动压缩与上下文恢复](../../../docs/compaction.md) |

<a id="tasks"></a>
## Agent 工具循环与离线测试

Agent 用 `update_advisor_task` 创建、修改、完成或取消待办。每次变更都会返回最新列表，需要时也可以用 `list_advisor_tasks` 回读。模型从当前聊天的清单选择任务。程序核对任务 ID、会话归属和用户明确写出的编号。

- [待办工具组](tools/task_tools.py)定义列出和更新待办两个工具，并绑定各自的处理函数。[通用分派器](tools/dispatch.py)检查本轮权限，按工具名查找处理函数。
- [SDK 循环](sdk_loop.py)持续接收同一轮的消息。[Hook](tool_guard.py)检查授权和调用次数，[MCP 回调](tools/mcp.py)逐次消费授权，串行更新任务状态，并将成功或失败交还 SDK。
- [普通待办](../tasks.py)把先后要求写进任务文本，例如“整理笔记（读完公告再做）”。改名时提交完整文本，保留仍有效的条件。模型判断执行顺序，程序逐项更新进度。
- [任务更新入口](tools/strategy_tasks.py#L255)校验参数和任务身份，再按任务类型更新。策略待办从持仓查询回执读取缺项。补齐资料后策略进入 `ready`，对应策略卡校验通过并交付后才进入 `completed`。
- [普通待办测试](../../../tests/test_general_tasks.py)和[策略测试](../../../tests/test_task_progress.py)直接调用处理函数。这里用模拟回执验证策略进度，持仓查询、策略卡生成和网页聊天服务不在这组测试内。

### 待办权限与账户草稿

[工具组配置](../configs/tool_groups.toml)提供两套待办预设。`tasks` 允许回读和修改，`tasks_readonly` 只允许回读。主助手在调用模型前选择预设，[加载器](tools/groups.py)按组展开并去重，模型只能调用获得授权的工具。

持仓和资金共用一张确认卡。[账户工具](tools/account.py)接收本轮改动，[账户规则](../domain/account_changes.py)合并已有草稿。用户只撤回一只股票时，其他持仓和资金仍然保留。确认时重新核对版本，任一项过期都会阻止整批更新。

这部分公开了工具、业务规则和[离线测试](../../../tests/test_account_changes.py)。完整聊天服务、用户确认接口和账户持久化尚未接入公开版。

### 在本机复现一轮工具调用

[协议测试](../../../tests/test_sdk_loop.py)让真实 Claude Agent SDK 连接临时的本机脚本服务。它依次读取待办、传入错误编号、改用正确编号、重复提交，最后发送一条损坏的 JSON。测试逐次核对下一条请求里的调用 ID、失败标记和任务状态。运行时按调用编号区分执行前拒绝和业务执行失败，保留必要的状态变化。错误归因由完整项目的离线评测处理。调用顺序由脚本指定，不能据此衡量模型自主纠错能力。

[工具组测试](../../../tests/test_tool_groups.py)还覆盖了工具复用、配置错误和只读权限。使用 Python 3.11 或更高版本，在仓库根目录运行以下命令。安装依赖后，测试无需外部模型服务或个人密钥。

```sh
python -m pip install pydantic==2.13.5 claude-agent-sdk==0.2.159 jsonschema==4.26.0
python -m unittest discover -s tests -v
```

## 计算与行情

[计算工具](tools/calculate.py)把契约和执行函数绑定为 `CALCULATOR`，交给 `ToolDispatcher` 即可使用。[十进制运算](../calculations.py)只处理传入的数字，支持金额差、百分比和同比反推，无需行情账户或网络。

[行情工具](tools/market.py)的 `MarketTools().market_tool()` 只接受股票和类别。报价用 `quote`，已收盘日线用 `prices`。未配置数据源时会返回 `unavailable`，不访问网络或本地归档。

**TODO**　如需行情，请接入自己有权使用的数据源。应用把查询服务赋给 `MarketTools` 实例的 `stock_data`。实现 `lookup(stocks, categories, sources, raw_dir)`，核对证券身份和行情日期，把出处追加到本轮 `sources`，按股票返回 `{"结果": [...]}`。原件目录由应用指定。参见[隔离测试](../../../tests/test_tool_isolation.py)。

## 条件策略与模拟持仓

[策略输入](tools/order_schema.py)声明条件单字段。[卡片计算](tools/orders.py)核对日线来源，按提交的触发价和限价测算。模型保留用户指定价，未指定时自行看日线选价。普通方案逐张计算，历史模拟另查累计额度。[来源校验](tools/order_checks.py)核对本轮引用及版本。策略理由由模型解释，程序不根据语气推断用户意图。

[持仓查询](tools/position_query.py)只读调用方提供的模拟账户快照。查余额或持仓总览不能替代个股核对。可直接运行[合成账户测试](../../../tests/test_strategy_contract.py)。此处提供校验与计算模块，未注册完整策略会话和历史模拟服务。

[返回项目主页](../../../README.md)
