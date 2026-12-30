"""保存本机助手的对话与逐轮结果，按会话隔离模型上下文。"""

import json
import re
import sqlite3
from uuid import uuid4
from contextlib import closing, contextmanager
from finance_agent.memory.citations import initialize_citations


# 沿用成交复盘卡原有的撤回兼容逻辑，仅当最近的卡是成交复盘时适用。
_WITHDRAW_TRADE = re.compile(
    r"(?:^|[，,。；;！!\n])\s*(?:请|请帮我|帮我)?"
    r"(?:先?不(?:改|更新|保存|记|录入)了|(?:撤销|撤回|放弃|取消|作废|拒绝|不要保存|别保存)"
    r"(?:这次|这笔|这张|本次|刚才的|上面的|上次的|当前的?)?(?:复盘|成交)?(?:的)?"
    r"(?:更新|修改|变更|申请|草稿|确认卡|卡片|保存|记录|操作)?)\s*(?:吧|了)?\s*(?=[，,。；;！!\n]|$)")


def proposal_states(turns, confirmed, discarded=()):
    """只从成功的草稿变更和用户操作恢复账户卡。用户原话本身不改变确认权限。"""
    closed = {}
    account = None
    trades = {}
    last_trade = None
    for turn in turns:
        if turn["state"] != "completed":
            continue
        reply = turn["reply"]
        session = reply["session"]
        if reply.get("account_draft_changed"):
            last_trade = None
            if account:
                closed[account] = "superseded" if reply.get("account_draft") else "withdrawn"
            account = session if reply.get("account_draft") else None
        elif reply.get("position_proposal") or reply.get("account_proposal"):
            # 旧卡没有完整的增量及版本证明，历史仍可看，不能拼入新账户。
            last_trade = None
        elif (last_trade in trades and _WITHDRAW_TRADE.search(turn["question"])
              and not re.search(r'如果|假如|例如|比如|[「“"]', turn["question"])):
            closed[trades.pop(last_trade)] = "withdrawn"
        if trade := reply.get("trade_review_proposal"):
            key = (trade["symbol"], trade.get("side"), trade.get("executed_at"))
            last_trade = key
            if previous := trades.get(key):
                closed[previous] = "superseded"
            if session in confirmed:
                trades.pop(key, None)
            else:
                trades[key] = session
        if session in confirmed or session in discarded:
            closed[session] = "saved" if session in confirmed else "withdrawn"
            if account == session:
                account = None
    return closed


class ChatBusyError(RuntimeError):
    """同一会话正在处理上一条消息。"""


class ChatDeletedError(LookupError):
    """会话已移入最近删除，恢复前不可续接。"""


