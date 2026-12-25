# Agent 架构

主助手通过 Claude Agent SDK 组织模型与工具的多轮交互。应用保留任务状态，校验账户变更和证据引用。用户确认研究范围后，独立研究 Agent 负责取证和报告交付。

| 模块 | 设计说明 |
| --- | --- |
| 主助手 | [多轮对话与任务状态](../../../docs/tasks.md) · [条件策略与历史回放](../../../docs/replay.md) |
| 研究记忆 | [分层研究记忆](../../../docs/wiki.md) · [大文件阅读与证据回溯](../../../docs/documents.md) |
| 深度研究 | [研究计划与报告交付](../../../docs/research.md) · [主动压缩与上下文恢复](../../../docs/compaction.md) |

<a id="tasks"></a>
## 待办工具与离线测试

Agent 用 `update_advisor_task` 创建、修改、完成或取消待办。每次变更都会返回最新列表，需要时也可以用 `list_advisor_tasks` 回读。模型从当前聊天的清单选择任务。程序核对任务 ID、会话归属和用户明确写出的编号。

- [工具定义](tools/registry.py)和[处理函数](tools/dispatch.py)分别说明模型可以传什么参数，以及程序如何取到本轮状态。
- [普通待办](../tasks.py)把先后要求写进任务文本，例如“整理笔记（读完公告再做）”。改名时提交完整文本，保留仍有效的条件。模型判断执行顺序，程序逐项更新进度。
- [策略待办](tools/strategy_tasks.py)从持仓查询回执读取缺项。补齐资料后策略进入 `ready`，对应策略卡校验通过并交付后才进入 `completed`。
- [普通待办测试](../../../tests/test_general_tasks.py)和[策略测试](../../../tests/test_task_progress.py)直接调用处理函数。这里用模拟回执演示工具边界，完整 SDK 对话、持仓查询和策略卡生成服务未包含在本模块中。

使用 Python 3.11 或更高版本，在仓库根目录运行以下命令。安装依赖后，测试可以离线运行，无需模型密钥。

```sh
python -m pip install pydantic==2.13.5
python -m unittest discover -s tests -v
```

[返回项目主页](../../../README.md)
