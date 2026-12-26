"""按工具契约检查查询。行情由应用提供，注册和查询参数都不包含具体适配器。"""

from finance_agent.agent.tools.mcp import AgentTool


def build_stock_spec(categories, description):
    """同一组类别同时用于 SDK 声明和执行时校验。"""
    return {
        "name": "lookup_stock_data",
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {
                "stocks": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 40},
                           "minItems": 1, "maxItems": 2},
                "categories": {"type": "array", "description": "只选回答当前问题所需的资料类别。",
                               "items": {"type": "string", "enum": list(categories)},
                               "minItems": 1, "maxItems": len(categories)},
            },
            "required": ["stocks", "categories"],
            "additionalProperties": False,
        },
    }


STOCK_TOOL = build_stock_spec(("quote", "prices"), (
    "用途：按股票名称或代码查询报价和日线。\n"
    "适用：核对最多两只股票的现价或已收盘走势。\n"
    "数据与影响：只使用应用配置的行情源。是否联网取决于数据源。\n"
    "返回：股票身份、行情时间、价格和来源，或明确的缺项。\n"
    "边界：未配置时返回不可用。日线收盘价不能当作实时成交价。"
))


class MarketTools:
    """应用通过 stock_data 注入查询服务，工具不自行选择备用来源。"""

    stock_data = None
    stock_spec = STOCK_TOOL

    def market_tool(self):
        """注册只绑定契约和处理函数，首次查询时才需要数据源。"""
        return AgentTool(self.stock_spec, self.handle_stock)

    def handle_stock(self, params, turn):
        """调用已配置的查询服务，未配置时不登记来源。"""
        return self.lookup_stock(params, turn.sources, turn.recorder), None

    def lookup_stock(self, params, sources, recorder):
        """工具参数只能选股票和本工具开放的类别，不能传目录、密钥或服务地址。"""
        allowed = self.stock_spec["input_schema"]["properties"]["categories"]["items"]["enum"]
        if not isinstance(params, dict) or set(params) != {"stocks", "categories"}:
            raise ValueError("查询必须包含 stocks 和 categories")
        stocks, categories = params["stocks"], params["categories"]
        if (not isinstance(stocks, list) or not 1 <= len(stocks) <= 2
                or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 40 for value in stocks)):
            raise ValueError("stocks 必须包含一到两只股票的名称或代码")
        if (not isinstance(categories, list) or not 1 <= len(categories) <= len(allowed)
                or any(value not in allowed for value in categories)):
            raise ValueError("categories 必须从 " + "、".join(allowed) + " 中选择")
        if self.stock_data is None:
            return {"状态": "unavailable", "提示": "未配置行情数据源。", "结果": []}
        return self._read_stock_data(stocks, list(dict.fromkeys(categories)), sources, recorder)

    def _read_stock_data(self, stocks, categories, sources, recorder):
        return self.stock_data.lookup(stocks, categories, sources, recorder.directory / "raw")
