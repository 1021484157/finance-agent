"""通过待办工具处理函数验证跨轮任务文本、会话隔离和交付边界，仅使用内存快照。"""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.tools.dispatch import AdvisorTools
from finance_agent.agent.tools.registry import TASK_UPDATE_TOOL


def turn(session, question, tasks=()):
    return SimpleNamespace(question=question, recorder=SimpleNamespace(directory=Path(session)),
                           data={"task_list": list(tasks), "task_question": question})


def change(current, operation, **params):
    result, _ = AdvisorTools.handle_task_update({"operation": operation, **params}, current)
    return result


class GeneralTaskTests(unittest.TestCase):
    def setUp(self):
        start = turn("start", "记两项待办，先读公告，读完再整理笔记。")
        self.read = change(start, "create", title="读公告")["任务ID"]
        self.notes = change(start, "create", title="整理笔记（读完公告再做）")["任务ID"]
        self.tasks = start.data["task_list"]
        self.a, self.b = [task["number"] for task in self.tasks]

    def reject(self, current, operation, **params):
        """拒绝无效操作时，其他待办及本轮标志也不能发生变化。"""
        before = deepcopy(current.data)
        with self.assertRaises(ValueError):
            change(current, operation, **params)
        self.assertEqual(current.data, before)

    def test_create_and_read(self):
        self.assertNotEqual(self.read, self.notes)
        self.assertNotEqual(self.a, self.b)
        self.assertEqual([t["session"] for t in self.tasks], [self.read, self.notes])
        current = turn("list", "现在有哪些待办？", self.tasks)
        before = deepcopy(current.data)
        result, _ = AdvisorTools.handle_task_list({}, current)
        for title in ("读公告", "整理笔记"):
            self.assertIn(title, "\n".join(result["当前任务列表"]))
        self.assertEqual(current.data, before)

    def test_rename_keeps_text_and_id_across_turns(self):
        current = turn("edit", "第二项改为整理年报笔记，先后要求保留。", self.tasks)
        title = "整理年报笔记（读完公告再做）"
        result = change(current, "update", task_id=self.notes, title=title)
        updated = current.data["task_list"]
        self.assertEqual(updated[0], self.tasks[0])
        self.assertEqual(updated[1], {**self.tasks[1], "title": title, "last_session": "edit"})
        follow = turn("next", "查一下待办。", updated)
        listed, _ = AdvisorTools.handle_task_list({}, follow)
        self.assertEqual(result["当前任务列表"], listed["当前任务列表"])
        self.assertIn(title, listed["当前任务列表"][1])

    def test_one_message_can_complete_two_tasks(self):
        current = turn("finish", f"读完公告也整理好了笔记，依次勾掉 #{self.a} 和 #{self.b}。", self.tasks)
        change(current, "complete", task_id=self.read)
        self.assertEqual(current.data["task_list"][1], self.tasks[1])
        change(current, "complete", task_id=self.notes)
        self.assertEqual([t["status"] for t in current.data["task_list"]], ["completed", "completed"])

    def test_only_selected_task_changes(self):
        current = turn("finish", f"只勾掉 #{self.a}，#{self.b} 先留着。", self.tasks)
        change(current, "complete", task_id=self.read)
        self.assertEqual(current.data["task_list"][0]["status"], "completed")
        self.assertEqual(current.data["task_list"][1], self.tasks[1])
        self.reject(current, "complete", task_id=self.read)

    def test_rename_checks_target_not_title(self):
        current = turn("edit", f"把 #{self.a} 改成核对公告。", self.tasks)
        self.reject(current, "update", task_id=self.notes, title=f"等 #{self.a} 完成后整理笔记")
        linked = turn("link", f"把 #{self.b} 改成读完 #{self.a} 后写笔记。", self.tasks)
        title = f"写笔记（读完 #{self.a} 再做）"
        change(linked, "update", task_id=self.notes, title=title)
        first, second = linked.data["task_list"]
        self.assertEqual(first, self.tasks[0])
        self.assertEqual(second["title"], title)

    def test_task_text_is_not_a_completion_gate(self):
        """普通先后要求由模型判断，程序不从标题推断权限或阻塞状态。"""
        current = turn("finish", "第二件已经独立办完，勾掉整理笔记。", self.tasks)
        change(current, "complete", task_id=self.notes)
        self.assertEqual(current.data["task_list"][0], self.tasks[0])
        self.assertEqual(current.data["task_list"][1]["status"], "completed")

    def test_task_contract_uses_one_line_of_text(self):
        self.assertNotIn("depends_on", TASK_UPDATE_TOOL["input_schema"]["properties"])
        self.assertNotIn("depends_on", self.tasks[1])
        current = turn("edit", "调整任务说明。", self.tasks)
        self.reject(current, "update", task_id=self.notes, title="调整笔记", depends_on=[])
        for title in (None, "  ", "第一行\n第二行", "文" * 161):
            with self.subTest(title=title):
                self.reject(current, "update", task_id=self.notes, title=title)

    def test_cancel_does_not_change_another_task(self):
        current = turn("cancel", "取消读公告。", self.tasks)
        change(current, "cancel", task_id=self.read, cancel_quote="取消读公告")
        first, second = current.data["task_list"]
        self.assertEqual(first["status"], "cancelled")
        self.assertEqual(second, self.tasks[1])
        self.reject(current, "complete", task_id=self.read)

    def test_wrong_chat_or_number(self):
        other = turn("other", "读完公告了。")
        change(other, "create", title="读公告")
        self.reject(other, "complete", task_id=self.read)
        current = turn("finish", f"完成 #{self.a}。", self.tasks)
        self.reject(current, "complete", task_id=self.notes)

    def test_unsupported_arguments(self):
        current = turn("edit", "只看看待办。", self.tasks)
        self.reject(current, "cancel", task_id=self.read, cancel_quote="取消读公告")
        self.reject(current, "update", task_id=self.notes, title="伪造完成", status="completed")
        self.reject(current, "create", title="伪造持仓", quantity=100)

    def test_strategy_still_requires_delivery(self):
        strategy = {"session": "plan", "kind": "position_strategy", "status": "ready",
                    "number": max(self.a, self.b) + 1, "question": "为模拟甲拟定交易策略",
                    "stocks": [{"symbol": "demo.A", "name": "模拟甲"}]}
        current = turn("mixed", "检查当前任务。", [*self.tasks, strategy])
        self.reject(current, "complete", task_id="plan")
        result = change(current, "complete", task_id=self.read)
        self.assertEqual(current.data["task_list"][-1], strategy)
        self.assertIn("模拟甲", "\n".join(result["当前任务列表"]))


if __name__ == "__main__":
    unittest.main()
