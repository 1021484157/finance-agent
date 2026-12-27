"""校验证券代码格式。来源平台的编号转换由各适配器负责。"""
import re

SYMBOL_PATTERN = r'^(sh|sz|bj)\.\d{6}$'


def stock_code(symbol: str) -> str:
    """校验并取得六位股票代码。"""
    if not isinstance(symbol, str) or not re.fullmatch(SYMBOL_PATTERN, symbol):
        raise ValueError('Use an exchange-qualified six-digit stock code')
    return symbol.split('.')[1]
