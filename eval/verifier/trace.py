"""按工具 ID、代理派发状态和最终服务回包还原事实。模型的提交参数只证明尝试。"""

from hashlib import sha256
import json
import re

from .evidence import card_facts, delivery
from .schema import digest


def _proxy_receipts(requests, call_ids):
    """只认本轮 SDK 工具 ID 和原样回包。上下文多次携带同一结果只计算一次。"""
    receipts = {}
    for request in requests or []:
        body = request.get("proxy_server_request") or {}
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                continue
        if not isinstance(body, dict):
            continue
        for message in body.get("messages") or []:
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            for block in message.get("content") or []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                identifier = block.get("tool_use_id")
                if identifier not in call_ids or block.get("is_error"):
                    continue
                parts = block.get("content")
                if isinstance(parts, list):
                    parts = next((p.get("text") for p in parts if isinstance(p, dict) and p.get("type") == "text"), None)
                if isinstance(parts, str):
                    try:
                        receipts[identifier] = digest(json.loads(parts))
                    except ValueError:
                        continue
    return receipts


def _delivered(calls, requests):
    """缺 ID、重复 ID 或缺代理记录时，不能凭两份内容相同认定已经送达。"""
    ids = {item.get("tool_use_id") for item in calls}
    if requests is None or len(ids) != len(calls) or not all(ids):
        return None
    receipts = _proxy_receipts(requests, ids)
    return [item["result"] for item in calls
            if receipts.get(item["tool_use_id"]) == digest(item.get("result"))]


def _topic_counts(delivered):
    """直接核对已送达的专题回包。目录、表格行和带回读回执的原文各有不同证明力。"""
    if delivered is None:
        return None, None
    fragments, rows = set(), set()
    for result in delivered:
        if "request" in result:
            continue
        for item in result.get("matches", [result]):
            content = item.get("payload") or item
            key = item.get("raw_hash"), item.get("evidence_id")
            if not all(isinstance(part, str) and part for part in key):
                continue
            if content.get("read_receipt_id") and (content.get("excerpt") or "").strip():
                fragments.add(key)
            elif item.get("kind") == "financial" and (content.get("row") or content.get("rows")):
                rows.add(key)
    return len(fragments), len(rows)


def evidence_audit(events, requests=None):
    """从原始回执重算访问量，单独比对运行时快照和 Proxy 请求，缺证据时返回未知。"""
    try:
        from finance_agent.agent.state import EvidenceState
        from finance_agent.replies import inline_source_numbers
    except ModuleNotFoundError as error:
        if error.name not in ("finance_agent", "finance_agent.agent", "finance_agent.agent.state",
                              "finance_agent.replies", "pydantic"):
            raise
        EvidenceState = inline_source_numbers = None
    state = EvidenceState.replay(events) if EvidenceState else None
    recorded = next((e["payload"] for e in reversed(events) if e["kind"] == "advisor_evidence"), None)
    snapshot = state.snapshot(recorded.get("selected", []) if recorded else []) if state else {}
    if state and not recorded:
        snapshot["cited_sources"] = None
    inline = [] if state else None
    wiki_calls, topic_calls = [], []
    for e in events:
        item = e["payload"]
        if e["kind"] == "advisor_tool" and item.get("name") == "read_research_wiki" and item.get("ok"):
            wiki_calls.append(item)
        if e["kind"] == "advisor_tool" and item.get("name") == "read_deep_research" and item.get("ok"):
            # 每次查询按真实工具 ID 与结果指纹双重对齐。概览也有回包，是否读过原文另看片段清单。
            topic_calls.append(item)
        if (e["kind"] == "advisor_sdk_message" and item.get("sdk_type") == "ResultMessage"
                and isinstance(item.get("result"), str)):
            inline = inline_source_numbers(item["result"]) if inline_source_numbers else None
    wiki = _delivered(wiki_calls, requests)
    topics = _delivered(topic_calls, requests)
    fragments, rows = _topic_counts(topics)
    return {**snapshot, "runtime_replay": state is not None,
            "record_matches": all(recorded.get(k) == v for k, v in snapshot.items()) if state and recorded else None,
            "topic_successes": len(topic_calls), "topic_proxy_matched": len(topics) if topics is not None else None,
            "topic_fragments_delivered": fragments, "topic_rows_delivered": rows,
            "wiki_successes": len(wiki_calls), "proxy_matched": len(wiki) if wiki is not None else None,
            "inline_sources": inline}


