"""合成账户与日线，离线核对历史查询权限及策略卡的确定性约束。"""

from datetime import datetime
import unittest
from unittest.mock import patch

from finance_agent.agent.tools import orders
from finance_agent.agent.tools.order_checks import validate_strategy_wiki
from finance_agent.agent.tools.order_schema import ChatStrategySubmission, OrderInputsMissing
from finance_agent.agent.tools.position_query import historical_position


SYMBOL = "sh.600001"
ACCOUNT = dict(symbol=SYMBOL, name="模拟甲", quantity=300, sellable_quantity=100,
               average_cost_cny="9", available_cash_cny="1000", account_value_cny="4000")
MARKET = {SYMBOL: dict(source=1, basis_price="10")}


class HistoricalPositionTests(unittest.TestCase):
    def test_account_and_portfolio_do_not_verify_a_stock(self):
        funds, verified = historical_position({"scope": "account"}, ACCOUNT)
        self.assertFalse(verified)
        self.assertNotIn("持仓", funds)
        self.assertEqual(funds["账户资金"]["available_cash_cny"], "1000")
        portfolio, verified = historical_position({"scope": "portfolio"}, ACCOUNT)
        self.assertFalse(verified)
        self.assertEqual(portfolio["持仓"][0]["quantity"], 300)
        self.assertNotIn("available_cash_cny", portfolio["持仓"][0])

    def test_stock_receipt_is_a_copy_of_the_frozen_account(self):
        account = ACCOUNT.copy()
        receipt, verified = historical_position({"stocks": [SYMBOL], "purpose": "strategy"}, account)
        self.assertTrue(verified)
        self.assertEqual(receipt["持仓"], [ACCOUNT])
        receipt["持仓"][0]["quantity"] = 0
        self.assertEqual(account, ACCOUNT)

    def test_reject_inline_values_personal_task_and_wrong_stock(self):
        for extra in ({"account": {}}, {"positions": []}, {"quantity": 0}, {"task_id": "other"},
                      {"scope": "portfolio"}, {"stocks": [SYMBOL, "模拟乙"]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                historical_position({"stocks": [SYMBOL], **extra}, ACCOUNT)


def rule(action):
    """同一日线下两张卡可以自行定价，触发价和成交限价各自生效。"""
    buy = action == "加仓"
    trigger = dict(operator="lte" if buy else "gte", price_cny="9.87" if buy else "10.80")
    order = dict(trigger=trigger, limit_price_cny="9.90" if buy else "10.75", quantity=100,
                 valid_from="2026-12-07T09:30:00+08:00", valid_until="2026-12-07T15:00:00+08:00")
    return dict(symbol=SYMBOL, action=action, reason="原材料成本可能波动。", order=order, source_numbers=[1])


def submission(*rules):
    analysis = dict(thesis="三季度需求仍待核实。", risk="价格波动。", counter_evidence="区间可能失效。")
    return ChatStrategySubmission(analysis=analysis, rules=list(rules)).to_submission()


def cards(*rules, market=MARKET, **changes):
    checked = {SYMBOL: {**ACCOUNT, **changes}}
    return orders.build_strategy_cards(submission(*rules), checked, market, 2,
                                       now=datetime.fromisoformat("2026-12-04T18:00:00+08:00"))


class StrategyContractTests(unittest.TestCase):
    def test_check_inputs_and_prices_once_per_card(self):
        with patch.object(orders, "missing_order_inputs", wraps=orders.missing_order_inputs) as inputs, \
                patch.object(orders, "validate_price_rule", wraps=orders.validate_price_rule) as prices:
            buy, sell = cards(rule("加仓"), rule("减仓"))
        self.assertEqual([call.args[1] for call in inputs.call_args_list], ["加仓", "减仓"])
        self.assertEqual([call.args[0].action for call in prices.call_args_list], ["加仓", "减仓"])
        self.assertEqual((buy["after_quantity"], sell["after_quantity"]), (400, 200))

        self.assertEqual(buy["order"]["trigger"]["price_cny"], "9.87")
        self.assertEqual(buy["order_amount_cny"], "990.00")
        self.assertEqual(sell["valuation"]["market_value_cny"], "2160.00")
        self.assertEqual(sell["valuation"]["assets_at_trigger_cny"], "4235.00")

    def test_custom_price_does_not_replace_market_or_direction_checks(self):
        buy = rule("加仓")
        with self.assertRaisesRegex(ValueError, "日线"):
            cards(buy, market={})
        buy["order"]["trigger"].update(operator="gte", reversal_pct="2")
        with self.assertRaisesRegex(ValueError, "反弹买入"):
            cards(buy)

    def test_watch_uses_the_requested_positive_price_without_an_order(self):
        watch = dict(symbol=SYMBOL, action="观察", reason="等待市场企稳。", source_numbers=[1],
                     watch_trigger=dict(operator="gte", price_cny="12.34"))
        result, = cards(watch)
        self.assertEqual(result["watch_trigger"], watch["watch_trigger"])
        self.assertIsNone(result["order"])
        watch["watch_trigger"]["price_cny"] = "0"
        with self.assertRaisesRegex(ValueError, "提醒价"):
            cards(watch)

    def test_unknown_sellable_and_insufficient_sellable_are_distinct(self):
        with self.assertRaises(OrderInputsMissing) as error:
            cards(rule("减仓"), sellable_quantity=None)
        self.assertEqual(error.exception.fields, ["sellable_quantity"])
        with self.assertRaisesRegex(ValueError, "超过可卖量"):
            cards(rule("减仓"), sellable_quantity=99)

    def test_buy_reserves_at_limit_price(self):
        buy = rule("加仓")
        buy["order"]["limit_price_cny"] = "10.01"
        with self.assertRaisesRegex(ValueError, "可用现金"):
            cards(buy)

    def test_source_number_must_match_this_stock(self):
        sell = rule("减仓")
        sell["source_numbers"] = [2]
        with self.assertRaisesRegex(ValueError, "source_numbers"):
            cards(sell)

    def test_paper_risk_budget_needs_data_but_does_not_set_order_prices(self):
        inputs = dict(account={**ACCOUNT, "book_cost_cny": "2700"}, buy_cap_cny="4000",
                      market_rows=[dict(close="10", high="10.10", low="9.90")] * 14)
        buy = rule("加仓")
        totals = orders.paper_allocation([buy], inputs)
        self.assertIsNone(totals["stop_cny"])
        inputs["planned_risk_cny"] = "20"
        with self.assertRaisesRegex(ValueError, "风险预算"):
            orders.paper_allocation([buy], inputs)
        inputs["market_rows"].append(dict(close="10", high="10.10", low="9.90"))
        self.assertEqual(orders.paper_allocation([buy], inputs)["incremental_risk_cny"], "20.00")
        self.assertEqual(buy["order"]["trigger"]["price_cny"], "9.87")
        inputs["planned_risk_cny"] = "19"
        with self.assertRaisesRegex(ValueError, "超过"):
            orders.paper_allocation([buy], inputs)

    def test_old_wiki_link_does_not_count_as_a_read(self):
        proposal = submission(rule("加仓"))
        with self.assertRaisesRegex(ValueError, "回读"):
            validate_strategy_wiki(proposal, [{"wiki_note_id": "sample"}], reads={})
