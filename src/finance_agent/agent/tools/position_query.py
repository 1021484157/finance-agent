"""个人账户与历史模拟共用只读查询契约。模拟决策只读取调用方给定的冻结快照。"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from finance_agent.domain.account_changes import POSITION_FIELDS


class AdvisorPositionQuery(BaseModel, extra="forbid", strict=True):
    """账户、持仓总览和指定证券核对是三个互斥的只读范围。"""

    purpose: Literal["lookup", "strategy", "buy_order", "sell_order"] = Field(default="lookup",
        description="仅个股。只查询用 lookup，制定策略用 strategy，明确要求买入或卖出委托用 buy_order 或 sell_order。续办沿用原目标。")
    scope: Literal["portfolio", "account"] | None = Field(default=None,
        description="portfolio 查全部持仓，account 查已存现金和总资产。单独使用，核对个股或待办时省略。")
    stocks: list[str] | None = Field(default=None, min_length=1, max_length=2,
        description="个股核对及补充任务的必填证券列表。续办用原任务的股票，不能与 portfolio 同传。")
    task_id: str | None = Field(default=None, min_length=1, max_length=80,
        description="仅续办时选当前待办列表中的 ID。新策略和调整已完成的卡片均省略。")

    @model_validator(mode="before")
    @classmethod
    def reject_inline_values(cls, data):
        """旧会话可能重放旧工具参数。拒绝覆盖账户，并给出新的写入入口。"""
        if isinstance(data, dict) and ({"account", "positions", *POSITION_FIELDS} & data.keys()):
            raise ValueError("查询只读个人账户，不能传 positions、account、总股数或可用现金。"
                             "持仓和资金用 prepare_account_changes，"
                             "用户确认保存后重查。")
        return data

    @model_validator(mode="after")
    def validate_scope(self):
        if self.scope == "account":
            if self.model_fields_set != {"scope"}:
                raise ValueError("查询已保存的资金只传 scope=account。核对个股时删掉 scope，使用 stocks。")
        elif self.scope == "portfolio":
            if self.model_fields_set != {"scope"}:
                raise ValueError("查询持仓总览只传 scope=portfolio。核对个股或补充待办时删掉 scope，"
                                 "填写 stocks，续办时保留原 task_id。")
        elif self.stocks is None:
            raise ValueError("核对个股请填写 stocks")
        return self


def historical_position(params, account):
    """按共享查询范围投影冻结账本，只有核对当前股票才返回策略核对凭据。"""
    try:
        query = AdvisorPositionQuery.model_validate(params)
    except ValueError:
        raise ValueError("只读模拟账户。核对个股传 stocks，可附 purpose。看总览只传 scope=portfolio 或 account。") from None
    if "task_id" in query.model_fields_set:
        raise ValueError("历史模拟不接受个人待办的 task_id，请仅核对当前模拟仓。")
    if query.scope == "account":
        funds = {key: account.get(key) for key in ("available_cash_cny", "account_value_cny")}
        return {"状态": "已读取模拟资金", "账户资金": funds}, False
    if query.scope == "portfolio":
        fields = ("symbol", "name", "quantity", "sellable_quantity", "average_cost_cny")
        rows = [{key: account.get(key) for key in fields}] if account["quantity"] > 0 else []
        return {"状态": "已读取模拟持仓总览", "持仓": rows}, False
    aliases = {account["symbol"], account["symbol"][3:], account["name"]}
    if not all(stock in aliases for stock in query.stocks):
        raise ValueError("只能核对当前模拟仓的股票")
    return {"状态": "已核对模拟账户", "持仓": [account.copy()], "缺项": []}, True
