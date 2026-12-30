"""写入标准化证据与读取索引；公开证据库不保存账户凭据。"""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
from finance_agent.models import EvidenceRecord


def read_evidence(path: Path, evidence_id: str):
    """只按精确 ID 回读已提交的证据；不存在的库不创建空文件。"""
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        row = db.execute('SELECT body FROM evidence WHERE id=?', (evidence_id,)).fetchone()
        return json.loads(row[0]) if row else None


def public_evidence_rows(path: Path, symbol: str):
    """枚举已提交的同标的候选证据，目录元数据不进入正文检索。"""
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for body, in db.execute("SELECT body FROM evidence WHERE symbol=? AND kind IN ('document','business','risk','announcements','financial')",
                                (symbol,)):
            yield json.loads(body)


class RepositoryWriter:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS evidence (id TEXT PRIMARY KEY, symbol TEXT, kind TEXT, body TEXT)")

    def add(self, records: list[EvidenceRecord]) -> None:
        """批量写入标准化公开证据，不保存账户信息。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            for record in records:
                body = json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True)
                existing = db.execute("SELECT body FROM evidence WHERE id=?", (record.evidence_id,)).fetchone()
                if existing and existing[0] != body:
                    raise ValueError("Evidence ID collision; records cannot be overwritten")
                if not existing:
                    db.execute("INSERT INTO evidence VALUES (?,?,?,?)", (record.evidence_id, record.symbol, record.kind, body))

