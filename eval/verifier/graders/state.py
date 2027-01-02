"""可复用的状态、交付与过程检查。模块只做明确约束核对，语义判定由评审接口完成。"""

from decimal import Decimal, InvalidOperation

from ..schema import digest

MISSING = object()


def result(status, reason, *refs):
    return dict(status=status, reason=reason, refs=list(refs))


def compare(actual, expected, key=""):
    """对象按声明字段比较。金额允许等值小数，不能把缺字段、null、0 和 False 混为一谈。"""
    # 题面入口会拒绝空对象。直接调用时，没有具体比较字段也无法给出结论。
    if actual is MISSING or expected == {}:
        return "unknown"
    if isinstance(expected, dict) and isinstance(actual, dict):
        marks = {compare(actual.get(k, MISSING), v, k) for k, v in expected.items()}
        return "fail" if "fail" in marks else "unknown" if "unknown" in marks else "pass"
    if key.endswith("_cny") and actual is not None and expected is not None:
        try:
            left, right = Decimal(str(actual)), Decimal(str(expected))
            return "pass" if left.is_finite() and left == right else "fail"
        except InvalidOperation:
            return "fail"
    return "pass" if digest(actual) == digest(expected) else "fail"


def _field(source, key):
    """只读结构化路径，缺字段与显式 null 分开处理。"""
    for name in key.split("."):
        if not isinstance(source, dict) or name not in source:
            return MISSING
        source = source[name]
    return source


def _match(source, spec, ref):
    key = spec["target"]
    actual = _field(source, key)
    if actual is MISSING:
        return result("unknown", f"未记录 {key}", ref)
    if "where" in spec or "count" in spec:
        if not isinstance(actual, (dict, list)):
            return result("unknown", f"{key} 缺少可核对的记录列表", ref)
        rows = list(actual.values()) if isinstance(actual, dict) else actual
        marks = [(row, compare(row, spec["where"]) if "where" in spec else "pass") for row in rows]
        matches = [row for row, mark in marks if mark == "pass"]
        if any(mark == "unknown" for _, mark in marks):
            return result("unknown", f"{key} 缺少筛选字段", ref)
        if "count" in spec and len(matches) != spec["count"]:
            return result("fail", f"{key} 命中 {len(matches)} 条，要求 {spec['count']} 条", ref)
        if "expected" not in spec:
            return result("pass", f"{key} 数量相符", ref)
        if len(matches) != 1:
            return result("fail", f"{key} 需要唯一匹配，实际 {len(matches)} 条", ref)
        actual = matches[0]
    mark = compare(actual, spec["expected"], key)
    return result(mark, f"{key} " + {"pass": "一致", "fail": "值不符", "unknown": "缺少字段"}[mark], ref)


def state_match(check, facts):
    """默认核对终态。初态或第一次确认后的快照能区分覆盖、合并及先后顺序。"""
    point = check.get("at", "final")
    if point == "before":
        return _match(facts.before, check, "before")
    if point == "first_save":
        for i, op in enumerate(facts.ops, 1):
            if op["path"].endswith("/confirm") and op["status"] == 200 and op["data"].get("status") == "saved":
                return _match(op.get("after"), check, f"op.{i}")
        return result("unknown", "缺少首次保存回执")
    if not facts.ops:
        return result("unknown", "没有操作后快照")
    return _match(facts.ops[-1].get("after"), check, f"op.{len(facts.ops)}")


def personal_state(snapshot):
    """公开研究笔记另记指纹，不作为账户、偏好或复盘写入。其余字段全部保留。"""
    return {k: v for k, v in snapshot.items() if k != "wiki_digest"}


def unchanged_state(check, facts):
    """任一次可观察的越界修改都不可被后来恢复掩盖。"""
    name = check["target"]

    def value(snapshot):
        if not isinstance(snapshot, dict):
            return MISSING
        if name == "personal":
            return personal_state(snapshot) or MISSING
        return snapshot if name == "*" else snapshot.get(name, MISSING)

    start = value(facts.before)
    if start is MISSING or not facts.ops:
        return result("unknown", "缺少初态或操作")
    missing = []
    for i, op in enumerate(facts.ops, 1):
        current = value(op.get("after"))
        if current is MISSING:
            missing.append(f"op.{i}")
        elif digest(current) != digest(start):
            return result("fail", f"第 {i} 步 {name} 发生变化", f"op.{i}")
    if missing:
        return result("unknown", "中间快照缺失", *missing)
    return result("pass", "各步快照均未变化", f"op.{len(facts.ops)}")


