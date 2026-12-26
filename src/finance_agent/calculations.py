"""共享的确定性价格参考和十进制运算。仅处理已提供的数值，不联网或写盘。"""

from decimal import Decimal, localcontext
import re


# 50 位有效数字的除法回执可作为下一步输入。仅限无副作用的计算器，不改变账户或委托精度。
DECIMAL_PATTERN = r"^-?\d{1,16}(\.\d{1,64})?$"
BASIC_OPS = ("add", "subtract", "multiply", "divide", "percent")
# 保留原有通用运算。对话还可直接使用同口径现金流与原文中的百分数，避免模型先心算倍数。
CHAT_OPS = (*BASIC_OPS, "period_cash_flow", "prior_from_growth", "ratio_growth")
MAX_EXPRESSIONS = 12


def _check_expression(item):
    """仅检查算式结构，供授权前与实际执行共用。"""
    if not isinstance(item, dict) or set(item) != {"op", "left", "right"}:
        raise ValueError("每个算式只传 left、op、right")
    op = item["op"]
    if op not in CHAT_OPS:
        raise ValueError("op 须为 " + "、".join(CHAT_OPS))
    for key in ("left", "right"):
        if not isinstance(item[key], str) or not re.fullmatch(DECIMAL_PATTERN, item[key]):
            raise ValueError(f"{key} 须为十进制字符串，整数最多 16 位、小数最多 64 位，不带单位、百分号或千分位")


def _growth(item, left, right):
    """只处理普通正基期增速。原始百分数直接入参，回显倍数，便于逐步复核。"""
    factor = 1 + right / 100
    if item["op"] == "prior_from_growth":
        if not factor:
            raise ValueError("降幅为 100% 时无法唯一反推基期，请核对基期原值")
        base = left / factor
        if base <= 0:
            raise ValueError("无法反推出正基期。基期为零或负数时请核对原值和披露公式")
        return base, {"本期相对基期倍数": f"{factor:f}", "结果口径": "基期值估算，与本期同单位"}
    if factor <= 0:
        raise ValueError("比率分母的本期值必须为正，请核对两期分母")
    numerator = 1 + left / 100
    change = (left - right) / factor
    return change, {"分子倍数": f"{numerator:f}", "分母倍数": f"{factor:f}",
                    "结果口径": "比率相对增速（%），非百分点差",
                    "比率方向": "上升" if change > 0 else "下降" if change < 0 else "持平"}


def _arithmetic(item):
    """只对已经核对结构的输入运算。除零等计算错误按实际执行留痕。"""
    op = item["op"]
    left, right = Decimal(item["left"]), Decimal(item["right"])
    if op in ("divide", "percent") and not right:
        raise ZeroDivisionError("除数为零")
    operation = "subtract" if op == "period_cash_flow" else op
    detail = {}
    with localcontext() as ctx:
        ctx.prec = 50
        if op in ("prior_from_growth", "ratio_growth"):
            value, detail = _growth(item, left, right)
        else:
            value = {"add": lambda: left + right, "subtract": lambda: left - right,
                     "multiply": lambda: left * right, "divide": lambda: left / right,
                     "percent": lambda: left * 100 / right}[operation]()
    result = {**item, **detail, "result": format(value, "f"), "结果符号": "正" if value > 0 else "负" if value < 0 else "零"}
    if op == "period_cash_flow":
        # 金额方向只对模型明确选定的同口径现金流成立，不能给任意两数之差贴上流入或流出标签。
        result["单期净额"] = f"({left:f}) − ({right:f}) = {value:f}"
        result["现金流方向"] = ("净流入" if value > 0 else "净流出" if value < 0 else "净额为零")
    return result


def validate_calculation_batch(params):
    """先核验整批字段，防止 MCP 拒绝的参数先占用工具执行名额。不计算、不发回执。"""
    items = params.get("items") if isinstance(params, dict) else None
    if (not isinstance(items, list) or set(params) != {"items"}
            or not 1 <= len(items) <= MAX_EXPRESSIONS):
        raise ValueError(f"只传 items，内含 1 到 {MAX_EXPRESSIONS} 条算式。")
    for index, item in enumerate(items):
        try:
            _check_expression(item)
        except ValueError as exc:
            raise ValueError(f"items[{index}] {exc}。本批未返回结果。请修正该字段后重交整批。") from exc
    return items


def calculate_batch(params):
    """聊天按指定口径计算。任一项有误时不交付半批结果。"""
    results = []
    for index, item in enumerate(validate_calculation_batch(params)):
        try:
            results.append(_arithmetic(item))
        except (ValueError, ZeroDivisionError) as exc:
            remedy = ("零基数的比例无定义，请去掉该项再提交其他算式。" if isinstance(exc, ZeroDivisionError)
                      else "请修正该字段后重交整批。")
            raise ValueError(f"items[{index}] {exc}。本批未返回结果。{remedy}") from exc
    return results


def check_number_order(text, *, explicit_only=False):
    """只核对明示的起止价涨跌幅及数字比较，不跨句配对，不推算省略的数。"""
    # 必须是同一表达式中的两个正价。按作者展示的小数位允许末位舍入误差。
    for m in re.finditer(r"([涨跌])(?:幅)?\s*(?:为|约为|约|达)?\s*(\d+(?:\.\d+)?)\s*[%％]\s*"
                         r"[（(]\s*(\d+(?:\.\d+)?)\s*元?\s*(?:→|->)\s*(\d+(?:\.\d+)?)\s*元?\s*(?=[）),，])", text):
        side, pct, start, end = m.groups()
        x, y, stated = Decimal(start), Decimal(end), Decimal(pct)
        if x <= 0 or y <= 0:
            continue
        actual = (y - x) * 100 / x
        tolerance = Decimal("0.5").scaleb(stated.as_tuple().exponent)
        if abs(actual - (stated if side == "涨" else -stated)) > tolerance:
            raise ValueError(f"涨跌幅与起止价不符：{start}→{end} 的变动为 {actual:+.2f}%，请核对方向和幅度。")
    # 先取完整的数值再检查后缀，防止把日期、均线周期或百分数截成半个金额。
    for m in re.finditer(r"(?<![\d.,/年月-])(\d+(?:\.\d+)?)\s*(元|股)?\s*(?:已|仍|已然)?"
                         r"(高于|低于|大于|小于|等于|超过|不低于|不高于|[<>≤≥])\s*"
                         r"(?:触发价|条件价|观察线|止损价|收盘价)?\s*(\d+(?:\.\d+)?)\s*(元|股)?", text):
        left, lu, op, right, ru = m.groups()
        if explicit_only:
            if op not in ("<", ">", "≤", "≥"):
                continue
            # 只比较独立的数字。不能截取“单价 × 股数 > 现金”的股数来与现金比较。
            if (re.search(r"[+*/×÷−－–—\-]\s*$", text[:m.start()])
                    or re.match(r"\s*[+*/×÷−－–—\-]", text[m.end():])):
                continue
            if (text[:m.start()].endswith(",") or re.match(r",\d", text[m.end():])):
                continue
        if (lu and ru and lu != ru) or re.match(r"[-/.,]\d|[%％万亿千年月日天周倍期线]", text[m.end():]):
            continue
        x, y = Decimal(left), Decimal(right)
        valid = (x < y if op in ("低于","小于","<") else
                 x > y if op in ("高于","大于","超过",">") else
                 x >= y if op in ("不低于","≥") else x <= y if op in ("不高于","≤") else x == y)
        if not valid:
            label = "策略总述" if explicit_only else "复盘"
            raise ValueError(f"{label}数字比较错误：{m[0]}，请按实际数值核对方向")
