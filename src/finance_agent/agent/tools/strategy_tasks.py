"""把本轮预检和真实交付映射到会话待办。账户事实只来自持仓工具，绝不从待办反推。"""

from typing import Literal
from pydantic import BaseModel, Field, PositiveInt

from finance_agent.tasks import (LIVE_TASK_STATES, cancel_task, change_general, fill_numbers,
                                 general_line, put_task, resolve_target, task_numbers)


class AdvisorTaskInput(BaseModel, extra="forbid", strict=True):
    """模型只提交进度操作。缺少什么由策略预检决定。"""

    operation: Literal["create", "update", "complete", "cancel"]
    task_id: str | None = Field(default=None, min_length=1, max_length=100, description="已有任务用列表的 task_id，新建省略")
    kind: Literal["general", "strategy"] | None = Field(default=None, description="新建普通待办默认 general。策略缺项或绑定确认卡用 strategy")
    title: str | None = Field(default=None, max_length=160, description="普通待办的完整单行文本，有先后关系直接写明，不写金额或指令")
    item_id: PositiveInt | list[PositiveInt] | None = Field(default=None, description="策略 update 时指明已核实的前置编号，可一次传多个。只有一个待补项可省略")
    cancel_quote: str | None = Field(default=None, min_length=2, max_length=300, description="取消必须逐字引用本轮立即撤销的完整分句，含限定条件")


INPUT_LABELS = {"quantity": "持仓股数", "available_cash_cny": "可用现金", "sellable_quantity": "可卖股数"}


def matching_strategy_tasks(tasks, symbols, goal):
    """给出同组证券、方向相容的未交付候选。只提示冲突，不替用户选任务或激活暂缓项。"""
    return [item["session"] for item in tasks
            if item.get("kind") != "general" and item.get("status") in {"waiting_input", "waiting_confirmation", "ready", "running"}
            and {s["symbol"] for s in item.get("stocks", [])} == symbols
            and (not goal or item.get("order_goal") in (None, goal))]


def account_gap_message(fields, *, labels=None):
    """把工具核验过的缺项转成可以直接向用户提出的问题。"""
    answer = "在生成条件单前，请补充：" + "、".join(labels or [INPUT_LABELS[field] for field in fields]) + "。"
    if labels and fields.count("quantity") > 1:
        answer += "请按股票分别说明。如果只确认了一只空仓，请先告诉我空仓的是哪只，其他股票可暂留未知。"
    if "available_cash_cny" in fields:
        answer += "请提供券商显示的可用现金，确认保存到个人账户后再生成买入卡。"
    return answer


def pending_inputs(task):
    """返回仍阻塞主任务的补充项。"""
    return [child for child in task.get("prerequisites", []) if child["status"] == "waiting_input"]


def _item_label(task, child):
    """股票字段按代码定位，现金是账户级字段。"""
    name = next((s["name"] for s in task["stocks"] if s["symbol"] == child.get("symbol")), "")
    return name + INPUT_LABELS[child["field"]]


def _item_line(task, child):
    """待办只显示核验进度，具体数字从最新个人账户读取。"""
    mark = "x" if child["status"] == "completed" else " "
    return f"[{mark}] #{child['number']} {_item_label(task, child)}"


