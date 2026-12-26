"""通用工具绑定和 SDK 注册。这里不导入行情、账户或业务处理函数。"""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class AgentTool:
    """将模型看到的定义与本地处理函数绑定，处理函数不进入提示或会话指纹。"""

    spec: dict
    handler: Callable


def tool_index(tools):
    """只在当前应用内绑定，同名工具不得相互覆盖。"""
    result = {}
    for item in tools:
        name = item.spec["name"]
        if name in result:
            raise ValueError(f"重复的工具名称：{name}")
        result[name] = item
    return result


# SDK 可同时派发多个工具。调用编号跟随当前执行上下文，避免把不同调用的收据串在一起。
CURRENT_TOOL_ID = ContextVar("advisor_tool_use_id", default=None)


def advisor_tool_name(name):
    """生成 SDK 工具全名，与 Proxy 白名单使用同一命名。"""
    return f"mcp__advisor__{name}"


def sdk_tool_names(specs, *, native_skill=False):
    """SDK、Hook 与代理共享命名和顺序，原生 Skill 不带 MCP 前缀。"""
    names = [advisor_tool_name(spec["name"]) for spec in specs]
    if len(names) != len(set(names)):
        raise ValueError("同一轮不能重复注册同名工具。")
    if native_skill:
        names.append("Skill")
    return names


def register_sdk_tools(specs, guard, invoke):
    """注册获准工具；串行更新共享来源和状态，实际处理交给应用注入的回调。"""
    from claude_agent_sdk import tool

    def register(spec):
        """将单个工具契约绑定到共享授权收据和执行回调。"""
        @tool(spec["name"], spec["description"], spec["input_schema"])
        async def run(params):
            async with guard.dispatch_lock:
                name = advisor_tool_name(spec["name"])
                pending = guard.pending_calls[name]
                index = next((i for i, (approved, _) in enumerate(pending) if approved == params), None)
                if index is None:
                    return {"content": [{"type": "text", "text": "该工具调用未获准或已执行。"}], "is_error": True}
                _, call_id = pending.pop(index)
                token = CURRENT_TOOL_ID.set(call_id)
                try:
                    guard.recorder.record("advisor_sdk_tool_started", {"name": spec["name"], "tool_use_id": call_id})
                    reply = await asyncio.to_thread(invoke, spec["name"], params)
                finally:
                    CURRENT_TOOL_ID.reset(token)
                # 内部调用方沿用 MCP 字段，Python SDK 要求回调返回 is_error。
                failed = reply.get("isError", False)
                content = list(reply["content"])
                if hint := guard.completion_hint(name, failed):
                    content.append({"type": "text", "text": hint})
                return {"content": content, "is_error": failed}
        return run
    return [register(spec) for spec in specs]
