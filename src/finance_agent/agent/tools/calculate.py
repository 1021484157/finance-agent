"""本地计算工具。契约与执行一起注册，数值规则由 calculations 统一校验。"""

from finance_agent.agent.tools.mcp import AgentTool
from finance_agent.agent.tools.schema import workspace_tool
from finance_agent.calculations import CHAT_OPS, DECIMAL_PATTERN, MAX_EXPRESSIONS, calculate_batch


_DECIMAL = {"type": "string", "pattern": DECIMAL_PATTERN,
            "description": "带符号十进制原值，最多16位整数和64位小数，不含千分位、单位和百分号。"}
CALCULATE_TOOL = workspace_tool(
    "calculate", "精确计算金额、差额、比例和变化量",
    "比较、换算或复核算式时使用。正基期反推用 prior_from_growth，比率的相对增速用 ratio_growth。直接传原文百分数，不要先心算倍数。独立算式可合并",
    "本地十进制运算，不读写账户、不联网", "逐式回显输入、result 和符号。subtract 为左减右，正值表示左侧较大。percent 已按百分数表示",
    "仅核算输入值，调用前自行核对主体、期间、单位及可比性。策略卡已计算的委托金额和仓位直接沿用。策略任务中剩余名额紧张时不追加运算。"
    "除数为零时比例无定义，单项无效则整批重交。",
    {"items": {"type": "array", "minItems": 1, "maxItems": MAX_EXPRESSIONS,
               "items": {"type": "object", "additionalProperties": False, "required": ["left", "op", "right"],
                         "properties": {"left": _DECIMAL, "right": _DECIMAL,
                                        "op": {"type": "string", "enum": list(CHAT_OPS),
                                               "description": "left 对 right 运算。percent = left ÷ right × 100。"
                                                   "period_cash_flow 用同口径的后期累计净额减前期累计净额，回传带符号算式和流向。"
                                                   "prior_from_growth：left 本期值，right 增速（增长 20% 填 20，下降 5% 填 -5），返回基期值与倍数。"
                                                   "ratio_growth：left 分子增速、right 分母增速，均填百分数，返回比率相对增速（%）与方向。"
                                                   "两种增速运算均要求正基期。比较更正前后两个结果用 subtract。"}}}}},
)


def handle_calculate(params, turn):
    """整批校验通过后才返回结果，不读账户或网络。"""
    return {"results": calculate_batch(params)}, None


CALCULATOR = AgentTool(CALCULATE_TOOL, handle_calculate)
