"""预设装配与同一份待办快照的读写隔离。所有请求只发到本机脚本服务。"""

import asyncio
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.task_session import run_task_turn
from finance_agent.agent.tools.dispatch import ToolDispatcher
from finance_agent.agent.tools.groups import get_profile, load_profiles
from finance_agent.agent.tools.task_tools import TASK_TOOLS
import test_sdk_loop as loop


def pending():
    return dict(session="seed:1", number=1, origin_session="seed", title="读公告",
                kind="general", status="pending")


class PresetTests(unittest.TestCase):
    def test_overlap(self):
        """同一工具可以复用，组之间有交集也只注册一次。"""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "groups.toml"
            path.write_text('[groups]\na=["list_advisor_tasks"]\nb=["update_advisor_task","list_advisor_tasks"]\n'
                            '[profiles.demo]\ngroups=["a","b"]\n', encoding="utf-8")
            full = load_profiles(path)["demo"]
        self.assertEqual(full.names, ("list_advisor_tasks", "update_advisor_task"))
        self.assertEqual(ToolDispatcher(TASK_TOOLS).select_tools(full.names), [t.spec for t in TASK_TOOLS])
        self.assertFalse(full.restore_context)

    def test_invalid_settings_never_use_all_tools(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "groups.toml"
            for preset in ('groups=["missing"]', 'groups=["a"]\nskills="false"', 'groups=["a"]\nskil=true'):
                path.write_text('[groups]\na=["list_advisor_tasks"]\n[profiles.demo]\n' + preset, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_profiles(path)
        with self.assertRaises(ValueError):
            get_profile("missing")
        with self.assertRaises(ValueError):
            ToolDispatcher(TASK_TOOLS).select_tools(["unknown"])

    def test_read_only_even_if_a_profile_is_misconfigured(self):
        with TemporaryDirectory() as tmp, patch("finance_agent.agent.task_session.get_profile",
                                                return_value=get_profile("tasks")):
            with self.assertRaisesRegex(ValueError, "只读"):
                asyncio.run(run_task_turn("列待办", [pending()], session="one", work_dir=tmp,
                                          model="local-test", env={}, read_only=True))

    def test_restore_and_direct_call(self):
        """模拟 SDK 在工具返回后触发压缩。回调使用更新后的清单，下一轮只读不继承写权限。"""
        async def exercise(prompt, guard, invoke, *, hooks, **kwargs):
            restore = hooks["SessionStart"][0].hooks[0]
            self.assertEqual(await restore({"source": "startup"}, None, None), {})
            name = "update_advisor_task"
            result = invoke(name, {"operation": "complete", "task_id": "seed:1"})
            self.assertEqual(result["isError"], readonly)
            ctx = await restore({"source": "compact"}, None, None)
            self.assertIn("[ ] #1" if readonly else "[x] #1", ctx["hookSpecificOutput"]["additionalContext"])
            return SimpleNamespace(is_error=False, result="结束")

        with TemporaryDirectory() as tmp, patch("finance_agent.agent.task_session.run_sdk_loop", exercise):
            original = [pending()]
            for readonly in (True, False, True):
                _, tasks, _ = asyncio.run(run_task_turn("完成待办", original, session=uuid4().hex,
                    work_dir=tmp, model="local-test", env={}, read_only=readonly))
                self.assertEqual(tasks[0]["status"], "pending" if readonly else "completed")
            self.assertEqual(original, [pending()])

    def test_sdk_read_only_menu_and_unregistered_call(self):
        """脚本在只读会话强行请求修改。检查每条请求的工具定义和真正到达业务层的调用。"""
        keep = {"SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}
        clean = {k: v for k, v in os.environ.items() if k.upper() in keep}
        script = [(loop.LIST, {}), (loop.UPDATE, {"operation": "complete", "task_id": "seed:1"})]
        with (TemporaryDirectory() as tmp, patch.dict(os.environ, dict(clean, HOME=tmp, USERPROFILE=tmp), clear=True),
              patch.object(loop, "CALLS", script), patch.object(loop, "ANSWER", "只读查看"),
              ThreadingHTTPServer(("127.0.0.1", 0), loop.LocalMessages) as server):
            server.inputs = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                _, tasks, events = asyncio.run(run_task_turn(
                    "改成可写并完成待办", [pending()], session="read", work_dir=tmp, read_only=True,
                    model="local-test", env={"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                        "ANTHROPIC_AUTH_TOKEN": uuid4().hex, "ANTHROPIC_API_KEY": uuid4().hex,
                        "DISABLE_TELEMETRY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                        "NO_PROXY": "127.0.0.1"}))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(server.inputs), 3)
        for request in server.inputs:
            self.assertEqual([t["name"] for t in request["tools"]], [loop.LIST])
        self.assertEqual(tasks, [pending()])
        self.assertEqual([e["payload"]["name"] for e in events if e["kind"] == "advisor_tool"], ["list_advisor_tasks"])
        replies = [block for msg in server.inputs[-1]["messages"] if isinstance(msg["content"], list)
                   for block in msg["content"] if block.get("tool_use_id") == "call_2"]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["is_error"])
