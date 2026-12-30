"""用临时专题库核对关键词查找与按编号回读的页码、版本和标的边界。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from finance_agent.agent.deep_research.evidence_search import exact_page_location, search_topic_evidence
from finance_agent.data.repository import RepositoryWriter, read_evidence
from finance_agent.models import EvidenceRecord


def document(key, version, symbol='sh.600000', **payload):
    """模拟同一地址覆盖更正版，只有文件指纹能区分两版。"""
    stamp = '2025-08-20T09:00:00+08:00'
    return EvidenceRecord(
        evidence_id=key, symbol=symbol, kind='document', source_uri='mock:report', source_type='pdf',
        published_at=stamp, available_at=stamp, retrieved_at=stamp, period_end='2025-06-30',
        revision=version, units={}, raw_hash=version * 64, license_note='模拟', quality='synthetic',
        locator=key, payload={'document_id': 'report', **payload})


class TopicEvidenceSearchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'evidence.sqlite'
        self.writer = RepositoryWriter(self.path)
        self.symbol = 'sh.600000'

    def test_same_page_different_versions(self):
        self.writer.add([
            document('old', 'a', read_receipt_id='read:old', physical_page=7, excerpt='单位：元\n应\n收账款 100'),
            document('new', 'b', read_receipt_id='read:new', physical_page=7, excerpt='单位：元\n应收账款 200'),
            document('original', 'a', page_count=18),
            document('revision', 'b', page_count=21),
        ])
        hits = {hit['evidence_id']: hit for hit in search_topic_evidence(self.path, self.symbol, '应收')}
        self.assertEqual(set(hits), {'old', 'new'})
        for key, count in [('old', 18), ('new', 21)]:
            record = read_evidence(self.path, key)
            self.assertEqual(hits[key]['excerpt'], record['payload']['excerpt'])
            self.assertEqual((hits[key]['physical_page'], hits[key]['page_count']), (7, count))
            self.assertEqual(exact_page_location(self.path, self.symbol, record),
                             {'physical_page': 7, 'page_count': count})

    def test_no_borrowed_metadata_or_unread_matches(self):
        self.writer.add([
            document('page', 'b', read_receipt_id='read:p', physical_page=7, excerpt='经营现金流'),
            document('old', 'a', page_count=20, excerpt='经营现金流'),
            document('other', 'b', 'sz.000001', page_count=30),
            document('foreign', 'b', 'sz.000001', read_receipt_id='read:f', physical_page=8, excerpt='经营现金流'),
        ])
        hit, = search_topic_evidence(self.path, self.symbol, '经营现金流')
        self.assertEqual(hit['evidence_id'], 'page')
        self.assertEqual(hit['physical_page'], 7)
        self.assertNotIn('page_count', hit)
        for key in ('old', 'foreign'):
            self.assertEqual(exact_page_location(self.path, self.symbol, read_evidence(self.path, key)), {})