def task_list_lines(turn_data):
    """开场、回读、工具回执和压缩恢复共用同一份文本列表。"""
    tasks = turn_data["task_list"]
    submitted = (turn_data.get("task_submission") or {}).get("task_id")
    lines = []
    labels = {"waiting_input": "补充资料", "waiting_confirmation": "等待用户确认持仓或资金",
              "ready": "前置任务已完成，可继续原策略", "running": "生成并校验策略",
              "paused": "等待用户继续", "failed": "可重试策略"}
    for task in tasks:
        if task.get("kind") == "general":
            if task["status"] in {"pending", "completed"}:
                lines.append(general_line(task))
            continue
        if task["status"] not in labels:
            continue
        for child in sorted(task.get("prerequisites", []), key=lambda c: c["number"]):
            if child["status"] in {"completed", "waiting_input"}:
                lines.append(_item_line(task, child))
        stocks = "、".join(s["name"] for s in task["stocks"])
        goal = {"buy_order": "买入", "sell_order": "卖出"}.get(task.get("order_goal"), "交易")
        original = " ".join(task["question"][:160].splitlines())
        status = "策略已通过校验，交付时自动完成，无需再调用 complete" if task["session"] == submitted else labels[task["status"]]
        lines.append(f"[ ] #{task['number']} 生成{stocks}{goal}策略（{status}）"
                     f" task_id={task['session']} 历史请求「{original}」")
    if topics := turn_data.get("active_topics"):
        lines.extend(f"[ ] 专题 {topic['id']}（{topic['state']}）{' '.join(topic['question'].splitlines())}"
                     for topic in topics())
    return lines


def verified_waiting_items(task, receipt):
    """只找出同一主任务下本次已有回执的前置项，提供操作提示，绝不在这里勾选。"""
    if not task or task["session"] != receipt.get("task_id"):
        return []
    return [f"#{item['number']} {_item_label(task, item)}" for item in pending_inputs(task)
            if _has_receipt(item, receipt)]


def _has_receipt(item, receipt):
    """现金按账户核实，股数只认对应股票的明细。零值有效。"""
    if item["field"] == "available_cash_cny":
        return receipt.get("cash") is not None and item["field"] in receipt.get("verified", ())
    return receipt["known"].get(item.get("symbol"), {}).get(item["field"]) is not None


def _verified_input(task, pending, receipt, item_id):
    """核验本批次的一条前置项。只有一项待补时可省略编号。"""
    if not pending:
        raise ValueError("该策略任务没有等待补充的前置任务。")
    if item_id is None and len(pending) > 1:
        choices = "、".join(f"#{c['number']} {_item_label(task, c)}" for c in pending)
        raise ValueError(f"有多个前置项（{choices}），请传本次要完成的 item_id 或编号数组。")
    target = next((c for c in pending if item_id in (None, c["number"])), None)
    if not target:
        raise ValueError("item_id 不属于此任务的等待项，请核对编号，已完成的项不需重交。")
    if not _has_receipt(target, receipt):
        raise ValueError(f"尚未核验 #{target['number']} {_item_label(task, target)}。请先核对对应资料。")
    return target


def _staged_children(task, receipt, missing, completed, session):
    """依核验结果拆分缺项，并记录已经读到的持仓。未指定的等待项永远不自动完成。"""
    children = {(c["field"], c.get("symbol")): dict(c) for c in task.get("prerequisites", [])}
    known = receipt["known"]

    def new_item(field, symbol):
        """股票字段按证券区分。现金在一份策略中只有一项。"""
        identity = f"{task['session']}:{field}" + (f":{symbol}" if symbol else "")
        return {"id": identity, "field": field, **({"symbol": symbol} if symbol else {})}

    for field in missing:
        symbols = [None] if field == "available_cash_cny" else [
            s["symbol"] for s in task["stocks"] if known.get(s["symbol"], {}).get(field) is None]
        for symbol in symbols:
            key = (field, symbol)
            entry = children.get(key, new_item(field, symbol))
            entry.pop("completed_session", None)
            children[key] = {**entry, "status": "waiting_input"}
    # 现金和股数可能以任一顺序提供。只补进实际已知事实，不把已存在的待补项自动勾掉。
    facts = []
    for symbol, values in known.items():
        if values.get("quantity") is not None:
            facts.append(("quantity", symbol))
            if values["quantity"] > 0 and values.get("sellable_quantity") is not None:
                facts.append(("sellable_quantity", symbol))
    if receipt.get("cash") is not None:
        facts.append(("available_cash_cny", None))
    for field, symbol in facts:
        item = children.setdefault((field, symbol), new_item(field, symbol))
        if item.get("status") in {None, "superseded"}:
            item.update(status="completed", completed_session=session)
    for child in children.values():
        if child["id"] in completed:
            child.update(status="completed", completed_session=session)
        if child["status"] == "completed" and not _has_receipt(child, receipt):
            # 账户变更导致原值失效时，旧状态不能冒充新核验。
            child.pop("completed_session", None)
            child["status"] = "superseded"
    return list(children.values())


