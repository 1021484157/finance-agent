"""从已核实持仓与结构化条件单生成卡片。聊天逐张独立测算，模拟仓另做组合预占。"""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from finance_agent.conditional_orders import execution_text, order_type
from finance_agent.agent.tools.order_schema import BEIJING, OrderInputsMissing, PaperRepairError, ZERO_ACTIONS
from finance_agent.agent.tools.order_checks import _check_strategy_text, strategy_text_errors


def _position_projection(position, action, price, change, *, limit_price, basis_price):
    """按限价核对现金。估值参考定价单的触发价或动态单的监控价，未知分母时不猜占比。"""
    if action in {"买入", "加仓"}:
        cash = position.get("available_cash_cny")
        if cash is None or not position["symbol"].split(".")[1].startswith(
                ("000", "001", "002", "003", "600", "601", "603", "605")):
            raise ValueError("买入股数需要可用现金及已支持市场的百股整手约束")
        if change % 100:
            raise ValueError(f"order.quantity 收到 {change} 股，买入或加仓须使用 100 股整数倍，并重新核对金额与可用现金。")
        if limit_price * change > Decimal(cash):
            raise ValueError("买入金额超过已确认的可用现金")
        after = position["quantity"] + change
    else:
        sellable = position.get("sellable_quantity")
        if sellable is None:
            raise ValueError("可卖量未知，请先核对可卖股数。")
        if change > sellable:
            raise ValueError(f"order.quantity 收到 {change} 股，超过可卖量 {sellable} 股。")
        if change != position["quantity"] and change % 100:
            raise ValueError(f"order.quantity 收到 {change} 股，当前持仓 {position['quantity']} 股、可卖量 {sellable} 股。"
                             "部分卖出须为 100 股整数倍，仅全部卖出且可卖量足够时允许零股。")
        after = position["quantity"] - change
    value = after * price
    projection = {"market_value_cny": f"{value:.2f}", "assets_at_trigger_cny": None,
                  "before_quantity": position["quantity"]}
    if after == 0:
        return after, "0.00", projection
    assets = position.get("account_value_cny")
    if assets is None:
        return after, None, projection
    assets_at_trigger = (Decimal(assets) + position["quantity"] * (price - Decimal(basis_price))
                         + (after - position["quantity"]) * (price - limit_price))
    if assets_at_trigger <= 0 or value > assets_at_trigger:
        raise ValueError("账户总资产与持仓变化不一致")
    projection["assets_at_trigger_cny"] = f"{assets_at_trigger:.2f}"
    weight = (value / assets_at_trigger * 100).quantize(Decimal("0.01"))
    return after, str(weight), projection


def missing_order_inputs(position, action):
    """只按策略动作判断哪些未知账户字段会阻塞该规则。"""
    if action in ZERO_ACTIONS:
        return []
    field = "available_cash_cny" if action in {"买入", "加仓"} else "sellable_quantity"
    return [field] if position.get(field) is None else []


def recorded_market_value(positions, market):
    """按本轮基准价估算已记录持仓市值，任一非空仓缺报价则保留未知。"""
    market_value = Decimal(0)
    for symbol, position in positions.items():
        if position["quantity"] == 0:
            continue
        price = market.get(symbol, {}).get("basis_price")
        if price is None or Decimal(price) <= 0:
            return None
        market_value += Decimal(price) * position["quantity"]
    return market_value


def build_strategy_cards(submission, checked, market, source_count, *, now=None, portfolio=None):
    """普通对话按单卡情景测算，展示前检查文字。"""
    cards = _calculate_cards(submission, checked, market, source_count, now=now, portfolio=portfolio, chat=True)
    issues = list(strategy_text_errors(submission))
    if issues:
        raise ValueError(" ".join(map(str, issues)))
    return cards


