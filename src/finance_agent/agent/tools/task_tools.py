"""待办工具的模型契约和执行入口。任务变更只使用调用方提供的本轮状态。"""

from finance_agent.agent.tools.mcp import AgentTool
from finance_agent.agent.tools.order_schema import advisor_tool_schema
from finance_agent.agent.tools.strategy_tasks import AdvisorTaskInput, stage_task_inputs, task_list_lines


TASK_UPDATE_TOOL = {"name": "update_advisor_task", "description": (
    "用途：创建或变更当前聊天的普通待办及策略进度。\n"
    "适用：普通事项 create、update 传完整 title，先后顺序写入文本，完成用 complete。修改、完成、取消都带清单原 task_id。"
    "策略先 get_advisor_position 核对，缺资料或需绑定已生成的确认卡时，首次 create 传 kind=strategy，续办 update 传 task_id。"
    "补齐的前置用 update 传 task_id 和 item_id，多个编号可一起提交。\n"
    "数据与影响：只更新本会话进度，不写账户、不定时执行。\n"
    "返回：变更状态、任务 ID 和当前任务列表。\n"
    "边界：只有明确要求立即撤销才用 cancel，并传 cancel_quote。暂缓、假设、询问后果均保留。"
    "策略不填标题、持仓或金额，不用 complete。只有 submit_strategy 成功交付才算完成。"
), "input_schema": advisor_tool_schema(AdvisorTaskInput)}


TASK_LIST_TOOL = {"name": "list_advisor_tasks", "description": (
    "用途：回读当前任务列表。\n"
    "适用：进度或编号不清时。\n"
    "数据与影响：只读本会话，离线。\n"
    "返回：普通待办文本、策略进度、活跃专题。\n"
    "边界：不代替持仓核对、确认或交付。"
), "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}}


def handle_task_update(params, turn):
    """更新普通待办或同步业务回执，同一条回执带回当前列表。"""
    return stage_task_inputs(params, turn.data, turn.recorder.directory.name, turn.question), None


def handle_task_list(params, turn):
    """只读本会话待办，不允许从参数更换会话。"""
    if params != {}:
        raise ValueError("直接传空对象 {}，只能读取当前会话的任务。")
    return {"状态": "已读取当前任务", "当前任务列表": task_list_lines(turn.data)}, None


TASK_TOOLS = (
    AgentTool(TASK_LIST_TOOL, handle_task_list),
    AgentTool(TASK_UPDATE_TOOL, handle_task_update),
)
