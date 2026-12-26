"""每轮工具授权、次数和实际回调的衔接。模型请求额度由调用方提供计数。"""

import asyncio
from collections import Counter, defaultdict
import sqlite3

from finance_agent.agent.tools.mcp import sdk_tool_names


def request_available(relay, limit, requests=1):
    """已经收到 SDK 消息后才检查剩余额度。查无本轮记录或账本不可读时不追加请求。"""
    counter = getattr(relay, "reserved_calls", None)
    if not callable(counter):
        return False
    try:
        used = counter()
    except (OSError, sqlite3.Error):
        return False
    return type(used) is int and 0 < used <= limit - requests


class ToolGuard:
    """每次 SDK 运行单独建一份。工具获准与回调开始分别记录。"""

    def __init__(self, specs, limits, recorder, *, on_denied=None, native_skill=False):
        self.specs = tuple(specs)
        self.allowed = sdk_tool_names(self.specs, native_skill=native_skill)
        self.limits = limits
        self.recorder = recorder
        self.on_denied = on_denied
        self.tool_counts = Counter()
        self.pending_calls = defaultdict(list)
        self.approved_ids = set()
        self.denied_ids = set()
        self.tool_batches = set()
        self.dispatch_lock = asyncio.Lock()

    def sdk_failed(self, name, call_id):
        """只通知未到达 Hook 的失败。已获准的业务错误和已拒绝的调用都已处理。"""
        if call_id not in self.approved_ids and call_id not in self.denied_ids:
            self.deny({"tool": name, "tool_use_id": call_id, "origin": "sdk",
                       "reason": "SDK 未执行本次工具调用。"})

    def deny(self, event):
        self.denied_ids.add(event["tool_use_id"])
        if self.on_denied is not None:
            self.on_denied(event)
        self.recorder.record("advisor_sdk_tool_denied", event)

    def check_call(self, name, params, tool_use_id):
        """先检查允许的工具和调用 ID，再检查配额与业务限制。"""
        if name not in self.allowed:
            return "TOOL_UNAVAILABLE", "本轮未开放该工具。"
        if tool_use_id is not None and tool_use_id in self.approved_ids:
            return "TOOL_ALREADY_APPROVED", "这次调用已获准执行，请勿重复发送同一调用 ID。"
        return self.check_limits(name, params, tool_use_id)

    def check_limits(self, name, params, tool_use_id, *, final_submission=False):
        if self.tool_counts[name] >= self.limits.max_tool_calls_per_tool:
            return "TOOL_PER_NAME_LIMIT", f"此工具本轮已达到 {self.limits.max_tool_calls_per_tool} 次调用上限。"
        if sum(self.tool_counts.values()) >= self.limits.max_tool_calls:
            return "TOOL_TOTAL_LIMIT", f"本轮所有工具合计已达到 {self.limits.max_tool_calls} 次调用上限。"
        if len(self.tool_batches) >= self.limits.max_agent_turns and not final_submission:
            return "SDK_TOOL_TURN_LIMIT", f"本轮已达到 {self.limits.max_agent_turns} 轮 SDK 上限。"
        return None

    def approved(self, name, params, tool_use_id):
        """每次授权只允许一个匹配的 MCP 回调消费。"""
        self.pending_calls[name].append((params, tool_use_id))

    async def before_tool(self, data, tool_use_id, _context):
        name, params = data["tool_name"], data.get("tool_input", {})
        refusal = self.check_call(name, params, tool_use_id)
        if refusal:
            code, detail = refusal
            self.deny({"tool": name, "tool_use_id": tool_use_id, "code": code, "reason": detail})
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": detail}}
        self.tool_counts[name] += 1
        if tool_use_id is not None:
            self.approved_ids.add(tool_use_id)
        self.approved(name, params, tool_use_id)
        return {}

    def completion_hint(self, name, failed):
        """只在接近轮次上限时提示模型收尾。"""
        if len(self.tool_batches) >= self.limits.max_agent_turns - 1:
            return "请根据已有工具结果完成答复，说明仍缺的证据。"
        return None