def _bind_confirmation(request, turn, task, session, question):
    """持仓或资金草稿只能关联相同标的的策略。确认前不算完成。"""
    proposals = turn["account_draft"]["positions"]
    check = turn.get("position_check") or {}
    if request.item_id is not None or turn.get("confirmation_task") or turn.get("confirmed_task"):
        raise ValueError("请先确认卡片，不能同时更新前置项或重复绑定。")
    # 同一张卡可能保留了前几轮的其他股票。优先使用本次策略核对的标的。
    symbols = {row["symbol"] for row in proposals}
    if check.get("strategy"):
        if check["task_id"] != request.task_id:
            raise ValueError("持仓核对与绑定须使用同一个主任务 ID。")
        stocks = check["stocks"]
    elif task:
        stocks = task["stocks"]
    elif len(proposals) == 1 and turn.get("draft_position_input"):
        stocks = [{k: proposals[0][k] for k in ("symbol", "name")}]
    else:
        raise ValueError("请先用 get_advisor_position 核对策略标的，续办两处带同一 task_id。")
    bind_position = {s["symbol"] for s in stocks} <= symbols
    if not bind_position and not (check.get("strategy") and turn["account_draft"].get("account")):
        raise ValueError("请核对草稿与策略标的，绑定资金前先核对持仓。")
    if not task and matching_strategy_tasks(turn["task_list"], {s["symbol"] for s in stocks}, turn.get("order_goal")):
        raise ValueError("有相同标的的策略待办，请带原 task_id 核对并绑定。")
    if task and {s["symbol"] for s in task["stocks"]} != {s["symbol"] for s in stocks}:
        raise ValueError("请核对待办标的及等待确认状态。")
    changed = {**(task or {"session": session, "question": question, "stocks": stocks, "kind": "position_strategy"}),
               "status": "waiting_confirmation", "confirmation_kind": "position" if bind_position else "account",
               "last_session": session}
    if turn.get("order_goal") and check.get("stocks") == stocks and check.get("task_id") == request.task_id:
        changed["order_goal"] = turn["order_goal"]
    return changed


def _sync_inputs(request, turn, task, session, question):
    """按持仓工具的预检结果同步策略缺口。只勾选本次点名且逐项核验成功的资料。"""
    receipt = turn.get("position_check")
    if not receipt and task and pending_inputs(task):
        raise ValueError("待办仍在等待资料，未作变更。请先用持仓工具核对并带同一个主任务 ID。")
    if not receipt or receipt["task_id"] != request.task_id or not receipt.get("strategy"):
        raise ValueError("请先用持仓工具核对策略，并在两个工具中使用同一个主任务 ID。")
    if not isinstance(receipt.get("known"), dict):
        raise ValueError("持仓回执缺少逐股核对明细，请重新调用 get_advisor_position。")
    if task and (task["status"] == "waiting_confirmation" or
                 {s["symbol"] for s in task["stocks"]} != {s["symbol"] for s in receipt["stocks"]}):
        raise ValueError("该主任务已结束、待确认或标的与核对结果不一致。")
    missing = receipt.get("required", [])
    if set(missing) - receipt["missing"]:
        raise ValueError("预检与持仓明细不一致，请重新核对。")
    if task is None:
        if not missing or request.item_id is not None:
            raise ValueError("没有需要登记的策略缺项，满足条件请直接提交策略。")
        task = {"session": session, "question": question, "stocks": receipt["stocks"], "kind": "position_strategy"}
    completed = {}
    pending = pending_inputs(task)
    ready = verified_waiting_items(task, receipt)
    if request.item_id is not None or ready or (pending and not missing):
        ids = request.item_id if isinstance(request.item_id, list) else [request.item_id]
        if not ids or len(set(ids)) != len(ids):
            raise ValueError("item_id 编号数组不能为空或含重复项。")
        numbers = task_numbers(turn.get("task_question", "")) - {task["number"]}
        named = {s["symbol"] for s in turn.get("task_target_stocks", [])}
        for number in ids:
            item = _verified_input(task, pending, receipt, number)
            if numbers and item["number"] not in numbers:
                raise ValueError("item_id 与用户明确指出的补充项编号不一致。")
            if not numbers and named and item.get("symbol") and item["symbol"] not in named:
                raise ValueError("待补项与当前标的不一致，请核对编号。")
            completed[item["id"]] = item["number"]
    children = _staged_children(task, receipt, missing, completed, session)
    changed = {**task, "prerequisites": children, "last_session": session}
    if goal := turn.get("order_goal"):
        changed["order_goal"] = goal
    changed["status"] = "waiting_input" if pending_inputs(changed) else "ready"
    return changed, completed