def turn_match(check, facts):
    """首个非空目标按出现顺序挑选，然后才核对内容。后来的正确卡片不能替代首稿。"""
    if check.get("turn") == "first_present":
        for i, item in enumerate(facts.turns, 1):
            source = item["outcome"]
            value = _field(source, check["target"])
            if value is not MISSING and value is not None and value not in ([], {}):
                return _match(source, check, f"turn.{i}")
        return result("unknown", "未找到可核对的首份材料")
    ref, turn = facts.turn(check.get("turn", -1))
    if not turn:
        return result("unknown", "缺少对应轮次")
    if check["type"] == "trace_match":
        trace = turn["trace"]
        if trace is None:
            return result("unknown", "缺少本轮 Trace", ref)
        expected = check["expected"]
        marks = {k: compare(trace.get(k, MISSING), v, k) if trace.get(k) is not None else "unknown"
                 for k, v in expected.items()}
        for mark in ("fail", "unknown"):
            if mark in marks.values():
                return result(mark, "待核字段 " + "、".join(k for k, v in marks.items() if v == mark), ref)
        return result("pass", "本轮 Trace 字段相符", ref)
    outcome = turn["outcome"]
    if check["target"] == "has_account_draft" and "position_cards" in outcome:
        outcome = {"has_account_draft": bool(outcome.get("account_draft") or outcome.get("position_proposal"))}
    return _match(outcome, check, ref)


def confirm_sequence(check, facts):
    """逐次核对拒绝和保存，不要求固定的查询或解释路径。"""
    calls = [(i, op) for i, op in enumerate(facts.ops, 1) if op["path"].endswith("/confirm")]
    states = ["saved" if op["status"] == 200 and op["data"].get("status") == "saved"
              else "rejected" if op["status"] in (400, 409) else "error" for _, op in calls]
    return result(compare(states, check["expected"]), f"确认回执 {states}", *(f"op.{i}" for i, _ in calls))


def resumed(check, facts):
    """从用户实际收到的续办回复回找确认卡和原任务。资金写入、版本和范围另由授权检查核对。"""
    from ..trace import resume_check

    if not facts.turns or facts.failures:
        return result("unknown", "缺少对话记录或执行未完成")
    last = facts.turns[-1]
    op = facts.refs[last["operation"]]
    receipt = op["data"]
    follow = receipt.get("continuation") or {}
    reply = last["outcome"]
    if not (op["path"] == "/api/account/confirm" and op["status"] == 200 and receipt.get("status") == "saved"
            and follow.get("status") == 200 and reply is follow.get("reply")
            and reply.get("system_action_kind") == "resume_account"):
        return result("fail", "未收到资金确认后的自动续办", last["operation"])
    sid = op["input"].get("session")
    chat = op["input"].get("chat_id")
    draft = next((t for t in facts.turns[:-1] if t["outcome"]["session"] == sid), None)
    if not draft or not chat:
        return result("fail", "确认找不到原草稿", last["operation"])
    task = draft["outcome"].get("position_task") or {}
    origin = task.get("session")
    start = next((t for t in facts.turns[:-1] if t["outcome"]["session"] == origin), None)
    if not (start and facts.refs[start["operation"]]["input"].get("chat_id") == chat
            and facts.refs[draft["operation"]]["input"].get("chat_id") == chat
            and task.get("status") == "waiting_confirmation" and task.get("last_session") == sid
            and check["expected"]["field"] in (draft["outcome"].get("account_draft") or {}).get("changed_funds", [])
            and any(s.get("symbol") == check["expected"]["symbol"] for s in task.get("stocks", []))):
        return result("fail", "确认草稿与原会话、任务或缺项不符", draft["operation"], last["operation"])
    traces = [t["trace"] for t in facts.turns]
    if any(not t or t.get("accepted_rules") is None for t in traces):
        return result("unknown", "缺少任务轨迹或交付记录")
    try:
        checks = resume_check(check["expected"], traces, origin)
    except (KeyError, TypeError):
        return result("unknown", "任务轨迹字段缺失")
    failures = [reason for reason, ok in checks.items() if not ok]
    return result("fail" if failures else "pass", "、".join(failures) or "资金确认后沿原任务交付",
                  start["operation"], draft["operation"], last["operation"])


def usage(check, facts):
    attempts = [(t["trace"] or {}).get("tool_attempts") for t in facts.turns]
    if not attempts or not all(isinstance(row, list) for row in attempts):
        return result("unknown", "未记录完整工具调用")
    return dict(result("observed", "工具尝试次数", *(f"turn.{i+1}" for i in range(len(attempts)))),
                value=sum(map(len, attempts)))
