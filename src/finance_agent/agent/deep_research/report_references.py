"""公开专题的短引用目录。仅索引已交付片段，不补读原文，不自动替模型选证据。"""
import re

from finance_agent.models import TopicFindingSubmission


# 表名、单位与次页的数字列仅用于提出跨页候选。是否同表、是否支持本段仍要读原文。
_HEADING = re.compile(r'^(?:合并|母公司)(?:资产负债表|利润表|现金流量表|所有者权益变动表)$'
                      r'|^(?:[（(]\d+[)）][.、]?)?[\u4e00-\u9fff]{2,24}变动情况$', re.M)
_COLUMNS = re.compile(r'\d[\d,]*\.\d+\s+[-−]?\d[\d,]*\.\d+')


def whole_page(page):
    return page.get('offset') == 0 and page.get('next_offset') is None and not page.get('page_text_truncated')


def table_candidate(first, second):
    """仅对完整、连续的两页给出候选。次页先出现新表头时不配对。"""
    if not all(whole_page(p) for p in (first, second)):
        return None
    text = re.sub(r'[ \t]', '', first['text'])
    titles = list(_HEADING.finditer(text))
    if not titles or not re.search(r'单位[:：]', text[titles[-1].end():]):
        return None
    next_title = next((i for i, line in enumerate(second['text'].splitlines())
                       if _HEADING.fullmatch(''.join(line.split()))), None)
    lead = '\n'.join(second['text'].splitlines()[:next_title])
    if _COLUMNS.search(lead):
        return titles[-1][0]


class ReportReferences:
    """编号随本专题存活。只追加映射，倒序阅读或补读不会改变先前编号的含义。"""

    def __init__(self):
        self._ids = {}

    def catalog(self, collection, pending=()):
        """沿用原文可见性和版本检查。回包构造阶段可预分配，提交时须已实际交付。"""
        eligible = collection.delivered_pages.union(pending)
        refs, full = {}, {}
        for pos in collection._read_positions():
            rid, eid = pos['read_receipt_id'], pos['evidence_id']
            if rid not in eligible or not eid:
                continue
            rec = collection.records[eid]
            page = collection.document_access.receipts[rid]
            if (not rec.is_read_original_fragment or rec.payload.get('read_receipt_id') != rid
                    or rec.payload.get('physical_page') != page['page'] or rec.payload.get('excerpt') != page['text']):
                continue
            ids = (eid,)
            key = self._ids.setdefault(ids, f'P{len(self._ids)+1:02d}')
            refs[key] = (ids, '实读片段')
            if whole_page(page):
                version = (rec.raw_hash, pos['document_id'], rec.source_uri, rec.period_end)
                full.setdefault((version, pos['page']), (eid, page))
        for (version, number), (eid, page) in full.items():
            following = full.get((version, number+1))
            if following and (label := table_candidate(page, following[1])):
                ids = (eid, following[0])
                key = self._ids.setdefault(ids, f'E{len(self._ids)+1:02d}')
                refs[key] = (ids, label)
        return refs

    def by_page(self, collection, pending=()):
        """目录和读页使用相同短号，跨页组同时标在两端，显示实际物理页。"""
        result = {}
        for key, (ids, label) in self.catalog(collection, pending).items():
            for eid in ids:
                hints = result.setdefault(eid, {})
                hints[key] = (label if len(ids) == 1 else
                              label + ' · ' + '–'.join(str(collection.records[i].payload['physical_page']) for i in ids))
        return result


def resolve_findings(value, refs):
    """先展开到原件，再用原 Schema 核验段内上限。旧长编号继续使用原校验路径。"""
    data = value.model_dump()
    for item in data['findings']:
        resolved = {}
        for key in item['evidence_ids']:
            # 未签发编号保留到实读校验，同批指出错号、混版和错引；不猜测相近编号。
            resolved.update(dict.fromkeys(refs[key][0] if key in refs else (key,)))
        item['evidence_ids'] = list(resolved)
    return TopicFindingSubmission.model_validate(data)


def reference_numbers(findings, refs, citations, final_numbers):
    """短号按输入首次出现计数。将展示和附带笔记都映射到去重后的真实引用号。"""
    raw = {c.evidence_id: final_numbers[i] for i, c in enumerate(citations, 1)}
    keys = dict.fromkeys(key for item in findings for key in item['evidence_ids'])

    def members(key):
        return refs[key][0] if key in refs else (key,)

    numbers = {i: list(dict.fromkeys(raw[eid] for eid in members(key))) for i, key in enumerate(keys, 1)}
    # 两个单页号也可能恰好引用同一对原页。只合并整段完全匹配的显示入口，不补页，不改笔记序号。
    selected = {tuple(dict.fromkeys(eid for key in item['evidence_ids'] for eid in members(key)))
                for item in findings}
    groups = [dict(id=key, numbers=[raw[eid] for eid in ids], label=label)
              for key, (ids, label) in refs.items() if len(ids) > 1 and ids in selected]
    return numbers, groups
