"""统一账户草稿工具契约。模型仅提交增量，版本与最终保存权留在应用侧。"""

from finance_agent.domain.account_changes import AccountChanges, merge_changes
from finance_agent.agent.tools.order_schema import advisor_tool_schema


ACCOUNT_CHANGES_TOOL = {
    "name": "prepare_account_changes",
    "description": (
        "用途：维护本会话唯一的账户确认卡。补充、更正、撤回均调用此工具。\n"
        "适用：用户提供本人持仓或资金、修改待确认数值，或要求去掉草稿中的项目。\n"
        "数据与影响：仅合并本次明确变更。positions 可一次列多只股票，account 金额为人民币元。"
        "未提项目自动保留，不要重抄。删除某只持仓用 remove_stocks，删除资金字段用 remove_funds，"
        "明确要放弃全部变更才用 discard_all。合并草稿中按用户提到的类别撤回：只提持仓时用 remove_stocks 并保留资金，只提资金时反之。若整卡与单项意图有歧义，先澄清。\n"
        "返回：最新待确认内容、已撤回状态或错误。仅成功回执代表草稿已变更。\n"
        "边界：撤回不删除已保存记录，数量 0 表示空仓。禁止代替用户确认。"
        "假设、疑问、禁止保存、仅查询不修改。范围不明确时先问。"
    ),
    "input_schema": advisor_tool_schema(AccountChanges),
}


def draft_context(draft):
    """只展示草稿涉及的持仓和变动的资金，不将内部版本号交给模型。"""
    if not draft:
        return {}
    return {
        "positions": [{k: v for k, v in row.items() if k not in ("expected_updated_at", "changed_fields")
                       and v is not None} for row in draft["positions"]],
        "account": {key: draft["account"][key] for key in draft["changed_funds"]},
    }


def edit_draft(draft, params, snapshot, resolve):
    """返回合并后的草稿和工具回执。校验失败时由调用方保留上次草稿。"""
    if params.get("discard_all") and not draft:
        raise ValueError("本会话没有待撤回的账户草稿。")
    current = merge_changes(draft, params, snapshot, resolve)
    if not current:
        return None, {"状态": "草稿已全部撤回，已保存账户未变"}
    return current, {"状态": "账户草稿待用户确认，尚未保存", "当前草稿": draft_context(current)}
