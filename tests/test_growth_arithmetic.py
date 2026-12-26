"""增长率与金额不能混用。核对聊天计算工具的入参、口径及退回边界。"""

from decimal import Decimal
import unittest

from finance_agent.calculations import calculate_batch, BASIC_OPS
from finance_agent.agent.tools.calculate import CALCULATE_TOOL


def expression(op, left, right):
    return {"op": op, "left": str(left), "right": str(right)}


def run_one(op, left, right):
    return calculate_batch({"items": [expression(op, left, right)]})[0]


class GrowthArithmeticTests(unittest.TestCase):
    def test_reported_growth_can_exceed_one_hundred_percent(self):
        """回归将超过 100% 的同比增速错当成本期倍数，及把金额增速当成比率增速。"""
        base, sales, change = calculate_batch({"items": [
            expression("prior_from_growth", "458.32", "108.42"),
            expression("prior_from_growth", "3324.60", "45.09"),
            expression("ratio_growth", "108.42", "45.09"),
        ]})
        self.assertEqual(base["本期相对基期倍数"], "2.0842")
        self.assertEqual(round(Decimal(base["result"]), 2), Decimal("219.90"))
        self.assertEqual(round(Decimal(sales["result"]), 2), Decimal("2291.41"))
        self.assertEqual(round(Decimal(change["result"]), 2), Decimal("43.65"))
        self.assertEqual(change["比率方向"], "上升")
        self.assertEqual(change["结果口径"], "比率相对增速（%），非百分点差")

    def test_direction_and_inverse(self):
        self.assertEqual(run_one("prior_from_growth", 75, -25)["result"], "100")
        self.assertEqual(run_one("prior_from_growth", -20, -120)["result"], "100")
        for left, right, expected, direction in [
            (20, 50, -20, "下降"), (-40, -20, -25, "下降"), (50, 50, 0, "持平"), (-100, 10, -100, "下降")
        ]:
            result = run_one("ratio_growth", left, right)
            self.assertEqual(result["比率方向"], direction)
            self.assertEqual(Decimal(result["result"]), Decimal(expected))

    def test_ambiguous_or_invalid_base_rejects_whole_batch(self):
        for item in [expression("prior_from_growth", 0, -100), expression("prior_from_growth", -8, 30),
                     expression("prior_from_growth", 0, 0), expression("ratio_growth", 0, -100),
                     expression("ratio_growth", 2, -110), expression("prior_from_growth", 100, "5%")]:
            with self.assertRaisesRegex(ValueError, r"items\[1\].*本批未返回结果"):
                calculate_batch({"items": [expression("divide", 9, 2), item]})

    def test_contract_and_plain_division_are_independent(self):
        ops = CALCULATE_TOOL["input_schema"]["properties"]["items"]["items"]["properties"]["op"]["enum"]
        self.assertTrue({"ratio_growth", "prior_from_growth"}.issubset(ops))
        self.assertNotIn("ratio_growth", BASIC_OPS)
        self.assertEqual(run_one("divide", 5, 2)["result"], "2.5")
        self.assertEqual(run_one("period_cash_flow", 6, 10)["现金流方向"], "净流出")

    def test_returned_amounts_can_be_used_without_rounding_or_retry(self):
        """原始失败是第二批直接复用高精度 result，却被第一批工具自己的 Schema 拒绝。"""
        from jsonschema import validate
        income = run_one("prior_from_growth", "458.32", "108.42")["result"]
        sales = run_one("prior_from_growth", "3324.60", "45.09")["result"]
        next_args = {"items": [expression("percent", income, sales)]}
        validate(next_args, CALCULATE_TOOL["input_schema"])
        self.assertEqual(round(Decimal(calculate_batch(next_args)[0]["result"]), 4), Decimal("9.5968"))
        with self.assertRaisesRegex(ValueError, "64 位"):
            run_one("divide", "0." + "1" * 65, 3)