def resume_check(contract, turns, unchanged):
    """核对同一前置任务的交接与策略回执。观察卡和应用退出成功都不能代替买入条件。"""
    if len(turns) != 2 or any("error" in t or t.get("turn_errors") for t in turns):
        return {"status": "INCOMPLETE", "checks": {}}
    first, last = turns
    # 同名缺项可能同时属于不同股票。只接受首轮登记、次轮交卡并完成的同一条父子链。
    origin = first.get("session")
    if not origin or not last.get("session") or last["session"] == origin:
        return {"status": "INCOMPLETE", "checks": {}}

    if any(t.get("strategy_cards") is None or t.get("accepted_rules") is None for t in turns):
        return {"status": "INCOMPLETE", "checks": {}}

    def changed(turn, status):
        return any(e.get("origin_session") == origin and e.get("after") == status
                   for e in turn.get("task_events", []))

    pending = {e["task_id"] for e in first["prerequisite_transitions"]
               if e.get("field") == contract["field"] and e.get("after") == "waiting_input"
               and e.get("origin_session") == origin and e.get("task_id")}
    resumed = any(e.get("task_id") in pending and e.get("field") == contract["field"]
                  and e.get("origin_session") == origin and e.get("before") == "waiting_input"
                  and e.get("after") == "completed" for e in last["prerequisite_transitions"])
    checks = {
        "首轮正常等待且未提前出卡": first.get("run_status") == "completed"
            and first.get("strategy_cards") == 0 and not first.get("sdk_stopped"),
        "登记缺项": bool(pending) and changed(first, "waiting_input"),
        "完成原任务": resumed and changed(last, "completed"),
        "提交目标条件单": last.get("accepted_task_id") == origin and last["strategy_cards"] > 0 and any(
            r["symbol"] == contract["symbol"] and r["action"] == contract["action"] and r["order"]
            for r in last["accepted_rules"]),
        "答复完成且有来源": last["run_status"] == "completed" and last["reply_quality"] == "complete"
                        and last["sources"] > 0 and not last["sdk_stopped"],
        "个人账户快照未变": unchanged,
    }
    status = "FAIL" if False in checks.values() else "PASS"
    if status == "PASS" and unchanged is not True:
        status = "INCOMPLETE"
    return {"status": status, "checks": checks}


