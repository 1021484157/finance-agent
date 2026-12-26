"""用内存生成的 PDF 核对定点读取、扫描、版本和回执边界。无网络、模型或行情依赖。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject as Name

from finance_agent.documents.core import DocumentPageLimit, DocumentReadError, DocumentSettings
from finance_agent.documents.pdf import DocumentAccess


def sample_pdf(folder, count=1000, target=900, label='Library catalog'):
    """只在目标页及首页放可检索文字，同一逻辑编号可以有不同版本。"""
    writer = PdfWriter()
    font = DictionaryObject({Name('/Type'): Name('/Font'), Name('/Subtype'): Name('/Type1'),
                             Name('/BaseFont'): Name('/Helvetica')})
    for n in range(1, count + 1):
        page = writer.add_blank_page(612, 792)
        if n not in (1, target):
            continue
        text = label + ' ' + 'a' * 260 if n == target else 'Introduction'
        page[Name('/Resources')] = DictionaryObject({Name('/Font'): DictionaryObject({Name('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F1 12 Tf 30 740 Td ({text}) Tj ET'.encode('ascii'))
        page.replace_contents(stream)
    writer.add_outline_item('Reference', target - 1)
    buffer = BytesIO()
    writer.write(buffer)
    raw = buffer.getvalue()
    digest = sha256(raw).hexdigest()
    (folder / (digest + '.pdf')).write_bytes(raw)
    return SimpleNamespace(raw_hash=digest, payload={'document_id': 'manual'})


class DocumentReadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.doc = sample_pdf(cls.folder)

    def reader(self, **limits):
        return DocumentAccess(self.folder, DocumentSettings(**limits), page_chars=6000)

    def test_bookmark_and_direct_read_do_not_scan_prefix(self):
        reader = self.reader(read_chunk_chars=200)
        meta = reader.structure(self.doc)
        self.assertEqual((meta['total_pages'], meta['bookmarks'][0]['page']), (1000, 900))
        self.assertEqual(reader.indexes[self.doc.raw_hash]['indexed_pages'], 0)
        result = reader.read(self.doc, [900], 0, 1)
        self.assertEqual(result['indexed_pages'], 1)
        self.assertNotIn('read_header_contexts', result)
        page = result['pages'][0]
        self.assertNotIn('candidate_rows', page)
        self.assertTrue(page['text'].startswith('Library catalog'))
        self.assertEqual(page['next_offset'], 200)
        self.assertEqual(reader.read(self.doc, [900], 0, 1), result)
        self.assertEqual(len(reader.receipts), 1)
        tail = reader.read(self.doc, [900], page['next_offset'], 1)
        self.assertEqual(tail['indexed_pages'], 1)
        self.assertIsNone(tail['pages'][0]['next_offset'])
        self.assertEqual(reader.structure(self.doc)['remaining_scan_pages'], 600)

    def test_search_is_bounded_and_preserves_physical_page_numbers(self):
        reader = self.reader()
        hits = reader.search(self.doc, 'Library', start_page=890, end_page=910)
        self.assertEqual(hits['indexed_pages'], 21)
        self.assertEqual(hits['text_pages'], 1)
        self.assertFalse(hits['range_complete'])
        self.assertEqual([r['page'] for r in hits['matches']], [900])
        self.assertTrue(hits['index_truncated'])
        self.assertFalse(reader.search(self.doc, 'Library', start_page=1, end_page=12)['matches'])
        self.assertFalse(reader.receipts)
        prior = reader.indexes[self.doc.raw_hash]['indexed_pages']
        self.assertEqual(reader.read(self.doc, [900], 0, 1)['indexed_pages'], prior)

    def test_summary_does_not_mix_late_bookmark_or_cached_text_into_prefix(self):
        reader = self.reader(max_index_pages=6)
        reader.read(self.doc, [900], 0, 1)
        self.assertFalse(reader.search(self.doc, 'Library')['matches'])
        view = reader.summary(self.doc, [], 0)
        self.assertTrue(view['partial'])
        self.assertEqual((view['indexed_pages'], view['unindexed_pages']), (6, 994))
        self.assertTrue(all(row['end_page'] <= 6 for row in view['sections']))
        self.assertNotIn('Reference', str(view['chapters']))
        self.assertEqual(reader.structure(self.doc)['bookmarks'][0]['page'], 900)

    def test_moving_window_does_not_reset_budget_or_hide_cached_hits(self):
        reader = self.reader(max_index_pages=3, max_read_pages_per_document=1)
        reader.search(self.doc, 'Missing', start_page=1, end_page=2)
        limited = reader.search(self.doc, 'Library', start_page=899, end_page=901)
        self.assertEqual(limited['remaining_scan_pages'], 0)
        self.assertEqual(limited['indexed_pages'], 1)
        self.assertFalse(limited['range_complete'])
        self.assertFalse(reader.receipts)
        reader.read(self.doc, [900], 0, 1)
        again = reader.search(self.doc, 'Library', start_page=899, end_page=901)
        self.assertEqual(again['indexed_pages'], 2)
        self.assertEqual(again['matches'][0]['page'], 900)
        with self.assertRaises(DocumentPageLimit):
            reader.read(self.doc, [1], 0, 1)
        self.assertEqual(len(reader.receipts), 1)

    def test_invalid_ranges_and_pages_leave_no_receipts(self):
        reader = self.reader()
        for low, high in [(0, 1), (True, 1), (2, 1), (1, 601), (999, 1001), (1001, None)]:
            with self.subTest(low=low, high=high), self.assertRaises(DocumentReadError):
                reader.search(self.doc, 'a', start_page=low, end_page=high)
        for pages in [[0], [True], [900, 900], [1001], [1, 2, 3]]:
            with self.subTest(pages=pages), self.assertRaises(DocumentReadError):
                reader.read(self.doc, pages, 0, 1)
        self.assertFalse(reader.receipts)
        self.assertEqual(reader.indexes[self.doc.raw_hash]['indexed_pages'], 0)
        self.assertEqual(reader.read(self.doc, [1000], 0, 1)['pages'][0]['page'], 1000)

    def test_failed_direct_read_does_not_fill_search_cache_for_free(self):
        reader = self.reader(max_index_pages=1)
        reader.search(self.doc, 'Introduction')
        with self.assertRaises(DocumentReadError):
            reader.read(self.doc, [900, 1], 50, 1)
        self.assertFalse(reader.receipts)
        self.assertFalse(reader.search(self.doc, 'Library', start_page=900)['matches'])
        self.assertTrue(reader.search(self.doc, 'Introduction')['matches'])
        self.assertTrue(reader.read(self.doc, [900], 0, 1)['pages'][0]['text'])

    def test_receipts_belong_to_the_version_and_round(self):
        reader = self.reader()
        first = sample_pdf(self.folder, 3, 2, 'Original')
        second = sample_pdf(self.folder, 3, 2, 'Revised')
        key = reader.read(first, [2], 0, 1)['pages'][0]['read_receipt_id']
        self.assertNotEqual(key, reader.read(second, [2], 0, 1)['pages'][0]['read_receipt_id'])
        for doc, rnd in [(second, 1), (first, 2)]:
            with self.assertRaises(ValueError):
                reader.receipts.checked(key, doc, rnd)
        self.assertTrue(reader.receipts.checked(key, first, 1)['text'].startswith('Original'))

    def test_aliases_are_supplied_by_the_caller(self):
        self.assertEqual(DocumentSettings().search_query_aliases, {})
        reader = self.reader(search_query_aliases={'manual': ['catalog']})
        result = reader.search(self.doc, 'manual', start_page=900, end_page=900)
        self.assertTrue(result['alias_fallback_used'])
        self.assertEqual(result['matches'][0]['page'], 900)
        self.assertFalse(reader.receipts)

    def test_fingerprint_is_checked_before_reading(self):
        doc = sample_pdf(self.folder, 2, 2, 'Do not trust')
        (self.folder / (doc.raw_hash + '.pdf')).write_bytes(b'changed')
        reader = self.reader()
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            reader.read(doc, [2], 0, 1)
        self.assertFalse(reader.receipts)
