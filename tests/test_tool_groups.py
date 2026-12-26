"""预设装配、跨轮权限切换与共享待办处理函数的直接调用。"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.tools.dispatch import ToolDispatcher
from finance_agent.agent.tools.groups import get_profile, load_profiles
from finance_agent.agent.tools.task_tools import TASK_LIST_TOOL, TASK_TOOLS, TASK_UPDATE_TOOL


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

    def test_task_profile_permissions(self):
        """预设变化时，工具清单和执行范围须一起变化。"""
        dispatcher = ToolDispatcher(TASK_TOOLS)
        read = get_profile("tasks_readonly")
        write = get_profile("tasks")
        self.assertEqual(dispatcher.select_tools(read.names), [TASK_LIST_TOOL])
        self.assertEqual(dispatcher.select_tools(write.names), [TASK_LIST_TOOL, TASK_UPDATE_TOOL])
        self.assertTrue(read.restore_context and write.restore_context)

    def test_direct_calls_use_current_permissions(self):
        """复用同一分派器从只读切到读写，再切回只读。只保留待办进度，不继承写权限。"""
        dispatcher = ToolDispatcher(TASK_TOOLS)
        task = dict(session="seed:1", number=1, origin_session="seed", title="读公告",
                    kind="general", status="pending")
        turn = SimpleNamespace(data={"task_list": [task]}, recorder=SimpleNamespace(directory=Path("finish")),
                               question="完成读公告。")
        for mode, mark in (("tasks_readonly", " "), ("tasks", "x"), ("tasks_readonly", "x")):
            with self.subTest(profile=mode, mark=mark):
                names = get_profile(mode).names
                if mode == "tasks":
                    update = dispatcher.handler_for("update_advisor_task", names)
                    update({"operation": "complete", "task_id": "seed:1"}, turn)
                else:
                    with self.assertRaises(ValueError):
                        dispatcher.handler_for("update_advisor_task", names)
                result, _ = dispatcher.handler_for("list_advisor_tasks", names)({}, turn)
                self.assertEqual(result["当前任务列表"], [f"[{mark}] #1 读公告 task_id=seed:1"])
