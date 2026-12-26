"""用虚构标的和模拟核验回执测试待办工具。所有状态仅保留在本次测试的内存里。"""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.tools.task_tools import handle_task_list, handle_task_update
from finance_agent.agent.tools.registry import TASK_UPDATE_TOOL, TASK_LIST_TOOL
from finance_agent.agent.tools.strategy_tasks import pending_inputs, update_tasks


A = {"symbol": "demo.A", "name": "模拟甲"}
B = {"symbol": "demo.B", "name": "模拟乙"}


def make_turn(session, question, tasks=()):
    """每轮只接回任务快照，上一轮的账户核验结果不自动沿用。"""
    return SimpleNamespace(
        data={"task_list": deepcopy(list(tasks)), "task_question": question},
        question=question,
        recorder=SimpleNamespace(directory=Path(session)),
    )


def check_positions(turn, stocks, task_id=None, *, quantities=None, cash=None, required=()):
    """模拟持仓工具回执。required 为本次预检的缺项，只有账户回执可以提供数量和金额。"""
    quantities = quantities or {}
    known = {s["symbol"]: {} for s in stocks}
    for symbol, quantity in quantities.items():
        known[symbol]["quantity"] = quantity
    fields = {"available_cash_cny", "quantity", "sellable_quantity"}
    missing = {"sellable_quantity"}
    if cash is None:
        missing.add("available_cash_cny")
    if any("quantity" not in row for row in known.values()):
        missing.add("quantity")
    turn.data.update(strategy_check=True, position_check={
        "task_id": task_id, "stocks": stocks, "known": known, "cash": cash,
        "strategy": True, "missing": missing, "verified": fields - missing, "required": list(required),
    })


def update(turn, operation, **params):
    result, _ = handle_task_update({"operation": operation, **params}, turn)
    return result


def read_list(turn):
    result, _ = handle_task_list({}, turn)
    return result["当前任务列表"]


