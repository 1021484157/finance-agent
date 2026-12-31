"""用模拟公告与财报片段核对报告引用、实读回执和同版表头。"""
from dataclasses import dataclass
from types import SimpleNamespace
import unittest

from finance_agent.agent.deep_research.report import TopicReportTools
from finance_agent.documents.core import ReadReceipts
from finance_agent.domain.financial_documents import (
    DocumentExtraction, FilingEvidence, find_disclosure_publication, report_period_end,
)
from finance_agent.models import TopicReportCitation


@dataclass
class Sample:
    payload: dict
    period_end: str = '2025-06-30'
    raw_hash: str = 'f' * 64
    retrieved_at: str = '2025-08-20'
    evidence_id: str = ''
    kind: str = 'document'
    available_at: str = ''
    locator: str = ''
    quality: str = ''


class ReportPeriodTests(unittest.TestCase):
    def test_title_identifies_the_period_even_if_publication_is_later(self):
        for title, expected in [('2025年第一季度报告', '2025-03-31'),
                                ('2025 年半年度报告（2025-08-20 披露）', '2025-06-30'),
                                ('2025年三季度报告（更正后）', '2025-09-30'),
                                ('2025年年度报告', '2025-12-31')]:
            with self.subTest(title=title):
                self.assertEqual(report_period_end(title), expected)

    def test_missing_or_ambiguous_period_is_unknown(self):
        for title in (None, '2025年8月20日公告', '2025年半年度报告及2025年第三季度报告'):
            with self.subTest(title=title):
                self.assertIsNone(report_period_end(title))


class DisclosurePublicationTests(unittest.TestCase):
    def setUp(self):
        self.day = '2025-08-20'
        self.item = dict(symbol='sh.600000', document_id='123456', publication_date=self.day, title='模拟半年报',
                         url='https://static.cninfo.com.cn/finalpage/2025-08-20/123456.PDF')
        self.catalog = SimpleNamespace(kind='announcements', symbol=self.item['symbol'], payload={'items': [self.item]},
            source_uri='https://www.cninfo.com.cn/new/fulltextSearch/full?sample', evidence_id='catalog',
            locator='模拟目录', period_end=None, raw_hash='f' * 64)
        self.citation = TopicReportCitation(topic='d1', evidence_id=self.catalog.evidence_id,
            publication=dict(document_id=self.item['document_id'], publication_date=self.day))

    def test_publication_must_match_the_official_entry_by_cutoff(self):
        item, record, reference, day = self.item, self.catalog, self.citation.publication, self.day
        self.assertIs(find_disclosure_publication(record, item['symbol'], reference, day), item)
        self.assertIsNone(find_disclosure_publication(record, item['symbol'], reference, '2025-08-19'))
        for field, value in [('symbol', 'sh.600001'), ('document_id', '123457'),
                             ('publication_date', '2025-08-19'), ('title', ''), ('url', 'https://example.org/test.pdf')]:
            with self.subTest(field=field):
                record.payload = {'items': [{**item, field: value}]}
                self.assertIsNone(find_disclosure_publication(record, item['symbol'], reference, day))
                record.payload['items'].append(item)
                self.assertIs(find_disclosure_publication(record, item['symbol'], reference, day), item)

    def test_publication_cites_the_verified_entry_when_ids_repeat(self):
        """同日同编号的空标题记录不能借用另一条的核验结果。"""
        report = TopicReportTools()
        report.request = SimpleNamespace(symbol=self.catalog.symbol)
        report.topic_request = SimpleNamespace(report_period_end=None)
        report.end = self.day
        valid = self.item
        invalid = dict(valid, title='', url='https://static.cninfo.com.cn/finalpage/2025-08-20/999999.PDF')
        for items in ([invalid, valid], [valid, invalid]):
            with self.subTest(first=items[0]['title']):
                self.catalog.payload['items'] = items
                source, error = report.topic_report_source(
                    self.citation, {'evidence_requirement': 'official_publication'}, self.catalog)
                self.assertIsNone(error)
                self.assertEqual((source['title'], source['href']), (valid['title'], valid['url']))


class FilingEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.receipts = ReadReceipts()
        self.filing = FilingEvidence(self.receipts)
        self.record = Sample({'document_id': 'sample', 'title': '模拟报表', 'publication_date': '2025-08-20'})
        self.amount = self.read(900, '营业收入 120.00 100.00')
        row, = self.amount['candidate_rows']
        self.choice = DocumentExtraction(symbol='sample', document_id='sample',
            selections=[{'metric': 'revenue', 'candidate_id': row['candidate_id']}])

    def read(self, page, text):
        view = self.receipts.issue(self.record, page, 0, text, 1, {'text': text, 'truncated': False})
        self.filing.annotate(self.record, [view], 1)
        return view

    def test_missing_header_then_read_actual_header(self):
        records, problems = self.filing.extract(self.record, self.choice, 1, '2025-08-21')
        self.assertFalse(records)
        self.assertTrue(problems)
        self.read(899, '合并利润表\n单位：万元 币种：人民币\n2025年1-6月 2024年1-6月')
        records, problems = self.filing.extract(self.record, self.choice, 1, '2025-08-21')
        self.assertFalse(problems)
        record, = records
        self.assertEqual(record.available_at, '2025-08-21')
        row = record.payload['rows']['revenue']
        self.assertEqual((row['current_cny'], row['growth_pct']), ('1200000.00', '20.00'))
        self.assertNotIn('candidate_rows', self.receipts[self.amount['read_receipt_id']])

    def test_another_round_cannot_use_the_selected_row(self):
        records, rejected = self.filing.extract(self.record, self.choice, 2, '2025-08-22')
        self.assertFalse(records)
        self.assertTrue(rejected)
        self.assertFalse(self.filing.unverified_fragments(self.record, self.choice, rejected, 2, '2025-08-22'))
