# Agent 架构

主助手通过 Claude Agent SDK 组织模型与工具的多轮交互。应用保留任务状态，校验账户变更和证据引用。用户确认研究范围后，独立研究 Agent 负责取证和报告交付。

| 模块 | 设计说明 |
| --- | --- |
| 主助手 | [多轮对话与任务状态](../../../docs/tasks.md) · [条件策略与历史回放](../../../docs/replay.md) |
| 研究记忆 | [分层研究记忆](../../../docs/wiki.md) · [大文件阅读与证据回溯](../../../docs/documents.md) |
| 深度研究 | [研究计划与报告交付](../../../docs/research.md) · [主动压缩与上下文恢复](../../../docs/compaction.md) |

<a id="tasks"></a>
## Agent 工具循环与待办

Agent 用 `update_advisor_task` 创建、修改、完成或取消待办。每次变更都会返回最新列表，需要时也可以用 `list_advisor_tasks` 回读。模型从当前聊天的清单选择任务。程序核对任务 ID、会话归属和用户明确写出的编号。

- [待办工具组](tools/task_tools.py)定义列出和更新待办两个工具，并绑定各自的处理函数。[通用分派器](tools/dispatch.py)检查本轮权限，按工具名查找处理函数。
- [SDK 循环](sdk_loop.py)持续接收同一轮的消息。[Hook](tool_guard.py)检查授权和调用次数，[MCP 回调](tools/mcp.py)逐次消费授权，串行更新任务状态，并将成功或失败交还 SDK。
- [普通待办](../tasks.py)把先后要求写进任务文本，例如“整理笔记（读完公告再做）”。改名时提交完整文本，保留仍有效的条件。模型判断执行顺序，程序逐项更新进度。
- [任务更新入口](tools/strategy_tasks.py#L255)校验参数和任务身份，再按任务类型更新。策略待办从持仓查询回执读取缺项。补齐资料后策略进入 `ready`，对应策略卡校验通过并交付后才进入 `completed`。

### 待办权限与账户草稿

[工具组配置](../configs/tool_groups.toml)提供两套待办预设。`tasks` 允许回读和修改，`tasks_readonly` 只允许回读。主助手在调用模型前选择预设，[加载器](tools/groups.py)按组展开并去重，模型只能调用获得授权的工具。

持仓和资金共用一张确认卡。[账户工具](tools/account.py)接收本轮改动，[账户规则](../domain/account_changes.py)合并已有草稿。用户只撤回一只股票时，其他持仓和资金仍然保留。确认时重新核对版本，任一项过期都会阻止整批更新。

完整聊天服务、用户确认接口和账户持久化尚未接入公开版。

### 在本机查看工具权限

在仓库根目录用 Python 3.11 或更高版本安装工具循环的依赖，再对比两份待办预设。读取预设无需调用模型。

```sh
python -m pip install pydantic==2.13.5 claude-agent-sdk==0.2.159 jsonschema==4.26.0
python -c "import sys; sys.path.insert(0, 'src'); from finance_agent.agent.tools.groups import get_profile; print(get_profile('tasks').names); print(get_profile('tasks_readonly').names)"
```

两份预设都有 `list_advisor_tasks`，只有 `tasks` 包含 `update_advisor_task`。运行时，[权限检查](tool_guard.py)会根据本轮授权决定是否允许调用。

## 计算与行情

[计算工具](tools/calculate.py)把契约和执行函数绑定为 `CALCULATOR`，交给 `ToolDispatcher` 即可使用。[十进制运算](../calculations.py)只处理传入的数字，支持金额差、百分比和同比反推，无需行情账户或网络。

[行情工具](tools/market.py)的 `MarketTools().market_tool()` 只接受股票和类别。报价用 `quote`，已收盘日线用 `prices`。未配置数据源时会返回 `unavailable`，不访问网络或本地归档。

**TODO**　如需行情，请接入自己有权使用的数据源。应用把查询服务赋给 `MarketTools` 实例的 `stock_data`。实现 `lookup(stocks, categories, sources, raw_dir)`，核对证券身份和行情日期，把出处追加到本轮 `sources`，按股票返回 `{"结果": [...]}`。原件目录由应用指定。

## 条件策略与模拟持仓

[策略输入](tools/order_schema.py)声明条件单字段。[卡片计算](tools/orders.py)核对日线来源，按提交的触发价和限价测算。模型保留用户指定价，未指定时自行看日线选价。普通方案逐张计算，历史模拟另查累计额度。[来源校验](tools/order_checks.py)核对本轮引用及版本。策略理由由模型解释，程序不根据语气推断用户意图。

[持仓查询](tools/position_query.py)只读调用方提供的模拟账户快照。查余额或持仓总览不能替代个股核对。此处提供校验与计算模块，未注册完整策略会话和历史模拟服务。

[返回项目主页](../../../README.md)
