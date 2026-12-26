"""共用 SDK 消息循环。工具交还结果后，继续消费同一请求流直到 SDK 返回终态。"""

import asyncio

from finance_agent.agent.tools.mcp import register_sdk_tools
from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, ResultMessage,
                              SystemMessage, create_sdk_mcp_server,
                              ToolResultBlock, ToolUseBlock, UserMessage)


async def run_sdk_loop(prompt, guard, invoke, *, client_type=ClaudeSDKClient,
                       server_factory=create_sdk_mcp_server, hooks=None, **settings):
    """由 SDK 续办。单次调用有独立超时、工具预算和授权队列。"""
    tools = register_sdk_tools(guard.specs, guard, invoke)
    server = server_factory("advisor", tools=tools)
    hooks = {**(hooks or {}), "PreToolUse": [HookMatcher(hooks=[guard.before_tool])]}
    options = ClaudeAgentOptions(
        allowed_tools=guard.allowed, strict_mcp_config=True, permission_mode="dontAsk",
        tools=settings.pop("tools", []), skills=settings.pop("skills", []), setting_sources=[],
        max_turns=guard.limits.max_agent_turns, mcp_servers={"advisor": server}, hooks=hooks, **settings,
    )
    recorder = guard.recorder
    summary = None
    pending = {}  # 只关联调用编号和名称，执行结果无需解析错误正文。
    async with asyncio.timeout(guard.limits.request_timeout_seconds):
        async with client_type(options=options) as client:
            await client.query(prompt)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    calls = [item for item in message.content if isinstance(item, ToolUseBlock)]
                    if calls:
                        guard.tool_batches.add(message.message_id or message.uuid)
                    pending.update((c.id, c.name) for c in calls if c.id and c.name in guard.allowed)
                elif isinstance(message, UserMessage) and isinstance(message.content, list):
                    for item in message.content:
                        if isinstance(item, ToolResultBlock):
                            name = pending.pop(item.tool_use_id, None)
                            if name and item.is_error:
                                guard.sdk_failed(name, item.tool_use_id)
                if isinstance(message, SystemMessage) and message.subtype == "compact_boundary":
                    metadata = message.data.get("compact_metadata") or {}
                    recorder.record("advisor_sdk_compaction_completed",
                                    {key: metadata[key] for key in ("trigger", "pre_tokens") if key in metadata})
                recorder.record("advisor_sdk_message", message)
                if isinstance(message, ResultMessage):
                    summary = message
    return summary
