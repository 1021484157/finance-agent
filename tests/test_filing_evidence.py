"""纯合成财报片段。核验需要真实回执和同版表头，金额来自模型选定的两列。"""
from dataclasses import dataclass
import unittest

from finance_agent.documents.core import ReadReceipts
from finance_agent.domain.financial_documents import DocumentExtraction, FilingEvidence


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