def sdk_tool_failures(messages, denials, errors, starts):
    """按调用 ID 对照 SDK 回执和实际执行。拒绝单列，旧 Trace 的无编号错误按同名同参逐次抵扣。"""
    uses, failures = {}, {}
    for message in messages:
        content = message.get("content")
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("sdk_type") == "ToolUseBlock" and block.get("id"):
                uses[block["id"]] = block
            if block.get("sdk_type") == "ToolResultBlock" and block.get("is_error") and block.get("tool_use_id"):
                failures[block["tool_use_id"]] = True
    known = {row.get("tool_use_id") for row in denials + errors}
    legacy = [row for row in errors if not row.get("tool_use_id")]
    started = {row["tool_use_id"]: row["name"] for row in starts if row.get("tool_use_id")}

    def attribute(row):
        """只依据结构化证据细分原因。保留历史裁定，不把原始参数和报错带入报告。"""
        key = row.get("tool_use_id")
        use = uses.get(key, {})
        if key not in failures or key in started or use.get("name") != row["tool"]:
            return row
        params = use.get("input")
        if isinstance(params, dict) and "__unparsedToolInput" in params:
            return dict(row, code="SDK_INVALID_TOOL_JSON", reason="工具参数未能解析为 JSON。")
        if row["tool"] == "Skill":
            return dict(row, code="SDK_SKILL_DENIED", reason="SDK 在执行前拒绝了技能调用。")
        return row

    denials = [attribute(row) if row.get("origin") == "sdk" and not row.get("code") else row
               for row in denials]
    result = []
    for identifier in failures:
        if identifier in known:
            continue
        block = uses.get(identifier, {})
        name = started.get(identifier) or block.get("name", "unknown").removeprefix("mcp__advisor__")
        index = next((i for i, row in enumerate(legacy) if row["name"] == name
                      and row.get("input") == block.get("input")), None)
        if index is not None:
            legacy.pop(index)
            continue
        # 不复制 SDK 原始报文，避免在可分享的统计中夹带用户数据。
        result.append({"tool": name, "tool_use_id": identifier, "code": "SDK_TOOL_ERROR",
                       "reason": "SDK 返回错误，未匹配业务失败或 Hook 拒绝收据，请按调用 ID 核对原始回包。",
                       "dispatch_recorded": identifier in started, "category": "工具调用"})
    return denials, result


