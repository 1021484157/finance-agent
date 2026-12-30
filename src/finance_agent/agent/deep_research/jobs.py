"""公开专题的请求、预算与后台任务状态。使用聊天库保存草稿和执行回执，不读取证据库。"""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from time import time
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from finance_agent.models import TOPIC_ITEM_LIMIT, Model, StockSymbol, now_iso


def china_today():
    """披露日期用北京时间自然日，获取时间仍保留实际观测时刻。"""
    return datetime.now(timezone(timedelta(hours=8))).date()


class PublicTopicInput(Model):
    """公开单股专题参数；用户持仓、现金及私有文档不属于这个契约。"""
    stock: str = Field(min_length=1, max_length=40, description='已确认的单只 A 股代码或简称')
    public_question: str = Field(min_length=1, max_length=600, description=(
        '结合多轮对话写成可独立理解的公开研究问题，保留关键限定，必要时说明公开研究目的。不得推断或转述私人信息。'))
    period: str = Field(min_length=1, max_length=80, description='待核对的报告期或事件区间；与发布日期截止区分')
    report_period_end: date | None = Field(default=None,
        description='明确指定单个财务报告期时填期末日期，例如半年报填当年6月30日；通用事件专题省略。')
    published_through: date | None = Field(
        description='必传。本次用户明确给出的北京时间发布日期截止日用YYYY-MM-DD；只有用户没有指定截止日时传null，系统采用今天。')
    required_sources: list[Literal['filings', 'announcements']] = Field(min_length=1, max_length=2,
        description='必须尝试的披露目录，只选择本题必要来源')
    allow_web: bool = Field(default=False, description=(
        '是否额外搜索普通网页。查官方公告目录和正式披露原件无需开启。仅限官方、只用正式披露或未要求扩展来源时传 false。'))
    unverified_premise: str = Field(default='', max_length=280,
        description='用户提供待核的公开前提或假设，默认无。资料范围与时间约束填相应字段。')
    deliverables: list[str] = Field(max_length=TOPIC_ITEM_LIMIT, description=(
        '需要原件正文的要求。同一张表的本期、同期、单位、页码列为一项。比对版本须核对各版正文。'
        f'资料截止只做筛选，不另设核对发布日期的任务。若仅问披露日期，此项传空列表，并填 publication_dates_for。两类合计 1 至 {TOPIC_ITEM_LIMIT} 项。'))
    publication_dates_for: list[str] = Field(default_factory=list, max_length=TOPIC_ITEM_LIMIT,
        description='用户明确要求另查披露日时填要查的文件名称。只限定资料截止日不填；金额、原因等内容填 deliverables。')

    @model_validator(mode='after')
    def valid_scope(self):
        if self.published_through and self.published_through > china_today():
            raise ValueError('发布日期截止不能晚于今天')
        for field in (self.stock, self.public_question, self.period,
                      *self.deliverables, *self.publication_dates_for):
            if not field.strip() or len(field) > 600:
                raise ValueError('请提供有界非空的公开专题及交付字段')
        if len(self.required_sources) != len(set(self.required_sources)):
            raise ValueError('必要来源不能重复')
        if not 1 <= len(self.deliverables) + len(self.publication_dates_for) <= TOPIC_ITEM_LIMIT:
            raise ValueError(f'正文要求与披露日期合计须有 1 至 {TOPIC_ITEM_LIMIT} 项')
        if len(set(s.strip() for s in self.publication_dates_for)) != len(self.publication_dates_for):
            raise ValueError('同一文件只需要核对一次披露日期')
        return self


class PublicTopic(PublicTopicInput):
    symbol: StockSymbol
    published_through: date
    # 应用从原始请求确定，提案工具不能自行授权。旧草稿沿用此前的公开证据归档规则。
    allow_wiki_save: bool = Field(default=True, exclude_if=lambda allowed: allowed)


class PublicTopicLimits(Model):
    """一项专题共用一份额度；收尾预留包含在总模型请求数内。"""
    model_requests: int = Field(ge=8, le=100)
    closing_requests: int = Field(ge=3)
    max_spend_usd: str
    timeout_seconds: int = Field(ge=30, le=600)
    source_calls: int = Field(ge=8, le=80)
    documents: int = Field(ge=1, le=5)
    pages_per_pdf: int = Field(ge=1, le=30)
    output_tokens: int = Field(ge=500, le=50_000)

    @model_validator(mode='after')
    def valid_reserve(self):
        if self.closing_requests >= self.model_requests:
            raise ValueError('专题收尾预留须小于总模型请求数')
        return self


class ResearchTaskConflict(ValueError):
    """任务版本变化或同库已经有研究在运行。"""


