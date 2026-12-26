"""通用工具分派。调用方提供工具组和每轮允许的名称，分派器不导入业务模块。"""

from finance_agent.agent.tools.mcp import tool_index


class ToolDispatcher:
    """构建当前应用的工具目录，按本轮范围查找处理函数。"""

    def __init__(self, tools):
        self.catalog = tool_index(tools)

    def select_tools(self, requested):
        """按本轮模式选择已绑定定义。沿用原有顺序，避免误触发会话重建。"""
        selected = []
        for spec in requested:
            name = spec if isinstance(spec, str) else spec["name"]
            binding = self.catalog.get(name)
            if binding is None or (not isinstance(spec, str) and binding.spec != spec):
                raise ValueError(f"工具未绑定或定义不一致：{name}")
            selected.append(binding.spec)
        return selected

    def handler_for(self, name, allowed_tools):
        """直接调用也要核对本轮的工具范围。"""
        if name not in allowed_tools or name not in self.catalog:
            raise ValueError("当前会话模式未授权该工具。")
        return self.catalog[name].handler