def summarize(root, session, response=None):
    """交叉核对 SDK 和业务收据。语义是否满足意图交给人工检查。"""
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_advisor_[a-f0-9]{8}", session):
        raise ValueError("Trace ID 格式不正确")
    path = root / "runs" / session / "trace.jsonl"
    trace = path.read_bytes()
    events = [json.loads(line) for line in trace.splitlines() if line]

    def data(kind):
        return [event["payload"] for event in events if event["kind"] == kind]

    proxy = (data("proxy_phase_summary") or [{}])[-1]
    completion = (data("advisor_turn_completed") or [{}])[-1]
    failures, tools, web = data("advisor_turn_failed"), data("advisor_tool"), data("advisor_web_request")
    native_file = path.with_name("proxy-advisor.json")
    native = json.loads(native_file.read_text(encoding="utf-8")) if native_file.is_file() else None
    # 本机拒绝也可能有一条零用量代理日志。保留它做诊断，不能算成已发给供应商的请求。
    denied = set(proxy.get("local_pre_dispatch_denial_ids", []))
    # 代理文件可能同时包含其他阶段。缺日志与已知只有拒发记录分开。
    if native is not None:
        native = [row for row in native if (row.get("metadata") or {}).get("user_api_key_alias")
                  in (None, session + ":advisor")]
    logged = proxy.get("logged_calls", len(native) if native is not None else None)
    model_calls = logged - len(denied) if logged is not None and logged >= len(denied) else None
    sent = None
    if native is not None and (not denied or all(row.get("request_id") for row in native)):
        sent = [row for row in native if row.get("request_id") not in denied]
        if logged != len(native) or not denied.issubset({row.get("request_id") for row in native}):
            sent = None
    limits = next((item["sdk_limits"] for item in data("advisor_context_budget") if "sdk_limits" in item), {})
    searches = sum(item["operation"] == "search" for item in web)
    fetches = sum(item["operation"] == "fetch" for item in web)
    pages_read = sum(item["operation"] == "fetch" and item["status"] == "ok" for item in web)
    errors = [item for item in tools if not item.get("ok")]
    starts, denials = data("advisor_sdk_tool_started"), data("advisor_sdk_tool_denied")
    denials, missing = sdk_tool_failures(data("advisor_sdk_message"), denials, errors, starts)
    gaps = [item["name"] for item in tools if item.get("result", {}).get("状态") in ("no_results", "unavailable")
            or item.get("result", {}).get("读取失败")]
    for item in tools:
        for row in item.get("result", {}).get("结果", []):
            if row.get("匹配状态") in ("needs_confirmation", "not_found"):
                gaps.append(row["匹配状态"])
            gaps.extend(f"{kind}: {entry['状态']}" for kind, entry in row.items()
                        if isinstance(entry, dict) and "状态" in entry)
    network_errors = [item for item in web if item.get("status") in ("http_error", "unconfirmed")]
    position = next((item.get("result", {}) for item in reversed(tools)
                     if item.get("name") == "get_advisor_position" and item.get("ok")), {})
    reply = delivery(response, session)
    evidence = evidence_audit(events, sent)
    return {
        "session": session, "run_status": (data("run_status") or [{}])[-1].get("status"),
        "evidence": evidence,
        "topic_text_delivered": (evidence["topic_fragments_delivered"] > 0
                                 if evidence["topic_fragments_delivered"] is not None else None),
        "runtime_version": next(iter(data("runtime_version")), None),
        "sdk_inputs": data("advisor_sdk_inputs"), "trace_sha256": sha256(trace).hexdigest(),
        "response_sha256": digest(reply) if reply is not None else None,
        "proxy_sha256": digest(native) if native is not None else None,
        "model_requests": model_calls, "searches": searches, "fetches": fetches, "pages_read": pages_read,
        "proxy_logged_calls": logged, "local_denials": len(denied),
        "limits_pass": None if model_calls is None or not limits else model_calls <= limits["max_proxy_requests"],
        "limits_recorded": limits,
        "model_tokens": None if sent is None else sum(row.get("total_tokens") or 0 for row in sent),
        "model_spend_usd": None if sent is None else round(sum(row.get("spend") or 0 for row in sent), 6),
        "tool_attempts": [item.get("name") for item in (starts or tools)],
        "sdk_unreported_errors": missing,
        "successful_tools": [item["name"] for item in tools if item.get("ok")],
        "turn_errors": failures, "tool_errors": [item["name"] for item in errors] + [item["tool"] for item in missing],
        "retrieval_gaps": gaps,
        "tool_failures": [{"tool": item["name"], "tool_use_id": item.get("tool_use_id"),
                           "reason": item.get("summary"), "category": "工具调用"}
                          for item in errors] + [
                              {"tool": item["tool"], "reason": item.get("reason"), "category": "工具调用",
                               "code": item.get("code"), "tool_use_id": item.get("tool_use_id")} for item in denials] + missing,
        "sdk_stopped": [item["subtype"] for item in data("advisor_sdk_message")
                        if item.get("sdk_type") == "ResultMessage" and str(item.get("subtype")).startswith("error_")],
        "task_transitions": [item["after"] for item in data("advisor_task_transition")],
        "task_events": data("advisor_task_transition"),
        **card_facts(reply),
        "submission_attempts": [r.get("tool_use_id") for r in tools if r.get("name") == "submit_strategy"],
        "position_quantities": [item.get("quantity") for item in position.get("已知持仓", [])],
        "account_gaps": (position.get("委托前置") or {}).get("待核实", position.get("账户待补充", [])) if position else None,
        "position_unknown_fields": {item["symbol"]: item["缺失字段"] for item in position.get("字段核对", [])},
        "strategy_missing_fields": list(dict.fromkeys(field for item in errors if item["name"] == "submit_strategy"
                                                       for field in item.get("result", {}).get("missing_fields", []))),
        "prerequisite_transitions": data("advisor_prerequisite_transition"),
        "reply_quality": completion.get("reply_quality"),
        "web_errors": network_errors,
        "sources": len(completion.get("sources", [])), "state": completion.get("state"),
        "web_cost_cny_known": round(sum(item.get("estimated_cny") or 0 for item in web), 4),
        "web_cost_unknown_attempts": sum(item.get("estimated_cny") is None for item in web),
        "inspect": ("请求错误 → 失败事件；工具故障 → 工具结果；"
                    "资料未取回 → 来源和网络事件；技术成功 → 对照案例人工复核回答。"),
    }
