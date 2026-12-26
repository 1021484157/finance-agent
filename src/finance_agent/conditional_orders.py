"""聊天和历史模拟共用的条件单语义。保留旧定价字段，买卖方向由动作唯一确定。"""

from decimal import Decimal
import re

BUY = {"买入", "加仓"}
SELL = {"卖出", "减仓"}
PERCENT_PATTERN = r"^[0-9]{1,2}(\.[0-9]{1,4})?$"


def order_type(action, trigger):
    """有反转幅度时价格是监控起点。禁止把错误方向或非法幅度当作普通触价。"""
    if action not in BUY | SELL or trigger["operator"] not in ("gte", "lte"):
        raise ValueError("条件单须指定买卖动作和价格方向")
    buy = action in BUY
    pct = trigger.get("reversal_pct")
    if pct is None:
        return "定价买入" if buy else "定价卖出"
    if not isinstance(pct, str) or not re.fullmatch(PERCENT_PATTERN, pct) or not 0 < Decimal(pct) < 100:
        raise ValueError("reversal_pct 需填大于 0、小于 100 的百分数文本，最多四位小数，2 表示 2%")
    if trigger["operator"] != ("lte" if buy else "gte"):
        raise ValueError("反弹买入仅用 lte 监控低价，回落卖出仅用 gte 监控高价。定价单省略 reversal_pct")
    return "反弹买入" if buy else "回落卖出"


def execution_text(action, order):
    """从已校验订单生成唯一的执行说明。触发只产生模拟限价委托，不承诺成交。"""
    def comparison(condition):
        op = "≥" if condition["operator"] == "gte" else "≤"
        return f"最新价 {op} {condition['price_cny']} 元"

    trigger = order["trigger"]
    kind = order_type(action, trigger)
    when = comparison(trigger)
    if pct := trigger.get("reversal_pct"):
        change = "最低价反弹" if action in BUY else "最高价回落"
        when += f"后，从监控以来的{change}至少 {pct}%"
    text = f"{kind} · 有效期内，{when}时，触发{action} {order['quantity']} 股，委托限价 {order['limit_price_cny']} 元。"
    if cancel := order.get("invalidate"):
        text += f"触发前若{comparison(cancel)}则失效。"
    return text