def build_paper_strategy(submission, inputs, sources, *, prices_read):
    """模拟仓先核整组额度，再核文字。超卖或超额时，不能授予只改文字的局部修订。"""
    symbol = inputs["symbol"]
    market = {}
    if prices_read and (rows := inputs.get("market_rows")) and inputs.get("sources"):
        daily = inputs["sources"][0]
        if daily in sources:
            market[symbol] = {"source": sources.index(daily) + 1, "basis_price": rows[-1]["close"]}
    cards = _calculate_cards(submission, {symbol: inputs["account"]}, market, len(sources),
                             now=datetime.fromisoformat(inputs["cutoff"]))
    checks = paper_checks(submission, cards, inputs)
    if issue := next(strategy_text_errors(submission), None):
        raise issue
    return cards, checks


def validate_price_rule(rule, number):
    """校验条件单语义。触发价、监控价和提醒价均由提交方指定。"""
    if rule.watch_trigger:
        if rule.action != "观察":
            raise PaperRepairError(f"第{number}张为{rule.action}，请删除本卡 watch_trigger。仅观察卡可设价格提醒。",
                                   card=number, field="watch_trigger")
        if Decimal(rule.watch_trigger.price_cny) <= 0:
            raise PaperRepairError(f"第{number}张 watch_trigger 提醒价必须大于零。", card=number, field="watch_trigger")
    if rule.action in ZERO_ACTIONS:
        if rule.order is not None:
            raise ValueError("观察和持有的委托参数应留空。")
        return
    if rule.order is None:
        raise ValueError(f"第{number}张 action={rule.action} 缺少 order。加减仓等操作须完整填写价格触发、限价、股数和有效期。"
                         "若只跟踪不委托，须同时改为 action=观察，删除 order 和 after_execution。")
    try:
        order_type(rule.action, rule.order.trigger.model_dump())
    except ValueError as exc:
        raise PaperRepairError(f"第{number}张 order.trigger {exc}", card=number, field="order.trigger") from exc


def _check_price_rules(rules, market, source_count, chat):
    """核对实际读过的日线和来源，聊天合并反馈，模拟仓保留可局部修订的卡号。"""
    issues = []
    for number, rule in enumerate(rules, 1):
        try:
            validate_price_rule(rule, number)
        except PaperRepairError as exc:
            if not chat:
                raise
            issues.append(f"{rule.symbol} {exc}")
            continue
        if not (rule.order or rule.watch_trigger):
            continue
        receipt = market.get(rule.symbol, {})
        source = receipt.get("source")
        basis = Decimal(receipt.get("basis_price") or 0)
        if type(source) is not int or not 1 <= source <= source_count or not basis.is_finite() or basis <= 0:
            issues.append(f"第{number}张缺少本轮 {rule.symbol} 有效日线，请先查询 prices。")
        elif rule.order and source not in rule.source_numbers:
            issues.append(f"第{number}张 source_numbers 缺少本轮 {rule.symbol} 日线来源编号 {source}。"
                          "请校对标的和本次行情回执，不要沿用历史编号。")
    if issues:
        raise ValueError(" ".join(issues))


def check_invalidation(order, number):
    """提前失效只与触发条件有关。组合报错时也能逐卡核对，不依赖其他卡或实盘行情。"""
    if not order or not order.invalidate:
        return
    trigger, bound = Decimal(order.trigger.price_cny), Decimal(order.invalidate.price_cny)
    lower, upper = (trigger, bound) if order.trigger.operator == "lte" else (bound, trigger)
    if bound <= 0 or order.trigger.operator == order.invalidate.operator or lower >= upper:
        allowed = "gte 且高于" if order.trigger.operator == "lte" else "lte 且低于"
        raise PaperRepairError(f"第 {number} 张卡 order.invalidate 须为正价，方向 {allowed} {trigger} 元。"
                               "触发和提前取消不能在同一价格成立。"
                               "无提前取消条件就省略，不能将成交后的复核条件填进提前取消字段。",
                               card=number, field="order.invalidate")