def _progress(changed, completed, turn):
    """提示还缺哪些资料，前置完成不能代替交付。"""
    pending = pending_inputs(changed)
    result = {"状态": "等待用户补充资料" if pending else "前置任务已完成，可继续原策略", "仍待补充": bool(pending)}
    if completed:
        result["变更"] = "任务 " + "、".join(f"#{n}" for n in completed.values()) + " 已完成。"
    if pending:
        result["主任务"] = "等待用户补充。现在只作阶段说明并追问缺项，不提交观察卡或委托，补齐后继续原任务。"
        labels = [_item_label(changed, c) for c in pending] if len(changed["stocks"]) > 1 else None
        turn["order_missing"] = account_gap_message([c["field"] for c in pending], labels=labels)
    else:
        turn.pop("order_missing", None)
        result["主任务"] = "沿用原任务 ID 调用 submit_strategy，实际交付后才完成。"
        unpriced = [s["symbol"] for s in changed["stocks"] if not turn.get("market", {}).get(s["symbol"])]
        if unpriced:
            result["本轮尚无定价依据"] = {"标的": unpriced, "提示": "带价格的策略先用 lookup_stock_data 取本轮 prices。"}
    return result


def stage_task_inputs(params, turn, session, question):
    """只接收模型明确提交的操作。校验通过才一次替换本轮快照，聊天事务负责持久化。"""
    request = AdvisorTaskInput.model_validate(params)
    tasks = turn["task_list"]
    task = resolve_target(tasks, request, turn.get("task_question") or question)
    op = request.operation
    general = task.get("kind") == "general" if task else request.kind != "strategy"
    if request.kind and (request.kind == "general") != general:
        raise ValueError("不能更换任务类型。")
    if op != "cancel" and request.cancel_quote is not None:
        raise ValueError("只有 cancel 可传撤销原话。")
    if (not general or op in {"cancel", "complete"}) and request.title is not None:
        raise ValueError("任务文本只用于普通待办的新建与修改。")
    if request.item_id is not None and (general or op != "update"):
        raise ValueError("前置编号仅用于更新已有策略。")
    if not general and turn.get("task_submission"):
        raise ValueError("策略已提交，请勿同时变更策略任务。")
    if op == "cancel":
        if not general and not task_numbers(question):
            # 只在没有明确编号时排除与原话明确标的相冲突的请求，不用金额子串猜证券。
            named = {s["symbol"] for s in turn.get("task_target_stocks", [])}
            if named and named.isdisjoint(s["symbol"] for s in task["stocks"]):
                raise ValueError("撤销对象与待办标的不一致，请指明主任务编号。")
            if not named and any(t["session"] != task["session"] and t.get("kind") != "general"
                                 and t["status"] in LIVE_TASK_STATES and t.get("order_goal") == task.get("order_goal")
                                 for t in tasks):
                raise ValueError("有同类策略未区分，请明确撤销的主任务编号。")
        if not general and (turn.get("confirmation_task") or turn.get("order_missing") or turn.get("confirmed_task")):
            raise ValueError("本轮已关联确认或等待项，请先核对待办。")
        changed = cancel_task(task, session)
        result = {"状态": "已取消"}
        turn["cancelled_task_id"] = task["session"]
        if turn.get("continuing_task_id") == task["session"]:
            for key in ("position_check", "continuing_task_id", "strategy_check"):
                turn.pop(key, None)
    elif general:
        changed = change_general(tasks, task, request, session)
        result = {"状态": {"create": "已创建", "update": "已更新", "complete": "已完成"}[op]}
    else:
        if op == "complete":
            raise ValueError("策略只能由 submit_strategy 实际交付，更新前置用 update。")
        if not task and any(t["session"] == session for t in tasks):
            raise ValueError("本轮已有策略任务，请带原 task_id。")
        if task and task["status"] == "running" and not turn.get("confirmed_task"):
            raise ValueError("该策略正在执行，不能重新绑定。")
        if turn.get("account_draft_changed") and turn.get("account_draft"):
            changed = _bind_confirmation(request, turn, task, session, question)
            result = {"状态": "等待用户确认账户草稿"}
        else:
            changed, completed = _sync_inputs(request, turn, task, session, question)
            if task and {**task, "last_session": session} == changed and not turn.get("task_snapshot_changed"):
                turn["waiting_unchanged"] = True
                return {"状态": "缺项与核对值均未变化，原待办已保留", "任务ID": task["session"],
                        "仍待补充": bool(pending_inputs(task)), "当前任务列表": task_list_lines(turn)}
            result = _progress(changed, completed, turn)
        fill_numbers(tasks, changed=changed)
        if changed["status"] == "waiting_confirmation":
            turn["confirmation_task"] = changed
    updated = put_task(tasks, changed)
    turn.update(task_snapshot_changed=True, task_list=updated)
    return {**result, "任务ID": changed["session"], "当前任务列表": task_list_lines(turn)}


