"""隔离验证工具绑定、单次授权、错误标记和额度边界。"""

import asyncio
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.tool_guard import ToolGuard, request_available
from finance_agent.agent.tools.dispatch import ToolDispatcher
from finance_agent.agent.tools.task_tools import TASK_LIST_TOOL, TASK_TOOLS, TASK_UPDATE_TOOL
from finance_agent.agent.tools.mcp import AgentTool, CURRENT_TOOL_ID, advisor_tool_name, register_sdk_tools


class ToolRegistryTests(unittest.TestCase):
    def test_scope_and_bindings(self):
        dispatcher = ToolDispatcher(TASK_TOOLS)
        catalog = dispatcher.catalog
        self.assertEqual(len(catalog), 2)
        self.assertEqual(dispatcher.select_tools([TASK_LIST_TOOL]), [TASK_LIST_TOOL])
        self.assertIs(catalog, dispatcher.catalog)
        self.assertEqual(dispatcher.select_tools([]), [])
        with self.assertRaises(ValueError):
            ToolDispatcher((*TASK_TOOLS, *TASK_TOOLS))
        with self.assertRaises(ValueError):
            ToolGuard([TASK_LIST_TOOL, TASK_LIST_TOOL], Mock(), Mock())
        for spec in ({"name": "unknown"}, {**TASK_LIST_TOOL, "input_schema": {}}):
            with self.assertRaises(ValueError):
                dispatcher.select_tools([spec])
        turn = SimpleNamespace(data={"task_list": [], "allowed_tools": {TASK_LIST_TOOL["name"]}})
        handler = dispatcher.handler_for(TASK_LIST_TOOL["name"], turn.data["allowed_tools"])
        result, _ = handler({}, turn)
        self.assertEqual(result["当前任务列表"], [])
        with self.assertRaises(ValueError):
            dispatcher.handler_for(TASK_UPDATE_TOOL["name"], turn.data["allowed_tools"])
        self.assertEqual(turn.data["task_list"], [])

    def test_dispatcher_has_no_default_business_tools(self):
        """任意工具组均可独立装配。加入允许清单不能使未绑定的工具生效。"""
        spec = {"name": "echo"}
        handler = Mock()
        dispatcher = ToolDispatcher([AgentTool(spec, handler)])
        self.assertEqual(list(dispatcher.catalog), ["echo"])
        self.assertIs(dispatcher.handler_for("echo", {"echo"}), handler)
        with self.assertRaises(ValueError):
            dispatcher.handler_for("echo", set())
        with self.assertRaises(ValueError):
            dispatcher.handler_for(TASK_LIST_TOOL["name"], {TASK_LIST_TOOL["name"]})
        handler.assert_not_called()

    def test_authorization_consumed_once(self):
        async def check():
            specs = [TASK_LIST_TOOL]
            limits = SimpleNamespace(max_tool_calls=1, max_tool_calls_per_tool=2, max_agent_turns=2)
            guard = ToolGuard(specs, limits, Mock())
            called = []
            def invoke(name, params):
                called.append(CURRENT_TOOL_ID.get())
                return {"content": [{"type": "text", "text": "[]"}], "isError": False}

            entry, = register_sdk_tools(specs, guard, invoke)
            query = {"tool_name": advisor_tool_name(entry.name), "tool_input": {}}
            other = {"tool_name": advisor_tool_name(TASK_UPDATE_TOOL["name"])}
            self.assertTrue(await guard.before_tool(other, "other", None))
            self.assertTrue((await entry.handler({}))["is_error"])
            self.assertEqual(await guard.before_tool(query, "first", None), {})
            self.assertTrue((await entry.handler({"extra": True}))["is_error"])
            results = await asyncio.gather(entry.handler({}), entry.handler({}))
            self.assertCountEqual([r["is_error"] for r in results], [True, False])
            self.assertTrue(await guard.before_tool(query, "first", None))
            self.assertTrue(await guard.before_tool(query, "second", None))
            self.assertEqual(called, ["first"])
            self.assertIsNone(CURRENT_TOOL_ID.get())
        asyncio.run(check())

    def test_request_budget(self):
        self.assertFalse(request_available(SimpleNamespace(calls=0), 8))
        relay = Mock()
        for count, expected in [(None, False), (0, False), (1, True), (7, True), (8, False)]:
            relay.reserved_calls.return_value = count
            self.assertEqual(request_available(relay, 8), expected)
        relay.reserved_calls.return_value = 7
        self.assertFalse(request_available(relay, 8, requests=2))
        for exc in (OSError(), sqlite3.OperationalError()):
            relay.reserved_calls.side_effect = exc
            self.assertFalse(request_available(relay, 8))
