"""待办工具的处理函数。由调用方提供已授权的会话和本轮核验结果。"""

from finance_agent.agent.tools.strategy_tasks import stage_task_inputs, task_list_lines


class AdvisorTools:
    """处理待办工具参数，返回业务结果和可选的证据回执。"""

    @staticmethod
    def handle_task_update(params, turn):
        """更新普通待办或同步业务回执，同一条回执带回当前列表。"""
        return stage_task_inputs(params, turn.data, turn.recorder.directory.name, turn.question), None

    @staticmethod
    def handle_task_list(params, turn):
        """只读本会话待办，不允许从参数更换会话。"""
        if params != {}:
            raise ValueError("直接传空对象 {}，只能读取当前会话的任务。")
        return {"状态": "已读取当前任务", "当前任务列表": task_list_lines(turn.data)}, None
