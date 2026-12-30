"""会话公开证据登记。稳定编号只定位已有回执，不授予读取别的会话或写入 Wiki 的权限。"""

from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from finance_agent.memory.wiki import research_source_url


def initialize_citations(db):
    """原聊天库增量建表。全库唯一流水号避免把别的聊天的同号链接到本地资料。"""
    db.execute("""CREATE TABLE IF NOT EXISTS advisor_citations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL, source TEXT NOT NULL, UNIQUE(chat_id, fingerprint))""")
    db.execute("""CREATE TABLE IF NOT EXISTS advisor_citation_turns (
        session TEXT NOT NULL, citation INTEGER NOT NULL, PRIMARY KEY(session, citation))""")


def _fingerprint(source):
    """同一原件经不同时间、版本、定位或笔记权限取得时不可串用；排除可变的展示序号。"""
    fields = ("symbol", "href", "locator", "raw_hash", "evidence_on", "review_from", "observed_at",
              "wiki_note_id", "wiki_note_version", "wiki_read", "task_id", "evidence_id",
              "evidence_kind", "evidence_scope", "excerpt_hash")
    payload = {k: source[k] for k in fields if source.get(k) is not None}
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _id(number):
    return f"S{number:03d}"


def brief(source, *, detail=False):
    """短索引只提供定位。按编号回读才返回当时的摘录，不计为本轮重新读页。"""
    row = {"证据ID": source["citation_id"], "标题": source["title"][:100], "定位": source["locator"][:140],
           "范围": source["evidence_scope"]}
    if source.get("symbol"):
        row["代码"] = source["symbol"]
    if detail:
        row.update(原取证轮次=source["origin_session"], 链接=source["href"])
        if source.get("excerpt"):
            row["当时回执摘录"] = source["excerpt"]
        if source.get("raw_hash"):
            row["原件指纹"] = source["raw_hash"]
    return row


class ChatCitations:
    """只索引公开工具返回的来源，按聊天、取证轮次状态和当前可见性回读。"""

    def __init__(self, path, chat_id, session, allowed):
        self.path, self.chat_id, self.session = path, chat_id, session
        self.allowed = allowed
        self.current = {}  # 工具协议中的本轮整数 → 实际证据。不能反向复用为写入凭据。

    def _visible(self, source):
        try:
            return bool(source.get("title") and source.get("locator") and isinstance(source.get("href"), str)
                        and not re.search(r"[\\\x00-\x1f]", source["href"])
                        and research_source_url(source["href"]) and self.allowed(source))
        except (ValueError, LookupError, OSError):
            return False  # 例如笔记已被撤回。不能因旧索引仍在就绕过当前准入。

    def register(self, entries, *, session=None):
        """同一回执一次提交；只有本轮 pending 和已完成轮的证据可读取。旧聊天只在回读时登记。"""
        origin = session or self.session
        pending = {n: s for n, s in entries.items() if self._visible(s)}
        if not pending:
            return []
        issued = []
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("""SELECT 1 FROM advisor_turns WHERE chat_id=? AND session=?
                    AND (state='completed' OR (session=? AND state='pending'))
                    AND NOT EXISTS(SELECT 1 FROM advisor_deleted_chats WHERE chat_id=?)""",
                    (self.chat_id, origin, self.session, self.chat_id)).fetchone():
                return []
            for number, source in pending.items():
                key = _fingerprint(source)
                db.execute("INSERT OR IGNORE INTO advisor_citations(chat_id,fingerprint,source) VALUES(?,?,?)",
                           (self.chat_id, key, json.dumps(source, ensure_ascii=False)))
                cid, = db.execute("SELECT id FROM advisor_citations WHERE chat_id=? AND fingerprint=?",
                                  (self.chat_id, key)).fetchone()
                db.execute("INSERT OR IGNORE INTO advisor_citation_turns VALUES(?,?)", (origin, cid))
                result = dict(source, citation_id=_id(cid))
                if not session:
                    self.current[number] = result
                issued.append(result)
        return issued

    def _read(self, *, identifier=None, session=None, limit=8):
        """查找历史身份时同时核对取证回执，失败、中断、已删除或跨聊天记录不可见。"""
        sql = """SELECT c.id, c.source, t.session FROM advisor_turns t
                 JOIN advisor_citation_turns r ON r.session=t.session
                 JOIN advisor_citations c ON c.id=r.citation AND c.chat_id=t.chat_id
                 WHERE t.chat_id=? AND (t.state='completed' OR (t.session=? AND t.state='pending'))
                 AND NOT EXISTS(SELECT 1 FROM advisor_deleted_chats WHERE chat_id=t.chat_id)"""
        args = [self.chat_id, self.session]
        if identifier is not None:
            if not isinstance(identifier, str) or not re.fullmatch(r"S[0-9]{3,18}", identifier):
                return []
            if identifier != _id(int(identifier[1:])):
                return []
            sql += " AND c.id=?"
            args.append(int(identifier[1:]))
        if session:
            sql += " AND t.session=?"
            args.append(session)
        found = {}
        with closing(sqlite3.connect(self.path)) as db:
            for cid, raw, origin in db.execute(sql + " ORDER BY t.id DESC, c.id DESC", args):
                if cid in found:
                    continue
                source = json.loads(raw)
                if self._visible(source):
                    source.setdefault("origin_session", origin)
                    found[cid] = dict(source, citation_id=_id(cid), historical=True, research_evidence=False)
                    if len(found) == limit:
                        break
        return list(found.values())

    def lookup(self, identifier):
        """按精确 ID 回读；未知和无权访问对外使用相同信号。"""
        rows = self._read(identifier=identifier, limit=1)
        if not rows:
            raise ValueError("未找到本会话可用的证据，请核对编号、日期和版本。")
        return rows[0]

    def recovery(self):
        """只在 SDK 丢失转录或压缩后补一个短窗口，未列项仍可按原轮次或 ID 读取。"""
        return [brief(s) for s in self._read(limit=6)]

    def for_turn(self, turn):
        """旧记录不推断当时未交付的来源，显式回读时只登记其实际引用。"""
        origin = turn["session"]
        rows = self._read(session=origin)
        if turn.get("source_scope") == "cited":
            ids = {s["citation_id"] for s in rows}
            legacy = {}
            for index, s in enumerate(turn.get("sources", [])):
                if not (cid := s.get("citation_id")):
                    legacy[index] = dict(s, evidence_scope="旧答复引用定位，未重读原件")
                elif cid not in ids:
                    try:
                        rows.append(self.lookup(cid))
                    except ValueError:
                        continue
            if legacy:
                rows.extend(self.register(legacy, session=origin))
        return list({s["citation_id"]: brief(s) for s in rows}.values())[:8]
