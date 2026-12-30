"""模拟会话验证删除与取消共用一个事务，不依赖模型或网络。"""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from finance_agent.agent.deep_research.jobs import (
    AdvisorResearchTasks, PublicTopic, PublicTopicLimits, ResearchTaskConflict,
)
from finance_agent.memory.history import AdvisorHistory, ChatBusyError


class TopicTrashTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.history = AdvisorHistory(Path(folder.name) / 'history.sqlite')
        self.tasks = AdvisorResearchTasks(self.history.path)
        self.chat = 'a' * 32
        self.history.begin(self.chat, 'first', '核对半年报')
        self.history.finish('first', 'completed', {'session': 'first', 'answer': '待确认'})
        self.scope = PublicTopic(symbol='sh.600000', stock='模拟股份', public_question='核对半年报营业收入',
                                 period='2025 年上半年', published_through='2025-08-31',
                                 required_sources=['filings'], deliverables=['营业收入'])
        self.limits = PublicTopicLimits(model_requests=8, closing_requests=3, max_spend_usd='1',
                                        timeout_seconds=60, source_calls=8, documents=1, pages_per_pdf=2,
                                        output_tokens=1000)
        self.task = self.tasks.propose(self.chat, 'first', self.scope, self.limits)['id']

    def trash(self, confirmed=None):
        self.history.set_deleted(self.chat, True,
                                 before_delete=lambda db: self.tasks.cancel_for_trash(db, self.chat, confirmed))

    def test_active_briefs_filter_expired_jobs_without_writing(self):
        """到期瞬间仍有效，过期只从待办隐藏。草稿无执行期限，照常保留。"""
        task = self.task
        with closing(sqlite3.connect(self.history.path)) as db:
            for state in ('running', 'cancelling'):
                self.tasks.action(self.chat, task, 1, 'start')
                if state == 'cancelling':
                    self.tasks.action(self.chat, task, 2, 'cancel')
                draft = self.tasks.propose(self.chat, state, self.scope, self.limits)['id']
                lease, = db.execute('SELECT lease FROM advisor_research_tasks WHERE id=?', (task,)).fetchone()
                version = db.execute('PRAGMA data_version').fetchone()
                with patch('finance_agent.agent.deep_research.jobs.time', return_value=lease):
                    briefs = self.tasks.active_briefs(self.chat)
                    self.assertEqual([(b['id'], b['state']) for b in briefs], [(task, state), (draft, 'proposed')])
                    self.assertEqual(self.tasks.active_briefs('b' * 32), [])
                with patch('finance_agent.agent.deep_research.jobs.time', return_value=lease + 1):
                    with self.subTest(state=state):
                        self.assertEqual(self.tasks.active_briefs(self.chat), briefs[1:])
                    self.assertEqual(db.execute('PRAGMA data_version').fetchone(), version)
                    self.assertEqual(self.tasks.get(self.chat, task)['state'], 'interrupted')
                task = draft

    def test_active_card_survives_recent_window_without_duplicates(self):
        """运行和取消中的专题须能操作或刷新，结束后恢复最近 20 条的范围。"""
        running = self.tasks.action(self.chat, self.task, 1, 'start')
        other = 'b' * 32
        recent = []
        for i in range(21):
            draft = self.tasks.propose(self.chat, f'new-{i}', self.scope, self.limits)
            recent.insert(0, draft['id'])
            if len(recent) >= 19:
                with self.subTest(newer=len(recent)):
                    cards = self.tasks.list(self.chat)
                    self.assertEqual([c['id'] for c in cards], recent[:20] + [self.task])
                    self.assertEqual(cards[-1], running)
        self.assertEqual(self.tasks.list(other), [])
        stopping = self.tasks.action(self.chat, self.task, running['version'], 'cancel')
        self.assertEqual(stopping['state'], 'cancelling')
        cards = self.tasks.list(self.chat)
        self.assertEqual([c['id'] for c in cards], recent[:20] + [self.task])
        self.assertEqual(cards[-1], stopping)
        self.assertEqual(self.tasks.list(other), [])
        self.tasks.finish(self.task, {'state': 'finished'})
        self.assertEqual([c['id'] for c in self.tasks.list(self.chat)], recent[:20])
        self.assertEqual(self.tasks.get(self.chat, self.task)['state'], 'cancelled')

    def test_only_running_research_requires_confirmation(self):
        self.assertIsNone(self.tasks.running_for_chat(self.chat))
        self.trash()
        self.assertRaises(LookupError, self.tasks.action, self.chat, self.task, 1, 'start')
        self.history.set_deleted(self.chat, False)
        self.tasks.action(self.chat, self.task, 1, 'start')
        self.assertRaises(ResearchTaskConflict, self.trash)
        self.assertIsNone(self.tasks.running_for_chat('b' * 32))
        for n in range(20):
            self.tasks.propose(self.chat, str(n), self.scope, self.limits)
        confirmed = self.tasks.running_for_chat(self.chat)
        self.assertEqual(confirmed, {'task_id': self.task, 'version': 2})
        self.trash(confirmed)
        self.assertTrue(self.history.is_deleted(self.chat))
        self.history.set_deleted(self.chat, False)
        self.assertEqual(self.tasks.get(self.chat, self.task)['state'], 'cancelling')
        self.tasks.finish(self.task, {'state': 'finished'})
        self.assertEqual(self.tasks.get(self.chat, self.task)['state'], 'cancelled')

    def test_stale_confirmation_keeps_new_task_and_chat(self):
        self.tasks.action(self.chat, self.task, 1, 'start')
        old = self.tasks.running_for_chat(self.chat)
        self.assertRaises(ResearchTaskConflict, self.trash, dict(old, version=1))
        self.tasks.finish(self.task, {'state': 'finished'})
        self.assertRaises(ResearchTaskConflict, self.trash, old)
        other = self.tasks.propose(self.chat, 'other', self.scope, self.limits)['id']
        self.tasks.action(self.chat, other, 1, 'start')
        self.assertRaises(ResearchTaskConflict, self.trash, old)
        self.assertEqual(self.tasks.get(self.chat, other)['state'], 'running')

    def test_busy_chat_and_failed_move_leave_research_running(self):
        self.tasks.action(self.chat, self.task, 1, 'start')
        confirmed = self.tasks.running_for_chat(self.chat)
        self.history.begin(self.chat, 'second', '再核对应收账款')
        self.assertRaises(ChatBusyError, self.trash, confirmed)
        self.history.finish('second', 'completed', {'session': 'second'})
        with closing(sqlite3.connect(self.history.path)) as db, db:
            db.execute("CREATE TRIGGER reject_trash BEFORE INSERT ON advisor_deleted_chats "
                       "BEGIN SELECT RAISE(ABORT, '模拟写入失败'); END")
        self.assertRaises(sqlite3.IntegrityError, self.trash, confirmed)
        self.assertFalse(self.history.is_deleted(self.chat))
        self.assertEqual(self.tasks.running_for_chat(self.chat), confirmed)
