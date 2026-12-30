"""在单个专题的已归档证据中检索片段，按标的和财报版本核对原页位置。"""

import re

from finance_agent.data.repository import public_evidence_rows


def _match_passage(excerpt, score, limit=900):
    """在同一已读片段内为跨行术语补上下文，保留邻近原表的名称与单位。"""
    lines = excerpt.splitlines(keepends=True)
    best, start, end = (0, 0), 0, 0
    for i in range(len(lines)):
        # 先比较同一短窗口命中的字词数。并列优先短窗口，避免附带不相关的下一项。
        for width in range(1, min(3, len(lines) - i) + 1):
            text = "".join(lines[i:i+width])
            compact = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
            rank = (score(compact), -width)
            if rank > best:
                best, start, end = rank, i, i + width
    if not best[0]:
        return 0, ""
    left = max(0, start - 1)
    for i in range(start, max(-1, start - 15), -1):
        if re.search(r"单位\s*[:：]", lines[i]):
            # 单位常位于表名和期间之后。只能取同一证据编号，不能拼接别页或别的版本。
            left = max(0, i - 2)
            break
    # 查的是表名时单位可能在后两行，连列名一起返回。匹配数字行不向下跨到另一张表。
    right = end + 1
    if re.search(r"表\s*$", lines[start]):
        for i in range(start + 1, min(len(lines), start + 5)):
            if re.search(r"单位\s*[:：]", lines[i]):
                right = max(right, i + 2)
                break
    match = "".join(lines[start:end])
    before = "".join(lines[left:start])
    room = max(0, limit - len(match))
    prefix = before[-room:] if room else ""
    return best[0], (prefix + match + "".join(lines[end:right]))[:limit].strip()


def _pdf_version(record):
    """只有相同标的、来源、文件身份和原件摘要才能共享页数，防止更正版沿用旧版定位。"""
    key = (record.get('symbol'), record.get('source_uri'), record.get('raw_hash'),
           record['payload'].get('document_id'))
    return key if all(key) else None


def _index_page_count(observed, row):
    """只索引同版原件元数据，不从片段的最大页码猜总页数。"""
    payload = row['payload']
    count = payload.get('page_count')
    if (row.get('kind') == 'document' and not payload.get('read_receipt_id')
            and type(count) is int and count > 0 and (key := _pdf_version(row))):
        observed.setdefault(key, set()).add(count)


def _page_location(page, counts):
    """返回有读取收据的物理页，只有同版总页数与定位一致时才一并给出。"""
    if type(page) is not int or page <= 0:
        return {}
    if counts and len(counts) == 1 and (count := next(iter(counts))) >= page:
        return {'physical_page': page, 'page_count': count}
    return {'physical_page': page}


def exact_page_location(path, symbol, record):
    """按证据 ID 回读与关键词搜索用相同的定位规则。只读该专题的已归档记录。"""
    if record.get('symbol') != symbol or not record['payload'].get('read_receipt_id'):
        return {}
    totals = {}
    for row in public_evidence_rows(path, symbol):
        _index_page_count(totals, row)
    return _page_location(record['payload'].get('physical_page'), totals.get(_pdf_version(record)))


def search_topic_evidence(path, symbol, query):
    """按问题查本专题已读原文和结构化行，返回命中附近上下文及真实证据 ID。"""
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 160:
        raise ValueError('专题证据query须为2至160字符的关键词或简短问题。')

    def terms(text):
        return set(re.findall(r'[a-z0-9_]{2,}', text.casefold()) + re.findall(r'(?=([\u3400-\u9fff]{2}))', text))

    def text_score(text):
        return len(wanted & terms(text))

    # 短英文指标和中文相邻词都支持；原因、说明是原文里的常见措辞。
    wanted = terms(query)
    if any(word in query for word in ('解释', '归因', '为什么')):
        wanted.update(('原因', '说明'))
    hits = {}
    # 同一数据库扫描可能先遇到片段。只暂存命中所需的文档元数据，不把全文加载到模型上下文。
    totals = {}
    fragments = {}
    for item in public_evidence_rows(path, symbol):
        payload = item['payload']
        _index_page_count(totals, item)
        provenance = {k: item[k] for k in ('evidence_id', 'kind', 'source_uri', 'locator', 'raw_hash',
                                           'quality', 'retrieved_at', 'period_end')}
        provenance['title'] = payload.get('title') or payload.get('period') or '专题原文证据'
        if item['kind'] == 'financial':
            for key, row in payload.get('rows', {}).items():
                label = row.get('label') or ''
                score = text_score(f'{key} {label}')
                if not score:
                    continue
                verified = row.get('verified_checks') or []
                value = {**provenance, 'match_type': 'financial_row', 'metric': key, 'row': row}
                identity = (item['raw_hash'], key, row.get('current_cny'), row.get('previous_cny'))
                rank = (score, bool(verified), item['evidence_id'])
                if identity not in hits or rank > hits[identity][0]:
                    hits[identity] = (rank, value)
        receipt, excerpt = payload.get('read_receipt_id'), payload.get('excerpt')
        if not isinstance(receipt, str) or not receipt.startswith('read:') or not isinstance(excerpt, str):
            continue
        score, snippet = _match_passage(excerpt, text_score)
        if not score:
            continue
        identity = (item['raw_hash'], receipt)
        rank = (score, bool(payload.get('attribution')), item['evidence_id'])
        value = {**provenance, 'match_type': 'read_fragment', 'excerpt': snippet, 'read_receipt_id': receipt}
        fragments[item['evidence_id']] = (_pdf_version(item), payload.get('physical_page'))
        value.update({k: payload[k] for k in ('publication_date_verified', 'source_identity_verified') if k in payload})
        if identity not in hits or rank > hits[identity][0]:
            hits[identity] = (rank, value)
    result = [item for _, item in sorted(hits.values(), key=lambda hit: hit[0], reverse=True)[:5]]
    for item in result:
        if fragment := fragments.get(item['evidence_id']):
            key, page = fragment
            item.update(_page_location(page, totals.get(key)))
    return result