class TaskProgressTests(unittest.TestCase):
    def setUp(self):
        first = make_turn("plan", "为模拟甲和模拟乙分别拟定策略")
        check_positions(first, [A, B], required=["quantity"])
        self.opened = update(first, "create", kind="strategy")
        self.tasks = first.data["task_list"]
        self.a, self.b = [item["number"] for item in pending_inputs(self.tasks[0])]
        self.turn = make_turn("followup", "继续刚才的策略", self.tasks)

    def complete(self, item):
        return update(self.turn, "update", task_id="plan", item_id=item)

    def test_zero_is_known_and_only_selected_stock_advances(self):
        check_positions(self.turn, [A, B], "plan", quantities={"demo.A": 0}, required=["quantity"])
        result = self.complete(self.a)
        self.assertTrue(result["仍待补充"])
        self.assertIn("等待用户补充", result["主任务"])
        self.assertIn("不提交", result["主任务"])
        self.assertEqual(result["当前任务列表"], read_list(self.turn))
        task = self.turn.data["task_list"][0]
        self.assertEqual([(c["number"], c["symbol"]) for c in pending_inputs(task)], [(self.b, "demo.B")])
        self.assertEqual(len(pending_inputs(self.tasks[0])), 2)

    def test_missing_receipt_and_wrong_task_are_rejected(self):
        with self.assertRaises(ValueError):
            self.complete(self.a)
        check_positions(self.turn, [A, B], "other", quantities={"demo.A": 0}, required=["quantity"])
        with self.assertRaises(ValueError):
            self.complete(self.a)
        self.assertEqual(self.turn.data["task_list"], self.tasks)

    def test_invalid_batch_does_not_leave_partial_changes(self):
        check_positions(self.turn, [A, B], "plan", quantities={"demo.A": 0}, required=["quantity"])
        before = deepcopy(self.turn.data)
        for item in ([self.a, self.b], [self.a, self.a], [], 999, None):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.complete(item)
            self.assertEqual(self.turn.data, before)

    def test_summary_alone_cannot_complete_a_stock(self):
        """即使只有一只股票，汇总的已核实字段也不能代替逐股回执。"""
        first = make_turn("single", "为模拟甲拟定策略")
        check_positions(first, [A], required=["quantity"])
        update(first, "create", kind="strategy")
        turn = make_turn("next", "已核实空仓", first.data["task_list"])
        check_positions(turn, [A], "single", quantities={"demo.A": 0})
        receipt = turn.data["position_check"]
        known = receipt.pop("known")
        before = deepcopy(turn.data)
        with self.assertRaisesRegex(ValueError, "逐股"):
            update(turn, "update", task_id="single")
        self.assertEqual(turn.data, before)
        receipt["known"] = known
        update(turn, "update", task_id="single")
        self.assertEqual(turn.data["task_list"][0]["status"], "ready")

    def test_new_gap_keeps_existing_numbers(self):
        """先补齐持仓，再发现还缺资金。原任务和股数都不能重新编号。"""
        check_positions(self.turn, [A, B], "plan", quantities={"demo.A": 0, "demo.B": 100},
                        required=["available_cash_cny"])
        self.turn.data["order_goal"] = "buy_order"
        result = update(self.turn, "update", task_id="plan", item_id=[self.a, self.b])
        task = self.turn.data["task_list"][0]
        self.assertEqual(task["number"], self.tasks[0]["number"])
        self.assertEqual([c["number"] for c in task["prerequisites"]], [self.a, self.b, task["number"] + 1])
        self.assertEqual(task["status"], "waiting_input")
        self.assertEqual(result["当前任务列表"], read_list(self.turn))
        self.assertEqual([c["field"] for c in pending_inputs(task)], ["available_cash_cny"])
        self.assertIn("可用现金", "\n".join(result["当前任务列表"]))

    def test_ready_still_requires_delivery_to_the_correct_task(self):
        check_positions(self.turn, [A, B], "plan", quantities={"demo.A": 0, "demo.B": 100})
        result = self.complete([self.a, self.b])
        ready = self.turn.data["task_list"]
        self.assertFalse(result["仍待补充"])
        self.assertEqual(ready[0]["status"], "ready")
        reply = {"submitted_task_id": "plan"}
        self.assertEqual(update_tasks(ready, reply, "delivery"), ready)
        reply["position_cards"] = [{"symbol": "demo.A"}, {"symbol": "demo.B"}]
        self.assertEqual(update_tasks(ready, {**reply, "submitted_task_id": "other"}, "delivery"), ready)
        done = update_tasks(ready, reply, "delivery")
        self.assertEqual(done[0]["status"], "completed")
        self.assertEqual(read_list(make_turn("review", "回读待办", done)), [])

    def test_list_does_not_select_a_different_chat_or_change_state(self):
        before = deepcopy(self.turn.data)
        self.assertEqual(read_list(self.turn), self.opened["当前任务列表"])
        with self.assertRaises(ValueError):
            handle_task_list({"chat_id": "other"}, self.turn)
        self.assertEqual(self.turn.data, before)
        self.assertEqual(read_list(make_turn("other", "查看进度")), [])

    def test_cash_is_one_account_item_and_zero_is_a_valid_receipt(self):
        first = make_turn("cash", "为两只模拟股票核对可用现金")
        amounts = {"demo.A": 0, "demo.B": 100}
        check_positions(first, [A, B], quantities=amounts, required=["available_cash_cny"])
        update(first, "create", kind="strategy")
        task = first.data["task_list"][0]
        self.assertEqual(len(pending_inputs(task)), 1)
        follow = make_turn("next", "已确认可用现金", [task])
        check_positions(follow, [A, B], "cash", quantities=amounts, cash=0)
        update(follow, "update", task_id="cash")
        ready = follow.data["task_list"][0]
        self.assertEqual(ready["status"], "ready")
        self.assertTrue(all("value" not in c for c in ready["prerequisites"]))

    def test_tool_contracts_do_not_accept_injected_account_values(self):
        self.assertEqual(TASK_UPDATE_TOOL["name"], "update_advisor_task")
        self.assertEqual(TASK_LIST_TOOL["name"], "list_advisor_tasks")
        schema = TASK_UPDATE_TOOL["input_schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(TASK_LIST_TOOL["input_schema"]["properties"], {})
        self.assertFalse(TASK_LIST_TOOL["input_schema"]["additionalProperties"])
        check_positions(self.turn, [A, B], "plan", quantities={"demo.A": 0}, required=["quantity"])
        for extra in ({"quantity": 100}, {"missing_fields": ["quantity"]}, {"available_cash_cny": 0}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                update(self.turn, "update", task_id="plan", item_id=self.a, **extra)
        self.assertEqual(self.turn.data["task_list"], self.tasks)


class TaskSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tasks = []
        for task_id, purpose, question in (
            ("demo-buy", "buy_order", "拟一份模拟甲买入计划"),
            ("demo-sell", "sell_order", "拟一份模拟甲减仓计划"),
        ):
            turn = make_turn(task_id, question, self.tasks)
            extra = "available_cash_cny" if purpose == "buy_order" else "sellable_quantity"
            check_positions(turn, [A], required=["quantity", extra])
            turn.data["order_goal"] = purpose
            update(turn, "create", kind="strategy")
            self.tasks = turn.data["task_list"]
        self.buy, self.sell = self.tasks

    def test_confirmation_preserves_original_goal_without_writing_a_position(self):
        turn = make_turn("next", f"确认后继续 #{self.buy['number']}", self.tasks)
        turn.data.update(account_draft={"positions": [{**A, "quantity": 300}]}, account_draft_changed=True)
        update(turn, "update", task_id=self.buy["session"])
        selected, other = turn.data["task_list"]
        self.assertEqual(selected["status"], "waiting_confirmation")
        self.assertEqual(selected["order_goal"], "buy_order")
        self.assertNotIn("quantity", selected)
        self.assertEqual(other, self.sell)

    def test_confirmation_cannot_bind_the_other_plan(self):
        """同股有两项策略，持仓草稿正确也不能绕过用户指定的主任务。"""
        turn = make_turn("next", f"确认模拟甲持仓后继续 #{self.buy['number']}", self.tasks)
        turn.data.update(account_draft={"positions": [{**A, "quantity": 300}]}, account_draft_changed=True)
        before = deepcopy(turn.data)
        with self.assertRaises(ValueError):
            update(turn, "update", task_id=self.sell["session"])
        self.assertEqual(turn.data, before)

    def test_bound_receipt_cannot_switch_plan_at_confirmation(self):
        turn = make_turn("next", "确认持仓后继续刚才的计划。", self.tasks)
        check_positions(turn, [A], self.buy["session"], required=["quantity"])
        turn.data.update(account_draft={"positions": [{**A, "quantity": 300}]}, account_draft_changed=True)
        before = deepcopy(turn.data)
        with self.assertRaises(ValueError):
            update(turn, "update", task_id=self.sell["session"])
        self.assertEqual(turn.data, before)
        update(turn, "update", task_id=self.buy["session"])
        self.assertEqual(turn.data["confirmation_task"]["session"], self.buy["session"])

    def test_cancel_buy_by_quote_keeps_sell(self):
        """用户未给编号。用已选中的买入计划 ID 和本轮原话更新，不影响同股卖出计划。"""
        quote = "取消模拟甲买入计划"
        turn = make_turn("next", quote + "，减仓计划保留。", self.tasks)
        turn.data["task_target_stocks"] = [A]
        result = update(turn, "cancel", task_id=self.buy["session"], cancel_quote=quote)
        cancelled, kept = turn.data["task_list"]
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse(pending_inputs(cancelled))
        self.assertEqual(kept, self.sell)
        self.assertEqual(result["当前任务列表"], read_list(turn))

    def test_unknown_cancel_number_cannot_target_a_kept_plan(self):
        quote = "取消 #99"
        turn = make_turn("next", f"{quote}，#{self.buy['number']} 买入计划继续保留。", self.tasks)
        before = deepcopy(turn.data)
        with self.assertRaises(ValueError):
            update(turn, "cancel", task_id=self.buy["session"], cancel_quote=quote)
        self.assertEqual(turn.data, before)

    def test_explicit_cancel_leaves_other_task_intact(self):
        question = f"取消 #{self.sell['number']}"
        turn = make_turn("next", question, self.tasks)
        update(turn, "cancel", task_id=self.sell["session"], cancel_quote=question)
        other, cancelled = turn.data["task_list"]
        self.assertEqual(other, self.buy)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse(pending_inputs(cancelled))

    def test_unrelated_words_and_punctuation_do_not_block_cancel(self):
        """模型已提交明确撤销，另一句话中的时间词或问号不应否决它。"""
        quote = f"取消 #{self.sell['number']}"
        for question in (quote + "，明天再研究其他股票。", quote + "。买入计划还在吗？",
                         "如果有需要我会重建，现在" + quote + "。", quote + "「减仓计划」。"):
            with self.subTest(question=question):
                turn = make_turn("next", question, self.tasks)
                update(turn, "cancel", task_id=self.sell["session"], cancel_quote=quote)
                kept, cancelled = turn.data["task_list"]
                self.assertEqual(kept, self.buy)
                self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_rejects_invented_quotes_or_other_targets(self):
        quote = f"取消 #{self.sell['number']}"
        for target, evidence in ((self.sell["session"], "撤销另一份计划"),
                                 (self.buy["session"], quote), ("unknown", quote)):
            with self.subTest(target=target, evidence=evidence):
                turn = make_turn("next", quote, self.tasks)
                before = deepcopy(turn.data)
                with self.assertRaises(ValueError):
                    update(turn, "cancel", task_id=target, cancel_quote=evidence)
                self.assertEqual(turn.data, before)

    def test_conditional_request_without_a_tool_action_keeps_the_plan(self):
        """语义判断交给模型。没有工具动作时，应用不得从用户原话自行撤销。"""
        question = f"如果情况有变就取消 #{self.sell['number']}"
        turn = make_turn("next", question, self.tasks)
        read_list(turn)
        self.assertEqual(update_tasks(turn.data["task_list"], {}, "next"), self.tasks)


if __name__ == "__main__":
    unittest.main()
