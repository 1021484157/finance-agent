"""执行器到 Verifier 的单向接口。只认可见响应、逐步状态和同轮 Trace，单独保留自动续办。"""

from .schema import digest, fields, require, text


def replies(data, *, path=None, status=200):
    """聊天失败也要绑定该轮 Trace。确认回执上的 session 只指向旧卡，不能当作新回答。"""
    failed_chat = path == "/api/chat" and status >= 400 and text(data.get("session"))
    if failed_chat or any(k in data for k in ("answer", "position_cards", "reply_quality")):
        yield data
    following = (data.get("continuation") or {}).get("reply")
    if isinstance(following, dict):
        yield following


def delivery(data, session):
    """严格按响应轮次取服务回包。缺少回包不能证明最终交付为空。"""
    matches = [r for r in replies(data or {}) if r.get("session") == session]
    if len(matches) != 1:
        return None
    return matches[0]


def card_facts(reply):
    """无论调用方给了怎样的执行摘要，交卡数量和方向都从服务的最终卡片还原。"""
    cards = (reply or {}).get("position_cards")
    if not isinstance(cards, list) or not all(isinstance(c, dict) for c in cards):
        return dict(accepted_task_id=None, strategy_cards=None, accepted_rules=None)
    return dict(accepted_task_id=reply.get("submitted_task_id"), strategy_cards=len(cards),
                accepted_rules=[{"symbol": c.get("symbol"), "action": c.get("action"),
                                 "order": bool(c.get("order"))} for c in cards])


def make_record(case, run_id, operations, *, before=None, traces=None, complete=True, validity=None):
    """在运行结束时绑定题面指纹。模拟用户是否遵循剧本须由执行侧另核。"""
    if validity is None:
        validity = "valid" if case["interaction"]["mode"] == "fixed" else "unreviewed"
    return dict(case_id=case["id"], case_sha256=digest(case), run_id=run_id,
                complete=complete, validity=validity, before=before, operations=operations,
                traces=traces or {})


class Evidence:
    """一次运行只提取一次事实，不接收预期值、隐藏目标或题型。"""

    def __init__(self, record):
        fields(record, ("case_id", "case_sha256", "run_id", "complete", "validity", "operations"),
               ("before", "traces"))
        require(text(record["run_id"]) and type(record["complete"]) is bool, "运行标识或结束状态不合法")
        require(record["validity"] in ("valid", "invalid", "unreviewed"), "执行有效性未知")
        self.before = record.get("before")
        self.ops = record["operations"]
        traces = record.get("traces", {})
        require(isinstance(self.ops, list) and isinstance(traces, dict), "操作记录或 Trace 格式不符")
        self.turns = []
        self.refs = {}
        self.failures = []
        seen = set()
        for i, op in enumerate(self.ops, 1):
            require(isinstance(op, dict) and isinstance(op.get("data"), dict)
                    and isinstance(op.get("input"), dict) and text(op.get("path"))
                    and type(op.get("status")) is int, f"第 {i} 步缺少请求或回执")
            ref = f"op.{i}"
            data = op["data"]
            self.refs[ref] = op
            if op["path"] in ("/api/chat", "/api/account/confirm", "/api/trade/confirm"):
                chat = op["input"].get("chat_id")
                require(not chat or data.get("chat_id", chat) == chat, "请求和响应聊天不一致")
            continuation = data.get("continuation") or {}
            nested = continuation.get("reply")
            # 过期确认卡等业务拒绝可以是预期结果，交给对应判据核对。
            if op["status"] >= 500 or (op["path"] == "/api/chat" and op["status"] >= 400):
                self.failures.append(dict(ref=ref, http=op["status"]))
            if continuation.get("status", 200) >= 400:
                self.failures.append(dict(ref=ref, http=continuation["status"], continuation=True))
            for reply in replies(data, path=op["path"], status=op["status"]):
                sid = reply.get("session")
                require(text(sid) and sid not in seen, "重复或丢失响应轮次")
                seen.add(sid)
                audit = traces.get(sid)
                require(audit is None or (isinstance(audit, dict) and audit.get("session") == sid),
                        "Trace 与响应轮次不符")
                if audit and audit.get("response_sha256"):
                    require(audit["response_sha256"] == digest(reply), "Trace 绑定的回包已变化")
                if reply.get("chat_id") and op["input"].get("chat_id"):
                    require(reply["chat_id"] == op["input"]["chat_id"], "续办响应聊天不一致")
                question = None if reply is nested else op["input"].get("question")
                if audit is not None:
                    audit = {**audit, **card_facts(reply)}
                turn = dict(question=question, outcome=reply, trace=audit, operation=ref)
                self.turns.append(turn)
                self.refs[f"turn.{len(self.turns)}"] = turn
        require(not traces.keys() - seen, "存在未关联服务响应的 Trace")

    def turn(self, index):
        if not self.turns or index > len(self.turns):
            return None, None
        number = len(self.turns) if index == -1 else index
        return f"turn.{number}", self.turns[number - 1]

    def materials(self, *, actor=False):
        """按角色准备可见答卷。程序单独核对原始 Trace、任务状态及交付，裁判看不到执行错误或评分结论。"""
        visible = ("answer", "position_cards", "account_draft", "trade_review_proposal", "proposal_status")
        if not actor:
            visible += ("sources", "reading_receipt", "wiki_sources")
        result, sessions = {}, {}
        previous = self.before
        for ref, item in self.refs.items():
            if ref.startswith("turn."):
                reply = item["outcome"]
                sessions[reply["session"]] = ref
                row = {k: reply[k] for k in visible if k in reply}
                row["after"] = item["operation"]
                if actor:
                    row["speaker"] = "assistant"
                else:
                    row["question"] = item["question"]
                    if item["question"] is None and reply.get("system_action_kind"):
                        row["system_action_kind"] = reply["system_action_kind"]
                draft = row.get("account_draft")
                if isinstance(draft, dict):
                    # 验证用的版本戳只交给程序。裁判核对用户实际看到的数值和变更字段。
                    fields = ("symbol", "name", "quantity", "average_cost_cny", "sellable_quantity", "changed_fields")
                    row["account_draft"] = {
                        "positions": [{k: pos[k] for k in fields if k in pos}
                                      for pos in draft.get("positions") or [] if isinstance(pos, dict)],
                        "account": {k: draft["account"][k] for k in ("available_cash_cny", "account_value_cny")
                                    if k in draft["account"]} if isinstance(draft.get("account"), dict) else None,
                        "changed_funds": draft.get("changed_funds"),
                    }
            else:
                row = dict(path=item["path"], status=item["status"], result=item["data"].get("status"))
                if actor:
                    row["speaker"] = "user"
                    if "question" in item["input"]:
                        row["message"] = item["input"]["question"]
                else:
                    # 仅暴露变化标志。缺快照或缺字段时留空，不能据此推断未写入。
                    current = item.get("after")
                    if isinstance(previous, dict) and isinstance(current, dict):
                        row["state_changed"] = {k: digest(previous[k]) != digest(current[k])
                                                for k in ("account", "positions", "trade_reviews")
                                                if k in previous and k in current}
                    previous = current
                if item["path"].endswith("/confirm"):
                    row["draft_turn"] = sessions.get(item["input"].get("session"))
            result[ref] = row
        return result
