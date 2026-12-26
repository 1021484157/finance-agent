"""用合成账户核对多标的草稿、撤回、并发冲突和整批确认，不需要行情或模型。"""

from copy import deepcopy
from datetime import datetime
import unittest

from finance_agent.agent.tools.account import draft_context, edit_draft
from finance_agent.domain.account_changes import account_fields, apply_changes, merge_changes, position_fields


A, B = "sh.600001", "sz.000002"
STAMP = "2090-01-02T09:00:00+00:00"


def resolve(name):
    for code, label in ((A, "模拟甲"), (B, "模拟乙")):
        if name in (code, code[3:], label):
            return {"symbol": code, "name": label}
    raise ValueError("标的未确定")


class AccountChangesTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "positions": {A: dict(resolve(A), quantity=500, sellable_quantity=300,
                                  average_cost_cny="8", updated_at=STAMP)},
            "account": dict(available_cash_cny="1200", account_value_cny="13000", updated_at=STAMP),
            "notes": [{"title": "保留原值"}],
        }

    def merge(self, old=None, **params):
        return merge_changes(old, params, self.snapshot, resolve)

    def test_incremental_preview_and_confirmation(self):
        original = deepcopy(self.snapshot)
        first = self.merge(positions=[dict(stock="模拟甲", average_cost_cny="8.1250")],
                           account={"available_cash_cny": 0})
        self.assertEqual(first["positions"][0]["sellable_quantity"], 300)
        draft = self.merge(first, positions=[dict(stock=A, quantity=400), dict(stock="模拟乙", quantity=0)])
        self.assertEqual(first["positions"][0]["quantity"], 500)
        self.assertEqual(draft["positions"][0]["average_cost_cny"], "8.1250")
        self.assertIsNone(draft["positions"][0]["sellable_quantity"])
        saved = apply_changes(self.snapshot, draft)
        self.assertEqual(saved["account"]["available_cash_cny"], "0")
        self.assertEqual(saved["account"]["account_value_cny"], "13000")
        self.assertEqual(saved["positions"][B]["sellable_quantity"], 0)
        self.assertIsNone(saved["positions"][B]["average_cost_cny"])
        self.assertNotIn("available_cash_cny", saved["positions"][A])
        self.assertNotIn("changed_fields", saved["positions"][A])
        self.assertEqual(saved["notes"], original["notes"])
        self.assertEqual(self.snapshot, original)

    def test_explicit_values_survive_correction_but_old_snapshot_does_not(self):
        draft = self.merge(positions=[dict(stock=A, sellable_quantity=150)])
        changed = self.merge(draft, positions=[dict(stock=A, quantity=200)])
        self.assertEqual(changed["positions"][0]["sellable_quantity"], 150)
        self.assertIsNone(changed["positions"][0]["average_cost_cny"])
        with self.assertRaisesRegex(ValueError, "可卖股数"):
            self.merge(draft, positions=[dict(stock=A, quantity=100)])
        cleared = self.merge(draft, positions=[dict(stock=A, quantity=0)])
        self.assertEqual(cleared["positions"][0]["sellable_quantity"], 0)

    def test_withdraw_only_unconfirmed_fields(self):
        draft = self.merge(positions=[dict(stock=A, quantity=0), dict(stock=B, quantity=100)],
                           account=dict(account_value_cny=11000, available_cash_cny=900))
        selected = self.merge(draft, remove_stocks=["模拟甲"], remove_funds=["available_cash_cny"])
        saved = apply_changes(self.snapshot, selected)
        self.assertEqual(saved["positions"][A], self.snapshot["positions"][A])
        self.assertEqual(saved["account"]["available_cash_cny"], "1200")
        self.assertEqual(selected["changed_funds"], ["account_value_cny"])
        self.assertIsNone(self.merge(selected, remove_stocks=[B], remove_funds=["account_value_cny"]))
        self.assertIsNone(self.merge(draft, discard_all=True))

    def test_aliases_and_conflicting_changes_are_rejected(self):
        draft = self.merge(positions=[dict(stock=A, quantity=10)], account=dict(available_cash_cny=5))
        for params in [
            dict(positions=[dict(stock=A, quantity=40), dict(stock="模拟甲", quantity=50)]),
            dict(positions=[dict(stock=A, quantity=40)], remove_stocks=["600001"]),
            dict(remove_stocks=["600001", A]), dict(remove_stocks=[B]),
            dict(remove_funds=["available_cash_cny"], account=dict(available_cash_cny=90)),
            dict(remove_funds=["account_value_cny"]), dict(discard_all=True, remove_stocks=[A]),
        ]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.merge(draft, **params)

    def test_unknown_is_not_zero_and_tool_fields_are_strict(self):
        for params in [
            {}, dict(discard_all=1), dict(account={}), dict(account=None),
            dict(account=dict(available_cash_cny=None)), dict(account=dict(available_cash_cny=True)),
            dict(account=dict(account_value_cny=0)), dict(account=dict(available_cash_cny=13001)),
            dict(account=dict(available_cash_cny="1.00001")), dict(expected_updated_at=STAMP),
            dict(positions=[dict(stock="模拟", quantity=0)]), dict(positions=[dict(stock=A)]),
            dict(positions=[dict(stock=B, sellable_quantity=0)]), dict(positions=[dict(stock=A, quantity="0")]),
            dict(positions=[dict(stock=A, quantity=True)]), dict(positions=[dict(stock=A, quantity=None)]),
            dict(positions=[dict(stock=A, quantity=0, average_cost_cny=9)]),
            dict(positions=[dict(stock=A, sellable_quantity=501)]),
        ]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.merge(**params)
        self.assertEqual(account_fields({"available_cash_cny": 0}), {"available_cash_cny": "0", "account_value_cny": None})
        self.assertIsNone(position_fields({"quantity": 30})["sellable_quantity"])

    def test_tool_reply_tracks_only_current_draft(self):
        """工具回执只展示当前项目，不暴露版本号或未改的账户总额。"""
        before = deepcopy(self.snapshot)
        first, _ = edit_draft(None, {"positions": [{"stock": A, "quantity": 800}]}, self.snapshot, resolve)
        draft, result = edit_draft(first, {"account": {"available_cash_cny": 0}}, self.snapshot, resolve)
        visible = result["当前草稿"]
        self.assertEqual(visible, draft_context(draft))
        self.assertEqual(visible["account"], {"available_cash_cny": "0"})
        self.assertEqual(visible["positions"], [{**resolve(A), "quantity": 800}])
        kept, reply = edit_draft(draft, {"remove_stocks": [A]}, self.snapshot, resolve)
        self.assertEqual(reply["当前草稿"], {"positions": [], "account": visible["account"]})
        self.assertIsNone(edit_draft(kept, {"discard_all": True}, self.snapshot, resolve)[0])
        self.assertEqual(self.snapshot, before)

    def test_rejected_tool_edit_preserves_input(self):
        draft = self.merge(positions=[dict(stock=A, quantity=800)])
        before = deepcopy(draft)
        with self.assertRaises(ValueError):
            edit_draft(draft, {"remove_stocks": [A], "positions": [{"stock": "未知", "quantity": 0}]},
                       self.snapshot, resolve)
        self.assertEqual(draft, before)
        with self.assertRaises(ValueError):
            edit_draft(None, {"discard_all": True}, self.snapshot, resolve)

    def test_late_conflict_is_atomic_and_can_be_removed(self):
        draft = self.merge(positions=[dict(stock=A, quantity=300), dict(stock=B, quantity=0)],
                           account=dict(available_cash_cny=1000))
        self.snapshot["account"]["updated_at"] = "changed"
        before = deepcopy(self.snapshot)
        with self.assertRaises(ValueError):
            apply_changes(self.snapshot, draft)
        self.assertEqual(self.snapshot, before)
        with self.assertRaises(ValueError):
            self.merge(draft, account=dict(available_cash_cny=900))
        kept = self.merge(draft, remove_funds=["available_cash_cny"])
        self.snapshot["positions"][B] = dict(resolve(B), quantity=700, updated_at="new")
        with self.assertRaises(ValueError):
            apply_changes(self.snapshot, kept)
        with self.assertRaises(ValueError):
            self.merge(kept, positions=[dict(stock=B, quantity=500)])
        saved = apply_changes(self.snapshot, self.merge(kept, remove_stocks=[B]))
        self.assertEqual(saved["positions"][B]["quantity"], 700)
        self.assertEqual(saved["positions"][A]["quantity"], 300)

    def test_equal_values_advance_versions_despite_clock_rollback(self):
        draft = self.merge(positions=[dict(stock=A, quantity=500)], account=dict(available_cash_cny=1200))
        saved = apply_changes(self.snapshot, draft)
        for item in saved["positions"][A], saved["account"]:
            self.assertGreater(datetime.fromisoformat(item["updated_at"]), datetime.fromisoformat(STAMP))
        with self.assertRaises(ValueError):
            apply_changes(saved, draft)

    def test_empty_or_incomplete_confirmation_is_rejected(self):
        draft = self.merge(positions=[dict(stock=B, quantity=300)])
        del draft["positions"][0]["expected_updated_at"]
        altered = self.merge(account=dict(available_cash_cny=200))
        altered["account"]["account_value_cny"] = "5000"
        for item in (None, {}, {"positions": [], "account": None}, draft, altered):
            with self.subTest(draft=item), self.assertRaises(ValueError):
                apply_changes(self.snapshot, item)