def _purchase_projection(position, principal, after, *, estimated):
    """单笔本金分别除以交易前现金和总资产。两者都不使用触发时点的重估值。"""
    assets = position.get("account_value_cny")
    cash = Decimal(position["available_cash_cny"])
    usage = (principal * 100 / cash).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    before = position["quantity"]
    cost = position.get("average_cost_cny")
    weight = average = None
    if assets is not None and Decimal(assets) > 0:
        weight = (principal * 100 / Decimal(assets)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not before or cost is not None:
        total = principal + (Decimal(cost) * before if before else Decimal(0))
        average = (total / after).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {"before_assets_cny": f"{Decimal(assets):.2f}" if weight is not None else None,
            "before_cash_cny": f"{cash:.2f}", "cash_usage_pct": str(usage),
            "before_average_cost_cny": str(cost) if before and cost is not None else None,
            "assets_estimated": estimated, "order_weight_pct": str(weight) if weight is not None else None,
            "after_average_cost_cny": str(average) if average is not None else None}


def _calculate_cards(submission, checked, market, source_count, *, now=None, portfolio=None, chat=False):
    """按已核对的持仓和行情校验每条规则，统一计算前端展示字段。"""
    if {rule.symbol for rule in submission.rules} != set(checked) or not checked:
        raise ValueError("策略必须覆盖本轮核对的标的，股票代码应使用工具原值。")
    missing = [field for rule in submission.rules
               for field in missing_order_inputs(checked[rule.symbol], rule.action)]
    if missing:
        raise OrderInputsMissing(missing)
    _check_price_rules(submission.rules, market, source_count, chat)
    now = now or datetime.now(BEIJING)
    cards = []
    actual_value = recorded_market_value({**(portfolio or {}), **checked}, market)
    for rule in submission.rules:
        position = checked[rule.symbol]
        action, order = rule.action, rule.order
        number = len(cards) + 1
        if any(number > source_count for number in rule.source_numbers):
            raise ValueError("来源编号须引用本轮已提供的来源。")
        if not position["quantity"] and action in {"持有", "加仓", "减仓", "卖出"}:
            raise ValueError(f"{rule.symbol} 当前空仓，不能提交{action}。可用买入或观察。")
        if position["quantity"] and action == "买入":
            action = "加仓"
        card = {"symbol": rule.symbol, "name": position["name"], "action": action,
                "reason": rule.reason,
                "source_numbers": list(dict.fromkeys(rule.source_numbers))}
        if not chat:
            # 历史模拟仓保留自己的卡片标记，普通账户没有切换仓位模式的参数。
            card["hypothetical"] = position.get("hypothetical", False)
        if action in ZERO_ACTIONS:
            if rule.after_execution:
                raise PaperRepairError(f"第{number}张{action}卡请删除 after_execution。成交后复核只适用于有委托的规则。"
                                       "提醒后的复核条件可写入本卡 reason。",
                                       card=number, field="after_execution")
            if watch := rule.watch_trigger:
                card["watch_trigger"] = watch.model_dump()
            cards.append({**card, "quantity": 0, "after_quantity": position["quantity"], "after_weight_pct": None,
                          "order": None})
            continue
        start, end = order.valid_from, order.valid_until
        if (start.utcoffset() != BEIJING.utcoffset(None) or end.utcoffset() != BEIJING.utcoffset(None)
                or not start < end or end <= now):
            raise ValueError("有效期须使用北京时间，开始早于截止，且截止尚未到达。")
        trigger = Decimal(order.trigger.price_cny)
        limit = Decimal(order.limit_price_cny)
        if min(trigger, limit) <= 0:
            raise ValueError("触发价和委托限价必须大于零。")
        check_invalidation(order, number)
        measured = position
        estimated = False
        if position.get("account_value_cny") is None and position.get("available_cash_cny") is not None:
            if actual_value is not None:
                measured = {**position, "account_value_cny": actual_value + Decimal(position["available_cash_cny"])}
                estimated = True
        after, weight, projection = _position_projection(
            measured, action, trigger, order.quantity, limit_price=limit, basis_price=market[rule.symbol]["basis_price"])
        principal = limit * order.quantity
        if chat and action in {"买入", "加仓"}:
            card["purchase"] = _purchase_projection(measured, principal, after, estimated=estimated)
        payload = order.model_dump(mode="json")
        if order.trigger.reversal_pct is None:
            payload["trigger"].pop("reversal_pct")  # 旧定价单保持原参数形状。
        cards.append({**card, "quantity": order.quantity, "after_quantity": after, "after_weight_pct": weight,
                      "after_weight_estimated": estimated and weight is not None, "valuation": projection,
                      "order": payload, "execution_text": execution_text(action, payload),
                      "order_amount_cny": f"{principal:.2f}",
                      "after_execution": rule.after_execution or "成交后重新核对持仓、可用现金和其余触发条件，再决定下一步。"})
    return cards


def buy_capacity(remaining, trigger, limit, stop, risk_left):
    """给模拟委托算整手容量，触发与限价取较高者预占，风险按实际限价测算。"""
    if risk_left is not None and stop is None:
        return 0
    quantity = max(Decimal(0), remaining) // max(trigger, limit)
    if risk_left is not None and limit > stop:
        quantity = min(quantity, max(Decimal(0), risk_left) // (limit - stop))
    return int(quantity // 100) * 100


def paper_lesson_usage(submission, cards, inputs):
    """一次列出能确定的复盘绑定问题，给模拟策略的初交与纠错共用。"""
    lessons = {row["ref"]: row for row in inputs.get("lessons", [])}
    usage, issues, invalid_refs = [], [], set()
    if (len(submission.lesson_usage) != len(lessons)
            or {r.ref for r in submission.lesson_usage} != lessons.keys()):
        refs = [r.ref for r in submission.lesson_usage]
        missing = [ref for ref in lessons if ref not in refs]
        invalid = [ref for ref in dict.fromkeys(refs) if ref not in lessons or refs.count(ref) > 1]
        issues.append(f"lesson_usage 应逐一且仅一次回答 {list(lessons)}。缺少 {missing}，未提供或重复 {invalid}。"
                      "请核对对应经验，不要顺移代号。没有经验时省略。")
    for row in submission.lesson_usage:
        if row.ref not in lessons:
            continue
        prior = len(issues)
        numbers = row.rule_numbers
        if row.action in {"apply","partial"} and not numbers:
            choices = "、".join(f"{i}={card['action']}" for i,card in enumerate(cards,1))
            issues.append(f"{row.ref} 的 {row.action} 缺少 rule_numbers。若放弃委托改为观察或持有，"
                          f"绑定实际受影响的卡序号（{choices}）。无影响时如实标为 reject 或 irrelevant。")
        elif (not row.reason.strip() or len(numbers) != len(set(numbers))
                or any(n > len(cards) for n in numbers) or bool(numbers) != (row.action in {"apply", "partial"})):
            issues.append(f"{row.ref} 须写理由，全部或部分采用时绑定有效卡序号，其余情况填 []")
        try:
            _check_strategy_text(row.reason, f"{row.ref} 的 reason")
        except PaperRepairError as exc:
            issues.append(str(exc))
        if len(issues) != prior:
            invalid_refs.add(row.ref)
        lesson = lessons[row.ref]
        usage.append(dict(**row.model_dump(), decision=lesson["decision"], version=lesson["version"]))
    if issues:
        raise PaperRepairError(" ".join(issues), field="lesson_usage", invalid_refs=invalid_refs)
    return usage


def _paper_risk_basis(rows):
    """只在模拟仓设置风险预算时核算压力情景，不生成委托、提醒或候选价。"""
    if len(rows) < 15 or any(not (r.get("high") and r.get("low") and r.get("close")) for r in rows[-20:]):
        return None
    ranges = []
    for previous, row in zip(rows[-15:-1], rows[-14:]):
        high, low, close = Decimal(row["high"]), Decimal(row["low"]), Decimal(previous["close"])
        ranges.append(max(high - low, abs(high - close), abs(low - close)))
    buffer = (sum(ranges) / 14).quantize(Decimal("0.01"))
    stress = (min(Decimal(r["low"]) for r in rows[-20:]) - buffer).quantize(Decimal("0.01"))
    return stress if buffer > 0 and stress > 0 else None


def paper_allocation(cards, inputs):
    """按提交时的价格和数量查整组额度。失败诊断与正式冻结共用，不拿未成交委托抵扣。"""
    position = inputs["account"]
    reserve, sell, risk = Decimal(0), 0, Decimal(0)
    cap = inputs.get("planned_risk_cny")
    buying = any(card.get("order") and card["action"] in {"买入", "加仓"} for card in cards)
    stop = _paper_risk_basis(inputs.get("market_rows", [])) if cap is not None and buying else None
    hints = []
    for index, card in enumerate(cards, 1):
        order = card.get("order")
        if not order:
            continue
        qty = order["quantity"]
        if card["action"] in {"买入", "加仓"}:
            limit = Decimal(order["limit_price_cny"])
            trigger = Decimal(order["trigger"]["price_cny"])
            if min(limit, trigger) <= 0:
                raise ValueError(f"第{index}张触发价和委托限价必须大于零。")
            available = max(Decimal(0), min(Decimal(position["available_cash_cny"]),
                            Decimal(inputs["buy_cap_cny"]) - Decimal(position["book_cost_cny"])))
            capacity = buy_capacity(available - reserve, trigger, limit, stop,
                                    None if cap is None else Decimal(cap) - risk)
            if qty > capacity:
                hints.append(f"第{index}张买入{qty}股，当前价格下最多{capacity}股")
            reserve += max(limit, trigger) * qty
            if stop is not None:
                risk += max(Decimal(0), limit - stop) * qty
        else:
            remaining = max(0, position["sellable_quantity"] - sell)
            if qty > remaining:
                hints.append(f"第{index}张卖出{qty}股，仅余可卖{remaining}股")
            sell += qty
    errors = []
    if reserve:
        if reserve > available:
            errors.append(f"累计预占 {reserve} 元超过可再投入的 {available} 元")
    if sell and sell > position["sellable_quantity"]:
        errors.append(f"累计卖出 {sell} 股超过可卖 {position['sellable_quantity']} 股")
    if reserve and cap is not None and (stop is None or risk > Decimal(cap)):
        errors.append("缺少可用于风险预算核算的日线数据" if stop is None else f"新增仓位至 {stop} 元的测算风险 {risk} 元超过 {cap} 元")
    if errors:
        # 上限仅用于反馈，禁止替模型改单，任何超限仍整组拒绝。
        detail = "。前卡不变时：" + "；".join(hints) if hints else ""
        raise ValueError("；".join(errors) + detail + "。所有委托均可能生效，请缩量或改为观察后整组重交。"
                         "无剩余额度时可删除该单或将 action 改为观察，只写观察理由，省略 order、watch_trigger 和 after_execution。")
    return dict(reserve_cny=f"{reserve:.2f}", sell_quantity=sell, stop_cny=str(stop) if stop is not None else None,
                incremental_risk_cny=f"{risk:.2f}" if stop is not None else None)


def paper_checks(submission, cards, inputs):
    """完整检查通过才允许冻结。额度诊断不能替代有效期、卡片和复盘核验。"""
    for card in cards:
        order = card.get("order")
        if order and (datetime.fromisoformat(order["valid_from"]) < datetime.fromisoformat(inputs["valid_from"])
                      or datetime.fromisoformat(order["valid_until"]) > datetime.fromisoformat(inputs["valid_until"])):
            raise ValueError("委托有效期超出本次会话给定的日历窗口")
    totals = paper_allocation(cards, inputs)
    usage = paper_lesson_usage(submission, cards, inputs)
    return dict(lesson_usage=usage, program_checks=totals)