def update_tasks(tasks, reply, session, *, confirmed=None, cancelled_id=None):
    """只推进显式提交、用户取消或用户确认所指向的业务任务。"""
    tasks = reply.get("task_snapshot", tasks)
    task_id = cancelled_id or reply.get("submitted_task_id")
    if task_id:
        current = next((t for t in tasks if t["session"] == task_id and t["status"] in LIVE_TASK_STATES), None)
        if current and cancelled_id:
            return put_task(tasks, cancel_task(current, session))
        if current and current.get("kind") != "general" and reply.get("position_cards") and not pending_inputs(current):
            return put_task(tasks, {**current, "status": "completed", "last_session": session})
    if confirmed and confirmed.get("kind") != "general":
        current = next((task for task in tasks if task["session"] == confirmed["session"]), confirmed)
        status = ("waiting_input" if reply.get("account_waiting") else "completed" if reply.get("position_cards") and task_id == confirmed["session"] else
                  "paused" if reply.get("strategy_interrupted") else "failed")
        if pending_inputs(current):
            status = "waiting_input"
        return put_task(tasks, {**current, "kind": "position_strategy", "status": status, "last_session": session})
    if pending := reply.get("position_task"):
        pending = next((task for task in tasks if task["session"] == pending["session"]), pending)
        if pending.get("kind") == "general":
            return tasks
        has_preview = reply.get("account_draft")
        if pending_inputs(pending) and not has_preview:
            return tasks
        status = ("waiting_confirmation" if has_preview else
                  "paused" if reply.get("strategy_interrupted") else "waiting_input")
        return put_task(tasks, {**pending, "kind": "position_strategy", "status": status, "last_session": session})
    return tasks
