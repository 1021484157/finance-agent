"""个人账户的增量草稿与确认。只处理快照，标的解析、授权和原子落盘由调用方负责。"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field


ACCOUNT_FIELDS = ("account_value_cny", "available_cash_cny")
_SHARES = ("quantity", "average_cost_cny", "sellable_quantity")
POSITION_FIELDS = (*_SHARES, *ACCOUNT_FIELDS)
_MONEY = r"^[0-9]{1,13}(?:\.[0-9]{1,4})?$"
_Stock = Annotated[str, Field(min_length=1, max_length=40)]
_Count = Annotated[int, Field(ge=0, le=100_000_000)]
_Cny = (Annotated[int, Field(ge=0, le=9_999_999_999_999)]
        | Annotated[float, Field(ge=0, le=9_999_999_999_999)]
        | Annotated[str, Field(pattern=_MONEY)])


class _Position(BaseModel, extra="forbid", strict=True):
    """提交本次明确提供的字段，未知时省略，不能用 null 清空。"""

    stock: _Stock = Field(description="确定的股票名称或代码")
    quantity: _Count = Field(default=None, description="总股数，0 表示空仓")
    sellable_quantity: _Count = Field(default=None, description="可卖股数，不能超过总股数")
    average_cost_cny: _Cny = Field(default=None, description="平均成本，人民币元/股，必须大于零")


class _Funds(BaseModel, extra="forbid", strict=True):
    account_value_cny: _Cny = Field(default=None, description="证券账户总资产，人民币元，必须大于零")
    available_cash_cny: _Cny = Field(default=None, description="可用现金，人民币元，允许为零")


class AccountChanges(BaseModel, extra="forbid", strict=True):
    """一次工具调用只描述本次变动。撤回只针对尚未确认的内容。"""

    positions: list[_Position] = Field(default_factory=list, description="逐股补充或更正，每只股票只列一次")
    account: _Funds = Field(default=None, description="只填写要更新的账户资金")
    remove_stocks: list[_Stock] = Field(default_factory=list, description="撤回这些股票的持仓草稿")
    remove_funds: list[Literal["account_value_cny", "available_cash_cny"]] = Field(
        default_factory=list, description="撤回所列资金字段的修改，恢复为已确认值")
    discard_all: bool = Field(default=False, description="撤回整张草稿，单独使用")


def _next_updated_at(previous):
    """同一条记录再次确认时，即使时钟回拨或数值不变，旧版本也必须失效。"""
    current = datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat(previous.get("updated_at"))
    except (TypeError, ValueError):
        return current.isoformat()
    if last.tzinfo is not None and last >= current:
        return (last.astimezone(timezone.utc) + timedelta(microseconds=1)).isoformat()
    return current.isoformat()


def _amount(field, value):
    if value in (None, ""):
        return None
    if not re.fullmatch(_MONEY, str(value)):
        raise ValueError("请填写有效的人民币金额")
    number = Decimal(str(value))
    if not number and field != "available_cash_cny":
        raise ValueError("成本和账户总资产必须大于零")
    return str(number)


def account_fields(payload):
    """只校验资金。两项均已知时才可核对可用现金上限。"""
    values = {field: _amount(field, payload.get(field)) for field in ACCOUNT_FIELDS}
    assets, cash = values["account_value_cny"], values["available_cash_cny"]
    if assets is not None and cash is not None and Decimal(cash) > Decimal(assets):
        raise ValueError("可用现金不能超过账户总资产")
    return values


def position_fields(payload):
    """保留持仓快照的原有字段和空仓规则，账户资金仍单独保存。"""
    quantity, sellable = payload.get("quantity"), payload.get("sellable_quantity")
    for count in (quantity, sellable if sellable is not None else 0):
        if type(count) is not int or not 0 <= count <= 100_000_000:
            raise ValueError("持仓股数和可卖股数应为非负整数")
    if sellable is not None and sellable > quantity:
        raise ValueError("可卖股数不能超过持仓股数")
    cost = _amount("average_cost_cny", payload.get("average_cost_cny"))
    return {"quantity": quantity, "average_cost_cny": cost if quantity else None,
            "sellable_quantity": sellable if quantity else 0, **account_fields(payload)}


def _identity(stock):
    """只接收解析器提供的单一证券身份，不把候选名录或其他数据带入草稿。"""
    if (not isinstance(stock, dict) or not isinstance(stock.get("symbol"), str)
            or not re.fullmatch(r"(sh|sz|bj)\.[0-9]{6}", stock["symbol"])
            or not isinstance(stock.get("name"), str) or not stock["name"].strip()):
        raise ValueError("请确认要更新的股票全名或代码")
    return {"symbol": stock["symbol"], "name": stock["name"]}


def _check_version(item, saved, label):
    if (not isinstance(item, dict) or "expected_updated_at" not in item
            or item["expected_updated_at"] != saved.get("updated_at")):
        raise ValueError(f"{label}已变更，请重新核对并确认")


def _position(stock, updates, previous):
    """只继承同一股数下的已确认成本和可卖量。本草稿明确补过的值优先。"""
    quantity = updates.get("quantity", previous.get("quantity"))
    if quantity is None:
        raise ValueError(f"本机没有{stock['name']}的总持仓股数，请补充总股数，空仓填 0")
    base = {key: previous.get(key) for key in _SHARES} if quantity == previous.get("quantity") else {}
    values = position_fields({**base, **updates})
    return {**stock, **{key: values[key] for key in _SHARES}, "changed_fields": list(updates),
            "expected_updated_at": previous.get("updated_at")}


def merge_changes(draft, params, snapshot, resolve):
    """增量合并为独立预览。可撤回过期项；保留项必须仍对应原确认版本。"""
    change = AccountChanges.model_validate(params)
    if change.discard_all:
        if change.model_fields_set != {"discard_all"}:
            raise ValueError("撤回整张草稿时请只传 discard_all")
        return None
    if not (change.positions or change.account or change.remove_stocks or change.remove_funds):
        raise ValueError("请提供需要修改或撤回的字段")
    draft = draft or {}
    rows = {row["symbol"]: row for row in draft.get("positions", [])}
    seen = set()

    def identify(text):
        stock = _identity(resolve(text))
        if stock["symbol"] in seen:
            raise ValueError("同一股票不能重复提交或同时修改和撤回")
        seen.add(stock["symbol"])
        return stock

    for text in change.remove_stocks:
        if not rows.pop(identify(text)["symbol"], None):
            raise ValueError("该股票没有待撤回的持仓草稿")
    for item in change.positions:
        stock = identify(item.stock)
        symbol = stock["symbol"]
        previous = snapshot["positions"].get(symbol, {})
        old = rows.get(symbol, {})
        stated = item.model_dump(exclude_unset=True, exclude={"stock"})
        if not stated:
            raise ValueError("请至少填写总股数、平均成本或可卖股数之一")
        if old:
            _check_version(old, previous, stock["name"] + "持仓")
        updates = {key: old[key] for key in old.get("changed_fields", [])}
        if stated.get("quantity") == 0:
            updates.clear()
        updates.update(stated)
        if updates.get("quantity", previous.get("quantity")) == 0 and "average_cost_cny" in updates:
            raise ValueError("空仓不能设置平均成本")
        rows[symbol] = _position(stock, updates, previous)
    for symbol, row in rows.items():
        _check_version(row, snapshot["positions"].get(symbol, {}), row["name"] + "持仓")

    prior = draft.get("account")
    funds = {field: prior[field] for field in draft.get("changed_funds", [])}
    stated = change.account.model_dump(exclude_unset=True) if change.account else {}
    if change.account and not stated:
        raise ValueError("请填写要更新的账户总资产或可用现金")
    for field in change.remove_funds:
        if field in stated or field not in funds:
            raise ValueError("只能撤回已有的资金修改，不能重复或同时提交该字段")
        del funds[field]
    funds.update(stated)
    account = None
    if funds:
        previous = snapshot["account"]
        if prior:
            _check_version(prior, previous, "账户资金")
        account = {**account_fields({**previous, **funds}), "expected_updated_at": previous.get("updated_at")}
    if not rows and not account:
        return None
    return {"positions": deepcopy(list(rows.values())), "account": account, "changed_funds": list(funds)}


def _selected(row, fields, allowed):
    """从服务端预览中取显式改动，避免将缺失值当成用户要求清空。"""
    if not isinstance(fields, list) or not fields or any(
            key not in allowed or row.get(key) in (None, "") for key in fields):
        raise ValueError("账户草稿的改动字段不完整，请重新核对")
    return {key: row[key] for key in fields}


def apply_changes(snapshot, draft):
    """在最新快照的副本上整批确认。任一条校验失败时不返回部分结果。"""
    if not isinstance(draft, dict) or not (draft.get("positions") or draft.get("account")):
        raise ValueError("没有待确认的账户草稿")
    result = deepcopy(snapshot)
    for row in draft.get("positions", []):
        stock = _identity(row)
        symbol = stock["symbol"]
        previous = result["positions"].get(symbol, {})
        _check_version(row, previous, stock["name"] + "持仓")
        updates = _selected(row, row.get("changed_fields"), _SHARES)
        values = _position(stock, updates, previous)
        if any(key not in row or values[key] != row[key] for key in _SHARES):
            raise ValueError("持仓草稿与待确认改动不一致")
        result["positions"][symbol] = {**stock, **{key: values[key] for key in _SHARES},
                                        "updated_at": _next_updated_at(previous)}
    account = draft.get("account")
    if account is not None or draft.get("changed_funds"):
        previous = snapshot["account"]
        _check_version(account, previous, "账户资金")
        updates = _selected(account, draft.get("changed_funds"), ACCOUNT_FIELDS)
        values = account_fields({**previous, **updates})
        if any(key not in account or values[key] != account[key] for key in ACCOUNT_FIELDS):
            raise ValueError("账户草稿与待确认改动不一致")
        result["account"] = {**values, "updated_at": _next_updated_at(previous)}
    return result