class AdvisorHistory:
    """SQLite 是历史消息的来源。每条问题先写入，答复或错误随后更新。"""

    def __init__(self, path):
        """初始化会话库、索引及重启恢复标记；不启动模型，旧消息保持可回读。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS advisor_turns (
                    id INTEGER PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    session TEXT NOT NULL UNIQUE,
                    question TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('pending', 'completed', 'failed')),
                    reply TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS advisor_turns_chat ON advisor_turns(chat_id, id)")
            initialize_citations(db)
            db.execute("""CREATE TABLE IF NOT EXISTS advisor_branches (
                chat_id TEXT PRIMARY KEY, source_chat_id TEXT NOT NULL,
                turn_number INTEGER NOT NULL, first_session TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS advisor_confirmed (
                session TEXT PRIMARY KEY, saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS advisor_discarded (
                session TEXT PRIMARY KEY REFERENCES advisor_turns(session)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS advisor_deleted_chats (
                chat_id TEXT PRIMARY KEY, deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""
                CREATE TABLE IF NOT EXISTS advisor_context_summaries (
                    chat_id TEXT PRIMARY KEY,
                    through_turn INTEGER NOT NULL,
                    summary TEXT NOT NULL
                )
            """)
            db.execute("""UPDATE advisor_turns SET state='failed',
                reply=json_set(coalesce(reply, '{}'), '$.error', ?) WHERE state='pending'""",
                       ("上次请求在服务重启前未完成。",))
            for session, raw in db.execute("""SELECT session,reply FROM advisor_turns WHERE state='failed' AND EXISTS (
                    SELECT 1 FROM json_each(reply, '$.tasks') WHERE json_extract(value, '$.status')='running')"""):
                reply = json.loads(raw)
                interrupted = [task for task in reply["tasks"] if task["status"] == "running"]
                if interrupted:
                    for task in interrupted:
                        task["status"] = "failed"
                    db.execute("UPDATE advisor_turns SET reply=? WHERE session=?", (json.dumps(reply, ensure_ascii=False), session))

    def chat_lists(self):
        """从同一份查询返回可用会话和最近删除的会话。"""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""
                SELECT summary.chat_id, CASE WHEN b.chat_id IS NULL THEN substr(first.question, 1, 48)
                    ELSE '分支 · 第 ' || b.turn_number || ' 轮 · ' || substr(edited.question, 1, 36) END, deleted.deleted_at
                FROM (
                    SELECT chat_id, min(id) AS first_id, max(id) AS last_id
                    FROM advisor_turns GROUP BY chat_id
                ) AS summary
                JOIN advisor_turns AS first ON first.id=summary.first_id
                LEFT JOIN advisor_branches AS b ON b.chat_id=summary.chat_id
                LEFT JOIN advisor_turns AS edited ON edited.session=b.first_session
                LEFT JOIN advisor_deleted_chats AS deleted ON deleted.chat_id=summary.chat_id
                ORDER BY deleted.deleted_at DESC, summary.last_id DESC
            """).fetchall()
        lists = {"chats": [], "deleted_chats": []}
        for chat_id, title, deleted_at in rows:
            item = {"chat_id": chat_id, "title": title}
            lists["deleted_chats" if deleted_at else "chats"].append(item)
        return lists

    @staticmethod
    def deleted_in(db, chat_id):
        return bool(db.execute("SELECT 1 FROM advisor_deleted_chats WHERE chat_id=?", (chat_id,)).fetchone())

    def is_deleted(self, chat_id):
        """确认会话是否还在最近删除。"""
        with closing(sqlite3.connect(self.path)) as db:
            return self.deleted_in(db, chat_id)

    def set_deleted(self, chat_id, deleted, *, before_delete=None):
        """先检查消息状态，关联任务的变更与移入最近删除同事务提交或回滚。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM advisor_turns WHERE chat_id=?", (chat_id,)).fetchone():
                raise FileNotFoundError("找不到该会话。")
            if db.execute("SELECT 1 FROM advisor_turns WHERE chat_id=? AND state='pending'", (chat_id,)).fetchone():
                raise ChatBusyError("该会话仍在处理消息，请等本轮结束。")
            if deleted:
                if before_delete:
                    before_delete(db)
                db.execute("INSERT OR IGNORE INTO advisor_deleted_chats(chat_id) VALUES(?)", (chat_id,))
            else:
                db.execute("DELETE FROM advisor_deleted_chats WHERE chat_id=?", (chat_id,))

    def turns(self, chat_id):
        """恢复一个会话的完整顺序，包含失败及尚在处理的轮次。"""
        with closing(sqlite3.connect(self.path)) as db:
            return self._turns(db, chat_id)

    @staticmethod
    def _turns(db, chat_id, *, include_ids=False):
        rows = db.execute("""
            SELECT t.question, t.session, t.state, t.reply, c.saved_at, t.id, d.session
            FROM advisor_turns t LEFT JOIN advisor_confirmed c ON t.session=c.session
            LEFT JOIN advisor_discarded d ON d.session=t.session
            WHERE t.chat_id=? AND NOT EXISTS (
                SELECT 1 FROM advisor_deleted_chats WHERE chat_id=t.chat_id
            ) ORDER BY t.id
        """, (chat_id,)).fetchall()
        turns = [{"question": question, "state": state, **({"record_id": row_id} if include_ids else {}),
                  "reply": {**(json.loads(reply) if reply else {}), "session": session}}
                 for question, session, state, reply, _, row_id, _ in rows]
        states = proposal_states(turns, {row[1] for row in rows if row[4]}, {row[6] for row in rows if row[6]})
        for turn in turns:
            if status := states.get(turn["reply"]["session"]):
                turn["reply"]["proposal_status"] = status
        return turns

    @contextmanager
    def confirming(self, chat_id, session, *, discard=False):
        """锁内复查会话和卡片，写入成功才标已保存。文件层的版本检查与复盘防重仍须独立执行。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            turns = self._turns(db, chat_id)
            if any(turn["state"] == "pending" for turn in turns):
                raise ValueError("本会话仍在处理新消息，请等本轮完成后核对最新卡片。")
            reply = next((t["reply"] for t in turns
                          if t["state"] == "completed" and t["reply"]["session"] == session), None)
            if not reply:
                raise ValueError("本会话没有这张可确认的卡片。")
            status = reply.get("proposal_status")
            if status == "saved":
                raise ValueError("这张卡已经保存，请勿重复确认。")
            if status == "withdrawn":
                raise ValueError("这张卡已撤回。如需修改，请重新生成确认卡。")
            if status == "superseded":
                raise ValueError("这张卡已被更新，请核对最新确认卡。")
            yield reply
            if discard:
                db.execute("INSERT INTO advisor_discarded(session) VALUES (?)", (session,))
            else:
                db.execute("INSERT INTO advisor_confirmed(session) VALUES (?)", (session,))

    def completed_reply(self, chat_id, session):
        """取指定会话中已完成的一轮，用于保存实际发生的研究。"""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""SELECT reply FROM advisor_turns WHERE chat_id=? AND session=? AND state='completed'
                             AND NOT EXISTS (SELECT 1 FROM advisor_deleted_chats WHERE chat_id=advisor_turns.chat_id)""",
                             (chat_id, session)).fetchone()
        return json.loads(row[0]) if row else None

    def branch_info(self, chat_id):
        """只给前端返回原对话入口和分支轮数，不开放跨会话操作。"""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT source_chat_id,turn_number FROM advisor_branches WHERE chat_id=?",
                             (chat_id,)).fetchone()
        return {"source_chat_id": row[0], "turn": row[1]} if row else None

    def _branch_prefix(self, db, chat_id, session, source_chat_id, source_session):
        """在登记新问题的事务中冻结此前问答。只复制展示文本与话题，不带入可执行对象或证据权限。"""
        if chat_id == source_chat_id or db.execute(
                "SELECT 1 FROM advisor_turns WHERE chat_id=?", (chat_id,)).fetchone():
            raise ChatBusyError("分支已存在，请刷新后查看。")
        turns = self._turns(db, source_chat_id)
        index = next((i for i, t in enumerate(turns) if t["reply"]["session"] == source_session), None)
        if index is None:
            raise ChatDeletedError("原消息不可用，请重新打开原对话。")
        if any(t["state"] == "pending" for t in turns):
            raise ChatBusyError("请等原对话本轮结束后再编辑。")
        if turns[index]["reply"].get("system_action"):
            raise ValueError("自动续办和任务操作不能作为普通问题重发。")
        db.execute("INSERT INTO advisor_branches VALUES (?,?,?,?)", (chat_id, source_chat_id, index + 1, session))
        for t in turns[:index]:
            old = t["reply"]
            reply = {k: old[k] for k in ("answer", "error", "system_action", "system_action_kind") if k in old}
            reply["inherited"] = True
            if "routing_state" in old:
                reply["routing_state"] = {k: old["routing_state"][k] for k in ("stocks", "recent_stocks")
                                          if k in old["routing_state"]}
            db.execute("INSERT INTO advisor_turns(chat_id,session,question,state,reply) VALUES (?,?,?,?,?)",
                       (chat_id, "inherited_" + uuid4().hex, t["question"], t["state"], json.dumps(reply, ensure_ascii=False)))
        # 上一轮的续接信息只传给本次请求。绝不能把原 SDK 会话号当成新会话的最新进度。
        if index and turns[index - 1]["state"] == "completed":
            return turns[index - 1]["reply"]
        return None

    def begin(self, chat_id, session, question, *, after_session=None, task_snapshot=None, expected_tasks=None,
              branch=None, action_kind=None):
        """同一事务登记消息、读取成功问答和最后一次任务快照。失败轮能更新任务，却不能切股。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self.deleted_in(db, chat_id):
                raise ChatDeletedError("该会话已删除，请先从「最近删除」恢复。")
            if db.execute("SELECT 1 FROM advisor_turns WHERE chat_id=? AND state='pending'",
                          (chat_id,)).fetchone():
                raise ChatBusyError()
            if after_session is not None:
                tail = db.execute("SELECT session FROM advisor_turns WHERE chat_id=? ORDER BY id DESC LIMIT 1",
                                  (chat_id,)).fetchone()
                if (tail[0] if tail else "") != after_session:
                    raise ChatBusyError("会话已有更新，请刷新后重试。")
            origin = self._branch_prefix(db, chat_id, session, *branch) if branch else None
            tasks = self._tasks(db, chat_id)
            if expected_tasks is not None and tasks != expected_tasks:
                raise ChatBusyError("任务已有更新，请刷新后重试。")
            # 刷新时即使续办仍在执行，也保留操作来源，不能显示为用户重复发送。
            pending_data = {"tasks": task_snapshot} if task_snapshot is not None else {}
            if action_kind:
                pending_data.update(system_action=True, system_action_kind=action_kind)
            pending_reply = json.dumps(pending_data, ensure_ascii=False) if pending_data else None
            db.execute("INSERT INTO advisor_turns(chat_id, session, question, state, reply) VALUES (?,?,?,'pending',?)",
                       (chat_id, session, question, pending_reply))
            # 包括刚写入的消息，沿用确认接口对撤销、替代和已保存卡片的判定。
            turns = self._turns(db, chat_id, include_ids=True)
        history, pending = [], []
        for turn in turns:
            if turn["state"] != "completed":
                continue
            reply = turn["reply"]
            draft = None if reply.get("proposal_status") else reply.get("account_draft")
            if draft:
                pending.extend({"类型": "持仓", "标的": row["symbol"], "来源轮次": len(history) + 1}
                               for row in draft["positions"])
                if draft["account"]:
                    pending.append({"类型": "资金", "标的": None, "来源轮次": len(history) + 1})
            if not reply.get("proposal_status") and (trade := reply.get("trade_review_proposal")):
                pending.append({"类型": "成交复盘", "标的": trade.get("symbol"), "来源轮次": len(history) + 1})
            # 只用于判断 SDK 旧转录能否复用。历史问答和原话查询不把指纹发给模型。
            item = {"record_id": turn["record_id"], "question": turn["question"], "answer": reply["answer"],
                    "sdk_contract": (reply.get("context_management") or {}).get("sdk_contract"),
                    "session": reply["session"],
                    "sources": reply.get("sources", []), "source_scope": reply.get("source_scope"),
                    **({"account_draft": draft, "position_task": reply.get("position_task")} if draft else {}),
                    "position_edit": reply.get("position_edit")}
            if "routing_state" in reply:
                item["focus"] = reply["routing_state"]["stocks"]
                if "recent_stocks" in reply["routing_state"]:
                    item["recent_stocks"] = reply["routing_state"]["recent_stocks"]
                item["position_pending"] = reply["routing_state"].get("position_pending", False)
            history.append(item)
        if branch and history:
            history[-1]["branch_origin"] = {
                "session": origin.get("session"), "sdk_session_id": origin.get("sdk_session_id"),
                "contract": (origin.get("context_management") or {}).get("sdk_contract"),
            } if origin else {}
        return history, (task_snapshot if task_snapshot is not None else tasks), pending

    def tasks(self, chat_id):
        """恢复当前会话最近保存的待办列表。"""
        with closing(sqlite3.connect(self.path)) as db:
            return self._tasks(db, chat_id)

    @staticmethod
    def _tasks(db, chat_id):
        row = db.execute("""SELECT json_extract(reply, '$.tasks') FROM advisor_turns
            WHERE chat_id=? AND json_type(reply, '$.tasks')='array'
            ORDER BY id DESC LIMIT 1""", (chat_id,)).fetchone()
        tasks = json.loads(row[0]) if row else []
        # 点击撤回不伪造新对话，只释放这张卡绑定的待办。
        for task in tasks:
            if task.get("status") == "waiting_confirmation" and db.execute(
                    "SELECT 1 FROM advisor_discarded WHERE session=?", (task.get("last_session"),)).fetchone():
                task["status"] = "waiting_input"
                task.pop("confirmation_kind", None)
        return tasks

    def latest_session(self, chat_id):
        """取得当前会话尾部轮次，防止同时提交两个相互冲突的任务操作。"""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT session FROM advisor_turns WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
        return row[0] if row else None

    def context_summary(self, chat_id):
        """按会话读取上次校验通过的压缩结果。"""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT through_turn, summary FROM advisor_context_summaries WHERE chat_id=?",
                             (chat_id,)).fetchone()
        return {"through_turn": row[0], "summary": row[1]} if row else None

    def sdk_session(self, chat_id):
        """只续接同一会话最近一次成功的 SDK 轮次，失败后用已归档问答重建。"""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""SELECT state, reply FROM advisor_turns
                WHERE chat_id=? AND state != 'pending' ORDER BY id DESC LIMIT 1""", (chat_id,)).fetchone()
        if not row or row[0] != "completed":
            return None
        return json.loads(row[1]).get("sdk_session_id")

    def save_context_summary(self, chat_id, through_turn, summary):
        """只推进压缩边界，原始问答继续保存在历史表中。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                INSERT INTO advisor_context_summaries(chat_id, through_turn, summary) VALUES (?,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET through_turn=excluded.through_turn, summary=excluded.summary
                WHERE excluded.through_turn > advisor_context_summaries.through_turn
            """, (chat_id, through_turn, summary))

    def finish(self, session, state, reply):
        """按逐轮 Trace ID 归档答复或错误，让刷新页面后仍可定位日志。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE advisor_turns SET state=?, reply=? WHERE session=? AND state='pending'",
                       (state, json.dumps(reply, ensure_ascii=False), session))
