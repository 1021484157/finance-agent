"""在没有账户及外部行情服务的环境中检查工具能否单独装配。"""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from finance_agent.agent.tools.calculate import CALCULATOR, CALCULATE_TOOL
from finance_agent.agent.tools.dispatch import ToolDispatcher
from finance_agent.agent.tools.market import MarketTools, STOCK_TOOL


class ToolIsolationTests(unittest.TestCase):
    def test_calculation_needs_no_market_or_turn_state(self):
        dispatcher = ToolDispatcher([CALCULATOR])
        self.assertEqual(dispatcher.select_tools(["calculate"]), [CALCULATE_TOOL])
        with self.assertRaises(ValueError):
            dispatcher.handler_for("calculate", set())
        handler = dispatcher.handler_for("calculate", {"calculate"})
        result, receipt = handler({"items": [{"left": "0.1", "op": "add", "right": "0.2"}]}, None)
        self.assertEqual(result["results"][0]["result"], "0.3")
        self.assertIsNone(receipt)

    def test_missing_market_does_not_break_other_tools(self):
        dispatcher = ToolDispatcher([MarketTools().market_tool(), CALCULATOR])
        names = ["lookup_stock_data", "calculate"]
        self.assertEqual(dispatcher.select_tools(names), [STOCK_TOOL, CALCULATE_TOOL])
        turn = SimpleNamespace(sources=[], recorder=None)
        lookup = dispatcher.handler_for("lookup_stock_data", names)
        data, receipt = lookup({"stocks": ["模拟甲"], "categories": ["quote", "prices"]}, turn)
        self.assertEqual(data["状态"], "unavailable")
        self.assertFalse(data["结果"])
        self.assertFalse(turn.sources)
        self.assertIsNone(receipt)
        calculate = dispatcher.handler_for("calculate", names)
        result, _ = calculate({"items": [{"left": "9", "op": "divide", "right": "2"}]}, turn)
        self.assertEqual(result["results"][0]["result"], "4.5")

    def test_only_application_can_provide_a_source(self):
        tools = MarketTools()
        lookup = tools.market_tool().handler
        tools.stock_data = Mock()
        turn = SimpleNamespace(sources=[], recorder=SimpleNamespace(directory=Path("sample")))
        request = {"stocks": ["模拟甲"], "categories": ["quote", "quote"]}
        for extra in ({"categories": ["filings"]}, {"raw_dir": "other"}, {"provider": "other"}):
            with self.assertRaises(ValueError):
                lookup({**request, **extra}, turn)
        tools.stock_data.lookup.assert_not_called()
        tools.stock_data.lookup.return_value = {"结果": [{"股票": "模拟甲", "quote": {"状态": "尚无报价"}}]}
        data, _ = lookup(request, turn)
        tools.stock_data.lookup.assert_called_once_with(["模拟甲"], ["quote"], turn.sources, Path("sample/raw"))
        self.assertEqual(data["结果"][0]["quote"]["状态"], "尚无报价")
