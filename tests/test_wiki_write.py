"""用临时目录和模拟披露验证两个入口共享的研究记忆协议，无需模型或行情服务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from finance_agent.memory.wiki import AdvisorWiki, attachment_receipt, wiki_action
from test_document_reading import sample_pdf


class WikiWriteTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.wiki = AdvisorWiki(Path(folder.name), use_vectors=False)
        self.chat = "20260101T000000Z_advisor_" + "0" * 8
        self.task = "advisor_research_" + "a" * 32
        self.scope = dict(stock="模拟公司", symbol="sh.600000", public_question="经营现金流",
                          published_through="2026-05-01", report_period_end="2026-03-31")
        self.first = dict(title="模拟季报", href="https://example.org/test.pdf#page=9",
                          locator="PDF page 9", published_at="2026-04-10", raw_hash="a" * 64,
                          evidence_id="sample:first", verified_excerpt="经营现金流为正。")
        self.second = dict(self.first, evidence_id="sample:second", verified_excerpt="部分应收款尚未回收。")
        self.report = dict(report_id="example", status="complete", symbol=self.scope["symbol"],
                           gaps=[], sources=[self.first])
        self.create = dict(action="create", finding="经营现金流为正。", analysis="回款情况仍需观察。",
                           next_check="核对下一期应收账款。", source_numbers=[1])

    def start(self):
        saved, status = self.wiki.save_topic_report(self.task, self.scope, self.report, judgment=self.create)
        self.assertEqual(status, "created")
        return saved

    def update(self, old, report, **changes):
        draft = dict(self.create, action="update", note_id=old["id"], expected_version=old["saved_at"])
        return self.wiki.save_topic_report(self.task, self.scope, report, judgment={**draft, **changes},
                                           note_reads={(old["id"], old["saved_at"])})

    def test_same_page_increment_then_same_evidence_reinterpretation(self):
        old = self.start()
        both = dict(self.report, sources=[self.first, self.second])
        delta = dict(finding="经营现金流为正，部分应收款尚未回收。", source_numbers=[1, 2])
        revised, status = self.update(old, both, **delta)
        self.assertEqual(status, "updated")
        self.assertEqual(len(revised["sources"]), 2)
        claims = [dict(notes=[dict(id=revised["id"], version=revised["saved_at"])], sources=[])]
        leaves = self.wiki.synthesis_sources(dict(symbol=old["symbol"], claims=claims))
        self.assertEqual([s["verified_excerpt"] for s in leaves],
                         [self.first["verified_excerpt"], self.second["verified_excerpt"]])
        self.assertEqual(self.update(old, both, **delta)[1], "unchanged")
        revised_again, status = self.update(revised, both, analysis="现金流为正不足以判断账款已全部回收。", **delta)
        self.assertEqual(status, "updated")
        self.assertEqual([v["saved_at"] for v in revised_again["revisions"]], [revised["saved_at"], old["saved_at"]])
        self.assertEqual(self.wiki.note_at(revised_again, version=old["saved_at"])["sources"], old["sources"])

    def test_new_page_can_be_skipped_and_no_fallback_excerpt(self):
        old = self.start()
        other = dict(self.report, sources=[dict(self.first, href="https://example.org/test.pdf#page=10")])
        for choice in (None, {"action": "skip"}):
            self.assertIsNone(self.wiki.save_topic_report(self.task, self.scope, other, judgment=choice))
        self.assertEqual(self.wiki.research_note(old["id"]), old)
        self.assertEqual(wiki_action({"action": "skip"}), "skip")

    def test_identifier_alone_or_unread_version_cannot_authorize(self):
        old = self.start()
        params = dict(action="update", note_id=old["id"], expected_version=old["saved_at"])
        cases = [dict(action="skip", note_id=old["id"]), dict(params, action="create"),
                 dict(action="update", note_id=old["id"]), params, dict(action="invalid")]
        for item in cases:
            with self.subTest(item=item), self.assertRaises(ValueError):
                wiki_action(item, note_reads=set())
        with self.assertRaises(ValueError):
            self.wiki.save_research_note(dict(self.create, symbol=old["symbol"]), self.chat, old["id"])

    def test_same_title_is_not_permission_and_stale_update_cannot_win(self):
        old = self.start()
        with self.assertRaises(ValueError):
            self.wiki.save_topic_report(self.task, self.scope, self.report,
                                        judgment=dict(self.create, analysis="未经授权的替换。"))
        new, _ = self.update(old, self.report, next_check="再核对坏账准备。")
        with self.assertRaises(ValueError):
            self.update(old, self.report, next_check="过期的更新。")
        self.assertEqual(self.wiki.research_note(old["id"]), new)

    def test_chat_and_topic_share_an_id_and_do_not_share_unread_sources(self):
        old = self.start()
        chat_note = dict(symbol=old["symbol"], stock=old["stock"], title=old["title"], finding="经营现金流为正。",
                         analysis="仍需核对原因。", next_check="跟踪回款。",
                         sources=[dict(self.first, research_kind="filing", review_from="2026-04-11",
                                       evidence_on="2026-03-31")])
        new, status = self.wiki.save_research_note(chat_note, self.chat, old["id"], expected_version=old["saved_at"])
        self.assertEqual(status, "updated")
        notes = self.wiki.research_notes(symbols={old["symbol"]}, published_through="2026-05-01")
        self.assertEqual(self.wiki.topic_sources(notes, "2026-05-01"), [])
        hint, = self.wiki.topic_note_hints(notes, "2026-05-01")
        self.assertEqual((hint["note_id"], hint["version"]), (old["id"], new["saved_at"]))
        self.assertNotIn("revisions", hint)
        with self.assertRaises(ValueError):
            self.update(new, self.report)
        report = dict(self.report, sources=[dict(self.first, published_at="2026-04-12")])
        last, status = self.update(new, report, analysis="本期收款有所改善。")
        self.assertEqual((status, last["id"], len(last["revisions"])), ("updated", old["id"], 2))

    def test_edited_deleted_and_read_only_notes_are_protected(self):
        old = self.start()
        readonly = AdvisorWiki(self.wiki.root, read_only=True)
        with self.assertRaises(ValueError):
            readonly.manage_note(old["id"], "trash", old["saved_at"])
        with self.assertRaisesRegex(ValueError, "只读"):
            readonly.save("0" * 32, self.chat, "模拟原件", [], None, None)
        with self.assertRaises(ValueError):
            readonly.save_topic_report(self.task, self.scope, self.report, judgment=self.create)
        self.wiki.manage_note(old["id"], "trash", old["saved_at"])
        with self.assertRaises(ValueError):
            self.update(old, self.report, next_check="不得写入回收站。")
        trashed = self.wiki.research_note(old["id"], include_deleted=True)
        self.wiki.manage_note(old["id"], "restore", trashed["modified_at"])
        restored = self.wiki.research_note(old["id"])
        self.wiki.manage_note(old["id"], "edit", restored["modified_at"],
                              dict(title=old["title"], finding="手动校对。", analysis="保留。",
                                   next_check="复查。", review_on=""))
        edited = self.wiki.research_note(old["id"])
        with self.assertRaises(ValueError):
            self.update(edited, self.report)
        self.assertEqual(self.wiki.topic_note_hints(self.wiki.research_notes(), "2026-05-01"), [])

    def test_public_snapshot_is_scoped(self):
        self.start()
        note, = self.wiki.research_notes()
        for cutoff in ("2026-04-09", "2026-12-31"):
            self.assertEqual(self.wiki.topic_note_hints([note], cutoff), [])
        for change in ({"wiki_state": "review"}, {"editor": "user"},
                       {"sources": [dict(note["sources"][0], href="/api/wiki/pdf/local")]}):
            self.assertEqual(self.wiki.topic_note_hints([dict(note, **change)], "2026-05-01"), [])

    def test_pdf_recall_checks_contents_even_with_same_display_name(self):
        """同名原件独立读取。错版时只允许查看索引，不能按旧编号读页、下载或继续归档。"""
        chat_id = "a" * 32
        folder = self.wiki.root / "inputs" / chat_id
        folder.mkdir(parents=True)
        receipts = []
        for label in ("Edition A", "Edition B"):
            digest = sample_pdf(folder, 1, 1, label).raw_hash
            receipts.append(attachment_receipt({"id": digest, "name": "demo.pdf", "pages": 1},
                                               {"片段": [{"页码": 1, "文本": label}]}))
        args = (chat_id, self.chat, "对照同名原件。", receipts, folder.parent, None)
        self.wiki.save(*args)
        a, b = [item["id"] for item in receipts]
        for key, label in ((a, "Edition A"), (b, "Edition B")):
            self.assertIn(label, self.wiki.recall(key, [1])["本轮读取原页"][0]["文本"])
        self.wiki.pdf(a).write_bytes(self.wiki.pdf(b).read_bytes())
        self.assertEqual(self.wiki.recall(a)["文档"]["id"], a)
        with self.assertRaisesRegex(ValueError, "指纹"):
            self.wiki.recall(a, [1])
        with self.assertRaisesRegex(ValueError, "指纹"):
            self.wiki.pdf_bytes(a)
        with self.assertRaisesRegex(ValueError, "指纹"):
            self.wiki.save(*args)
        self.assertEqual(self.wiki.pdf_bytes(b), (folder / (b + ".pdf")).read_bytes())

    def test_correction_cannot_outlive_its_read_versions(self):
        """提交到真正保存之间，来源笔记有改动或进入回收站都要停止写入。"""
        old = self.start()
        frozen = {"id": old["id"], "version": old["saved_at"], "evidence_id": self.first["evidence_id"]}
        new, _ = self.update(old, self.report, analysis="补充了对回款时点的说明。")
        pending = dict(old, title="新的对照判断")
        with self.assertRaisesRegex(ValueError, "更正依据"):
            self.wiki.save_research_note(pending, self.chat, correction_reads=[frozen])
        self.wiki.manage_note(new["id"], "trash", new["saved_at"])
        with self.assertRaisesRegex(ValueError, "更正依据"):
            self.wiki.save_research_note(pending, self.chat, correction_reads=[dict(frozen, version=new["saved_at"])])
        self.assertEqual(self.wiki.research_notes(), [])