class AdvisorResearchTasks:
    """同一聊天同一请求最多一个任务；确认和运行状态使用事务绑定。"""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS advisor_research_tasks (
                id TEXT PRIMARY KEY, chat TEXT NOT NULL, origin TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL, version INTEGER NOT NULL, request TEXT NOT NULL,
                result TEXT, lease REAL, updated TEXT NOT NULL)''')

    @staticmethod
    def _view(row):
        stored = json.loads(row[5])
        # 旧草稿的用途未在确认卡展示。读取时丢弃，不拼入公开问题，也不改写历史记录。
        stored['request'].pop('purpose', None)
        return {'id': row[0], 'chat_id': row[1], 'origin': row[2], 'state': row[3], 'version': row[4],
                'request': stored['request'], 'budget': stored['budget'],
                'result': json.loads(row[6]) if row[6] else None, 'updated': row[8]}

    @staticmethod
    def _expire(db):
        # 失去进程的任务只转为中断，绝不重新发起请求或重置账本。
        db.execute('''UPDATE advisor_research_tasks SET state='interrupted', version=version+1, updated=?
            WHERE state IN ('running','cancelling') AND lease < ?''', (now_iso(), time()))

    def propose(self, chat, origin, request, limits):
        """按工具调用所在的原始会话轮次保存公开草稿；草稿不产生外部请求。"""
        body = json.dumps({'request': request.model_dump(mode='json'), 'budget': limits.model_dump()}, ensure_ascii=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            self._expire(db)
            db.execute('''INSERT OR IGNORE INTO advisor_research_tasks VALUES (?, ?, ?, 'proposed', 1, ?, NULL, NULL, ?)''',
                       ('advisor_research_' + uuid4().hex, chat, origin, body, now_iso()))
            row = db.execute('SELECT * FROM advisor_research_tasks WHERE chat=? AND origin=?', (chat, origin)).fetchone()
            return self._view(row)

    def list(self, chat):
        """保留本会话最近 20 条和仍需轮询的专题，按创建顺序倒序返回。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            self._expire(db)
            # 一条记录同时命中两个条件时只返回一次，避免重复渲染和读取检查点。
            rows = db.execute("""
                SELECT * FROM advisor_research_tasks
                WHERE chat=:chat AND (state IN ('running','cancelling') OR rowid IN (
                    SELECT rowid FROM advisor_research_tasks WHERE chat=:chat ORDER BY rowid DESC LIMIT 20
                ))
                ORDER BY rowid DESC
            """, {'chat': chat})
            return [self._view(row) for row in rows]

    def active_briefs(self, chat):
        """只读本会话的草稿和未过期的执行项。中断状态仍由 _expire 写入。"""
        with closing(sqlite3.connect(self.path)) as db:
            return [dict(id=identifier, state=state, question=question) for identifier, state, question in db.execute(
                """SELECT id, state, substr(json_extract(request, '$.request.public_question'), 1, 120)
                   FROM advisor_research_tasks WHERE chat=?
                     AND (state='proposed' OR (state IN ('running','cancelling') AND lease>=?))
                   ORDER BY rowid""", (chat, time()))]

    def get(self, chat, task):
        """按绑定会话、精确 ID 回读，和短目录条数无关。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            self._expire(db)
            row = db.execute('SELECT * FROM advisor_research_tasks WHERE chat=? AND id=?', (chat, task)).fetchone()
            if row is None or db.execute('SELECT 1 FROM advisor_deleted_chats WHERE chat_id=?', (chat,)).fetchone():
                raise LookupError('当前会话没有该专题')
            return self._view(row)

    @staticmethod
    def _running_in(db, chat):
        # 专题全库最多运行一个。删除侧栏中的对话时不能依赖当前页面的最近 20 张卡。
        row = db.execute("SELECT id, version FROM advisor_research_tasks "
                         "WHERE chat=? AND state='running' AND lease>=?", (chat, time())).fetchone()
        return {'task_id': row[0], 'version': row[1]} if row else None

    def running_for_chat(self, chat):
        """只读删除弹窗所需的编号与版本，不取报告、原文或私人消息。"""
        with closing(sqlite3.connect(self.path)) as db:
            return self._running_in(db, chat)

    def cancel_for_trash(self, db, chat, confirmed):
        """在移入最近删除的事务内复核弹窗快照，拒绝误停后启动的研究。"""
        current = self._running_in(db, chat)
        if current != confirmed:
            raise ResearchTaskConflict('研究状态已变化，请重新点击删除并确认。')
        if current:
            self._action_in(db, chat, current['task_id'], current['version'], 'cancel')

    def action(self, chat, task, version, action):
        """原子确认/取消，旧版本或重复点击不启动第二个 SDK 任务。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            return self._action_in(db, chat, task, version, action)

    def _action_in(self, db, chat, task, version, action):
        """由调用方持有写事务，单独取消和删除对话复用相同的状态校验。"""
        self._expire(db)
        row = db.execute('SELECT * FROM advisor_research_tasks WHERE chat=? AND id=?', (chat, task)).fetchone()
        if row is None or db.execute('SELECT 1 FROM advisor_deleted_chats WHERE chat_id=?', (chat,)).fetchone():
            raise LookupError('当前会话没有该专题')
        if row[4] != version:
            raise ResearchTaskConflict('专题已变化，请刷新后查看。')
        if action == 'start' and row[3] == 'proposed':
            if db.execute("SELECT 1 FROM advisor_research_tasks WHERE state IN ('running','cancelling')").fetchone():
                raise ResearchTaskConflict('已有专题在运行，请稍后开始。')
            state = 'running'
        elif action == 'cancel' and row[3] in {'proposed', 'running'}:
            state = 'cancelled' if row[3] == 'proposed' else 'cancelling'
        else:
            raise ResearchTaskConflict('该状态不能执行此操作。')
        lease = time() + self._view(row)['budget']['timeout_seconds'] + 600 if state == 'running' else row[7]
        db.execute('UPDATE advisor_research_tasks SET state=?, version=version+1, lease=?, updated=? WHERE id=?',
                   (state, lease, now_iso(), task))
        return self._view(db.execute('SELECT * FROM advisor_research_tasks WHERE id=?', (task,)).fetchone())

    def finish(self, task, result):
        """仅执行者能完成任务。并发取消保留真实收据，但不把取消标成成功。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''UPDATE advisor_research_tasks SET state=CASE WHEN state='cancelling' THEN 'cancelled' ELSE ? END,
                version=version+1, result=?, updated=? WHERE id=? AND state IN ('running','cancelling')''',
                       (result['state'], json.dumps(result, ensure_ascii=False), now_iso(), task))
