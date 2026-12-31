"""识别报告期末，核验公告披露信息和财报原文中的表头、科目、金额候选与引用。只使用已有记录和实读片段。"""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from finance_agent.documents.core import compact


METRICS = {
    'revenue': ('营业收入', '营业收入合计'),
    'attributable_net_profit': ('归属于上市公司股东的净利润', '归属于本行股东的净利润', '归属于母公司股东的净利润'),
    'core_attributable_net_profit': ('归属于上市公司股东的扣除非经常性损益的净利润',
        '归属于本行股东的扣除非经常性损益的净利润', '扣除非经常性损益后归属于本行股东的净利润'),
    'operating_cash_flow': ('经营活动产生的现金流量净额',),
}
UNITS = {'元': 1, '千元': 1000, '万元': 10000, '百万元': 1000000, '亿元': 100000000}
ROW_UNIT = re.compile(rf'^\s*[（(]\s*(?:人民币\s*)?(?P<unit>{"|".join(UNITS)})\s*[）)]')


def report_period_end(title):
    """从已支持的报告标题识别报告期；不能识别时返回空值，不编造期间。"""
    matches = re.findall(r'(20\d{2})年(半年度|第一季度|一季度|第三季度|三季度|年度)报告',
                         re.sub(r'\s+', '', title or ''))
    ending = {'第一季度': '03-31', '一季度': '03-31', '半年度': '06-30',
              '第三季度': '09-30', '三季度': '09-30', '年度': '12-31'}
    periods = {year + '-' + ending[label] for year, label in matches}
    return next(iter(periods)) if len(periods) == 1 else None


def find_disclosure_publication(record, symbol, reference, cutoff) -> dict | None:
    """返回首条通过核验的公告，供报告直接取标题和链接。同编号、同日的条目也可能不同。"""
    day = reference.publication_date.isoformat()
    if (record.kind != 'announcements' or record.symbol != symbol or day > cutoff
            or not record.source_uri.startswith('https://www.cninfo.com.cn/new/fulltextSearch/full?')):
        return None
    for item in record.payload.get('items', []):
        if (item.get('symbol') == symbol and item.get('document_id') == reference.document_id
                and item.get('publication_date') == day and item.get('title') and re.fullmatch(
                    rf'https://static\.cninfo\.com\.cn/finalpage/{day}/\d+\.pdf', item.get('url', ''), re.IGNORECASE)):
            return item
    return None


class Candidate(BaseModel):
    model_config = ConfigDict(extra='forbid')


class FinancialRow(Candidate):
    metric: Literal['revenue', 'attributable_net_profit', 'core_attributable_net_profit', 'operating_cash_flow']
    read_receipt_id: str
    context_receipt_ids: list[str] = Field(default_factory=list, max_length=8)
    source_label: str
    source_quote: str = Field(min_length=1, max_length=5000)
    unit: Literal['元', '千元', '万元', '百万元', '亿元']
    unit_quote: str
    scope_quote: str
    current_raw: str
    current_period_quote: str
    previous_raw: str | None = None
    previous_period_quote: str | None = None


class DocumentExcerpt(Candidate):
    kind: Literal['business', 'risk', 'announcements']
    read_receipt_id: str
    source_quote: str | None = Field(default=None, min_length=1, max_length=5000)
    whole_read_fragment: bool = Field(default=False,
        description='true时直接归档该实际读取片段的完整text，source_quote省略；不是全文或自动读取。保留上下文而不重抄。')


class DocumentExtraction(Candidate):
    symbol: str
    document_id: str
    rows: list[FinancialRow] = Field(default_factory=list, max_length=4)
    selections: list['FinancialSelection'] = Field(default_factory=list, max_length=4)
    excerpts: list[DocumentExcerpt] = Field(default_factory=list, max_length=3)


class FinancialSelection(Candidate):
    metric: Literal['revenue', 'attributable_net_profit', 'core_attributable_net_profit', 'operating_cash_flow']
    candidate_id: str = Field(description='read_document_pages实际返回的candidate_id；不重抄或生成原文。')
    current_column: int = Field(default=1, ge=1, le=8, description='amount_columns中本期金额的1起始列号；不是PDF页码或年份。')
    previous_column: int | None = Field(default=2, ge=1, le=8, description='同口径上年同期金额列号；本报告期／同比%／年初累计／同比%四列表没有上年金额，必须null，不能把本季度金额当上年累计；不可比时null。')
    context_receipt_ids: list[str] = Field(default_factory=list, max_length=8,
        description='可选，限定表头上下文；空列表使用本轮同文档实际已读片段，不会自动读取其他页。')


class DocumentSubmission(Candidate):
    """Model-facing selector protocol; old quoted rows remain replay-compatible."""
    symbol: str
    document_id: str
    selections: list[FinancialSelection] = Field(default_factory=list, max_length=4)
    excerpts: list[DocumentExcerpt] = Field(default_factory=list, max_length=3)


DocumentExtraction.model_rebuild()


def cny_unit_headers(text):
    """识别实际已读人民币表头，兼容单位在前及币种换行；拒绝混合币种与每股单位。"""
    lines = text.splitlines()
    headers = []
    unit_pattern = r'百万元|亿元|万元|千元|元'
    for i, line in enumerate(lines):
        value = compact(line)
        if not re.search(r'单位|金额', value) or re.search(r'每股|[/／]股', value):
            continue
        quote = line
        # 仅拼接紧邻的独立币种头，不借用其他表或正文中的“人民币”。
        if '人民币' not in value and i + 1 < len(lines) and re.fullmatch(
                r'币种[：:]人民币[。;；]?', compact(lines[i + 1])):
            quote += '\n' + lines[i + 1]
            value = compact(quote)
        elif '人民币' not in value and i > 0 and re.fullmatch(
                r'币种[：:]人民币[。;；]?', compact(lines[i - 1])):
            quote = lines[i - 1] + '\n' + quote
            value = compact(quote)
        if '人民币' not in value or re.search(r'美元|港元|港币|欧元|日元|外币', value):
            continue
        units = {m[1] or m[2] for m in re.finditer(
            rf'(?:单位[：:]?(?:人民币)?|金额[：:]?(?:人民币)?)({unit_pattern})|人民币({unit_pattern})', value)}
        if len(units) > 1:
            raise ValueError('Missing or ambiguous CNY unit; conflicting units in the actual header')
        if units:
            headers.append((quote, next(iter(units))))
    return headers


def number(value):
    if not re.fullmatch(r'-?\d[\d,]*(?:\.\d+)?', value):
        raise ValueError('Amount must be an explicitly quoted decimal/integer, not an expression')
    return Decimal(value.replace(',', ''))


def quoted_number_present(value, quote):
    direct = r'(?<![\d.,(\-])' + re.escape(value) + r'(?![\d.,)])'
    if re.search(direct, quote):
        return True
    return value.startswith('-') and bool(re.search(
        r'(?<![\d.,])\(' + re.escape(value[1:]) + r'\)(?![\d.,])', quote))


def period_matches(quote, period, *, current=False, context=''):
    """核对原文与预期报告期，必要时结合真实上下文识别本期列。"""
    if not period:
        return False
    value = compact(quote)
    year, month, day = period.split('-')
    forms = (f'{year}年{int(month)}月{int(day)}日', period,
             f'{year}年1-{int(month)}月', f'{year}年1至{int(month)}月',
             f'{year}年1—{int(month)}月', f'{year}年1–{int(month)}月')
    if month == '12' and day == '31':
        forms += (f'{year}年度', f'{year}年全年')
    elif month == '06' and day == '30':
        # “半年度”明确是累计上半年，不能推广为任意季度或全年口径。
        forms += (f'{year}年半年度', f'{year}年上半年')
    elif month == '09' and day == '30':
        # “前三季度”是累计九个月；“第三季度”单季不能冒充累计期间。
        forms += (f'{year}年前三季度',)
    if any(form in value for form in forms) or (current and value in {'本报告期', '本期'}):
        return True
    # Bank statements share a month/day/duration heading across year columns.
    # A bare year alone is NOT sufficient: require the actually read shared span.
    frame = compact(context)
    shared = rf'截至{int(month)}月{int(day)}日止(?:[一二三四五六七八九十0-9]+个月期间|年度)'
    return value == f'{year}年' and bool(re.search(shared, frame))


class FilingEvidence:
    """一个专题共享一份读取回执；候选及核验结果只在财报侧维护。"""

    def __init__(self, receipts):
        self.receipts = receipts
        self.candidates = {}

    def annotate(self, record, pages, research_round):
        """只为本次要交付的原文增加候选行，候选和表头不能代替金额核验。"""
        for page in pages:
            receipt = self.receipts.checked(page['read_receipt_id'], record, research_round)
            page['candidate_rows'] = self._candidates(receipt)
        return self.header_contexts(record, research_round)

    def header_contexts(self, record, research_round, metric=None):
        """列出同原件、本轮实际已读的表头收据供定位；不自动扩展显式限定的上下文。"""
        result = []
        for identifier, value in self.receipts.items():
            if (value['raw_hash'] != record.raw_hash or value['document_id'] != record.payload['document_id']
                    or value['research_round'] != research_round):
                continue
            scopes = list(dict.fromkeys(re.findall(r'合并(?:资产负债表|利润表|现金流量表|财务报表)', value['text'])))
            expected = '合并现金流量表' if metric == 'operating_cash_flow' else '合并利润表'
            if not scopes or metric and expected not in scopes and '合并财务报表' not in scopes:
                continue
            result.append({'read_receipt_id': identifier, 'page': value['page'], 'offset': value['offset'],
                           'scope_headers': scopes,
                           'notice': '定位信息；单位、期间和金额仍须通过原工具核验。'})
        return result[:FinancialSelection.model_json_schema()['properties']['context_receipt_ids']['maxItems']]

    def _candidates(self, receipt):
        """定位原文字面行并返回候选；列选择仍由模型提出，不能当作已核验财务事实。"""
        lines, result = receipt['text'].splitlines(), []
        # 续读片段可能只有金额行；列义只取同页、同文档同轮实际已读的前置文字。
        prior_text = '\n'.join(value['text'][:receipt['offset'] - value['offset']]
            for value in sorted(self.receipts.values(), key=lambda value: value['offset'])
            if value['raw_hash'] == receipt['raw_hash'] and value['document_id'] == receipt['document_id']
            and value['research_round'] == receipt['research_round'] and value['page'] == receipt['page']
            and value['offset'] < receipt['offset'])
        aliases = sorted(((alias, metric) for metric, names in METRICS.items() for alias in names),
                         key=lambda item: -len(item[0]))
        # 只允许标签续行、一个明确单位和紧邻的金额行，避免借用其他行的数据。
        max_label_lines = max(len(alias) for alias, _ in aliases)
        consumed = set()
        for i in range(len(lines)):
            if i in consumed:
                continue
            for width in range(1, min(len(lines) - i, max_label_lines + 2) + 1):
                quote = '\n'.join(lines[i:i + width])
                # 保留原引文，只在匹配标签时跳过明确行号／其中前缀，不把金额当行号。
                prefix = re.match(r'^\s*(?:(?:其中\s*[：:]|[一二三四五六七八九十]+[、．.]|\d{1,2}[、．.])\s*)?', quote)
                body = quote[prefix.end():]
                value = compact(body)
                match = next(((alias, metric) for alias, metric in aliases if value.startswith(alias)), None)
                if not match:
                    if value and any(alias.startswith(value) for alias, _ in aliases):
                        continue
                    break
                label, metric = match
                # 单位可紧贴指标或独占下一行。保留原引文，只在解析金额时跳过单位。
                label_match = re.match(r'^\s*' + ''.join(re.escape(c) + r'\s*' for c in label), body)
                tail = body[label_match.end():]
                unit = ROW_UNIT.match(tail)
                if unit:
                    tail = tail[unit.end():]
                suffix = compact(tail)
                if not suffix:
                    continue
                if not re.match(r'^\(?-?\d', suffix):
                    break
                tokens = list(re.finditer(r'(?<![\d.,])\(?-?\d[\d,]*(?:\.\d+)?\)?', tail))
                numeric = [m[0] for m in tokens]
                if len(numeric) < 2:
                    break
                percentages = {n for n, token in enumerate(tokens, 1) if tail[token.end():].lstrip().startswith('%')}
                header = compact(prior_text + '\n' + '\n'.join(lines[:i]))
                cumulative = len(numeric) == 4 and all(word in header for word in ('本报告期', '年初至报告期末', '增减'))
                if cumulative:
                    percentages.update((2, 4))
                identifier = 'row:' + hashlib.sha256(json.dumps(
                    [receipt['read_receipt_id'], i, width, quote], ensure_ascii=False).encode()).hexdigest()[:24]
                self.candidates[identifier] = {'receipt_id': receipt['read_receipt_id'],
                    'quote': quote, 'label': label, 'metric': metric, 'amounts': numeric, 'percentage_columns': percentages,
                    'cumulative_current_column': 3 if cumulative else None}
                result.append({'candidate_id': identifier, 'metric': metric,
                    'read_receipt_id': receipt['read_receipt_id'], 'source_label': label,
                    **({'source_unit_hint': unit['unit']} if unit else {}),
                    **({'cumulative_current_column': 3, 'single_quarter_column': 1, 'previous_column': None,
                        'selection_notice': '本表只有本季度和本年累计金额，无上年同期金额；previous_column必须null。同比金额另读合并报表真实比较列，不从增幅倒推。'} if cumulative else {}),
                    'amount_columns': [{'column': n, 'raw': amount,
                        **({'not_amount': 'percentage'} if n in percentages else {})} for n, amount in enumerate(numeric, 1)]})
                consumed.update(range(i, i + width))
                break
        return result

    def _selection_row(self, record, selection, research_round):
        """用真实读取收据、表头和列号校验候选字段，保留口径与可比期间限制。"""
        if not record.period_end:
            raise ValueError('Report period not identified; keep original text, do not invent financial periods')
        candidate = self.candidates.get(selection.candidate_id)
        if not candidate:
            raise ValueError('Unknown candidate_id; choose a row returned by read_document_pages')
        receipt = self.receipts.checked(candidate['receipt_id'], record, research_round)
        # 后补读同页表头后，旧行ID也按当前已读上下文重新识别，不沿用未知列义。
        self._candidates(receipt)
        candidate = self.candidates[selection.candidate_id]
        if selection.metric != candidate['metric']:
            raise ValueError('Selected metric does not match the actual row label')
        identifiers = selection.context_receipt_ids or [identifier for identifier, value in self.receipts.items()
            if value['raw_hash'] == record.raw_hash and value['research_round'] == research_round]
        contexts = list({value['read_receipt_id']: value for value in
            [receipt] + [self.receipts.checked(i, record, research_round) for i in identifiers]}.values())
        text = '\n'.join(r['text'] for r in contexts)
        if re.search(r'(?m)^(?:母公司)?(?:资产负债表|利润表|现金流量表)(?:[（(]续[）)])?\s*$', receipt['text'][:300]):
            raise ValueError('Row comes from a standalone parent statement; choose the consolidated statement row')
        scope = re.search(r'合并(?:资产负债表|利润表|现金流量表|财务报表)', text)
        if not scope:
            raise ValueError('Missing consolidated title in actually read context; search/read 合并利润表 or 合并现金流量表')
        unit_quotes = []
        units = set()
        for item in [receipt, *contexts]:
            matches = cny_unit_headers(item['text'])
            if matches:
                unit_quotes = [quote for quote, _ in matches]
                units = {unit for _, unit in matches}
                break
        if len(units) != 1:
            raise ValueError('Missing or ambiguous CNY unit; read the row table unit header or restrict context_receipt_ids')
        def period_quote(period, current=False):
            # Supported metrics are period flows: prefer a duration header,
            # never a balance-sheet date or narrative EPS note if available.
            """按表头和期间在实际读取的页内找引文，避免把相邻报告期的数字配给本期。"""
            year, month, _ = period.split('-')
            duration = rf'{year}年1(?:-|至|—|–){int(month)}月'
            for value in contexts:
                lines = value['text'].splitlines()
                for width in (1, 2, 3):
                    for i in range(len(lines)):
                        quote = '\n'.join(lines[i:i + width])
                        if (re.search(duration, compact(quote)) and len(compact(quote)) < 70
                                and not any(t in quote for t in ('每股', '收益', '计算'))):
                            return quote
            for value in contexts:
                lines = value['text'].splitlines()
                for width in (1, 2, 3):
                    for i in range(len(lines)):
                        quote = '\n'.join(lines[i:i + width])
                        if period_matches(quote, period, current=current, context=text):
                            return quote
            year = period[:4]
            for match in re.finditer(year + r'\s*年', text):
                if period_matches(match[0], period, current=current, context=text):
                    return match[0]
            raise ValueError('Missing comparable period header in actually read context; read adjacent header page')
        columns = [selection.current_column, selection.previous_column]
        if any(c is not None and c > len(candidate['amounts']) for c in columns) or columns[0] == columns[1]:
            raise ValueError('Column outside actual amount_columns or current/prior columns are identical')
        if any(c in candidate['percentage_columns'] for c in columns if c is not None):
            raise ValueError('Selected column is a percentage, not a monetary amount')
        if candidate.get('cumulative_current_column') and selection.previous_column is not None:
            raise ValueError('Summary table contains current-quarter and current-year cumulative amounts only; use previous_column=null, or read a true prior-year amount from the consolidated statement')
        if (candidate.get('cumulative_current_column') and record.period_end[5:7] != '03'
                and selection.current_column != candidate['cumulative_current_column']):
            raise ValueError('Single-quarter column cannot represent cumulative report period; choose cumulative_current_column')
        current = candidate['amounts'][selection.current_column - 1]
        previous = candidate['amounts'][selection.previous_column - 1] if selection.previous_column else None
        current = '-' + current[1:-1] if current.startswith('(') and current.endswith(')') else current
        previous = '-' + previous[1:-1] if previous and previous.startswith('(') and previous.endswith(')') else previous
        previous_period = str(int(record.period_end[:4]) - 1) + record.period_end[4:]
        current_period_quote = period_quote(record.period_end, True)
        previous_period_quote = period_quote(previous_period) if previous else None
        required = [unit_quotes[0], scope[0], current_period_quote, previous_period_quote]
        used_contexts = []
        for quote in required:
            if quote and compact(quote) not in compact(receipt['text']):
                source = next((r for r in contexts if compact(quote) in compact(r['text'])), None)
                if source is None:
                    raise ValueError('Header span is not wholly present in an actually read fragment')
                used_contexts.append(source['read_receipt_id'])
        return FinancialRow(metric=selection.metric, read_receipt_id=receipt['read_receipt_id'],
            context_receipt_ids=list(dict.fromkeys(used_contexts)),
            source_label=candidate['label'], source_quote=candidate['quote'], unit=next(iter(units)),
            unit_quote=unit_quotes[0], scope_quote=scope[0], current_raw=current,
            current_period_quote=current_period_quote, previous_raw=previous, previous_period_quote=previous_period_quote)

    def extract(self, record, candidate, research_round, observed):
        """核验财务选择和连续原文摘录，拒绝未读、跨文档或口径不一致的提交。"""
        rows, rejected, records, used_pages = {}, [], [], set()
        requested = [*candidate.rows, *candidate.selections]
        if len(requested) > 4 or len({row.metric for row in requested}) != len(requested):
            raise ValueError('Duplicate financial metric')
        quoted_rows = list(candidate.rows)
        for selection in candidate.selections:
            try:
                quoted_rows.append(self._selection_row(record, selection, research_round))
            except ValueError as exc:
                summary_without_prior = bool(self.candidates.get(selection.candidate_id, {}).get('cumulative_current_column'))
                rejected.append({'metric': selection.metric, 'reason': str(exc), 'code': 'parse_failed',
                    'read_header_contexts': self.header_contexts(record, research_round, selection.metric),
                    'next_action': ('四列摘要表的本季金额不是上年累计金额，使用current_column=3、previous_column=null保留当期值；需要同比时读取合并报表真实上年累计金额列，不从百分比倒推金额。'
                        if summary_without_prior else '优先使用read_header_contexts中同文档本轮已读的对应合并表收据修正context_receipt_ids，不只重复指标页收据；通常可省略context_receipt_ids让工具在本轮已读上下文核验。只有未读到所需表头才补读，不重抄或猜测引文。')})
        for row in quoted_rows:
            try:
                receipt = self.receipts.checked(row.read_receipt_id, record, research_round)
                contexts = [receipt] + [self.receipts.checked(i, record, research_round) for i in row.context_receipt_ids]
                context = compact('\n'.join(r['text'] for r in contexts))
                quote = compact(row.source_quote)
                if quote not in compact(receipt['text']) or compact(row.source_label) not in quote:
                    raise ValueError('Financial row quote/label not in actually read text')
                if compact(row.source_label) not in {compact(s) for s in METRICS[row.metric]}:
                    raise ValueError('Metric label mapping is unsupported; retain as an unresolved candidate')
                for evidence_quote in (row.unit_quote, row.scope_quote, row.current_period_quote):
                    if not evidence_quote or compact(evidence_quote) not in context:
                        raise ValueError('Header quote not in actually read context')
                verified_units = {unit for _, unit in cny_unit_headers(row.unit_quote)}
                if verified_units != {row.unit}:
                    raise ValueError('CNY unit header not verified')
                # 行内单位是交叉检查，仍须有真实表头证明币种和倍率。
                row_unit = ROW_UNIT.match(quote.split(compact(row.source_label), 1)[1])
                if row_unit and row_unit['unit'] != row.unit:
                    raise ValueError('Row amount unit conflicts with the verified CNY unit header')
                scope = compact(row.scope_quote)
                group_with_title = scope == '本集团' and bool(re.search(
                    r'合并(?:资产负债表|利润表|现金流量表|财务报表)', context))
                if '合并' not in scope and not group_with_title:
                    raise ValueError('Consolidated scope not verified')
                if not period_matches(row.current_period_quote, record.period_end, current=True, context=context):
                    raise ValueError('Current period header not verified against report')
                current = number(row.current_raw)
                if not quoted_number_present(row.current_raw, row.source_quote):
                    raise ValueError('Current amount not present as an exact numeric token in quoted row')
                previous, growth = None, None
                if row.previous_raw is not None:
                    previous_period = str(int(record.period_end[:4]) - 1) + record.period_end[4:]
                    if (not row.previous_period_quote or compact(row.previous_period_quote) not in context
                            or not period_matches(row.previous_period_quote, previous_period, context=context)):
                        raise ValueError('Comparable prior-year period not verified')
                    previous = number(row.previous_raw)
                    if not quoted_number_present(row.previous_raw, row.source_quote):
                        raise ValueError('Previous amount not in quoted row')
                    if previous > 0:
                        growth = (current / previous - 1) * 100
                multiplier = Decimal(UNITS[row.unit])
                rows[row.metric] = {'label': row.source_label, 'current_source_amount': str(current),
                    'previous_source_amount': str(previous) if previous is not None else None,
                    'current_period_end': record.period_end,
                    'previous_period_end': previous_period if previous is not None else None,
                    'period_origin': 'code_normalized_from_verified_read_headers',
                    'source_unit': row.unit, 'unit_multiplier_cny': str(multiplier),
                    'current_cny': str(current * multiplier),
                    'previous_cny': str(previous * multiplier) if previous is not None else None,
                    'previous_cny_100m': str((previous * multiplier / Decimal('100000000')).quantize(Decimal('.01'))) if previous is not None else None,
                    'current_cny_100m': str((current * multiplier / Decimal('100000000')).quantize(Decimal('.01'))),
                    'growth_pct': str(growth.quantize(Decimal('.01'))) if growth is not None else '未核验',
                    'growth_limitation': None if growth is not None else '未取得可比上年同期正分母，不计算同比',
                    'scope': 'consolidated', 'model_candidate': row.model_dump(),
                    'verified_checks': ['read_receipt', 'quoted_row', 'literal_amount_tokens', 'CNY_unit_header',
                        'consolidated_scope_header', 'current_period_header', 'unit_arithmetic']
                        + (['comparable_prior_period_header'] if previous is not None else [])
                        + (['growth_arithmetic'] if growth is not None else []),
                    'not_verified': ['semantic_metric_and_column_period_alignment', 'complete_report_due_diligence'],
                    'verification': 'quoted_source_structure_and_arithmetic_only; semantic_review_required'}
                used_pages.update(r['page'] for r in contexts)
            except ValueError as exc:
                rejected.append({'metric': row.metric, 'reason': str(exc), 'code': 'parse_failed'})
        if rows:
            payload = {'document_id': record.payload['document_id'], 'period': record.payload['title'],
                'period_end': record.period_end, 'currency': 'CNY', 'rows': rows,
                'financial_parser_version': 'llm_quoted_candidate_v1', 'unavailable_rows': rejected,
                'origins': {'source_amounts': 'quoted_company_disclosure', 'metric_mapping': 'model_interpreted',
                    'unit_normalization_and_growth': 'code_derived'},
                'operating_cf_over_attributable_profit': None,
                'ratio_caveat': '模型选择财务行；程序只检查引用、单位、期间和算术，语义及口径仍需财务专家复核。'}
            records.append(self.make_record(record, 'financial', payload, sorted(used_pages), observed))
        for excerpt in candidate.excerpts:
            try:
                receipt = self.receipts.checked(excerpt.read_receipt_id, record, research_round)
                if excerpt.whole_read_fragment and excerpt.source_quote is not None:
                    raise ValueError('Choose whole_read_fragment OR source_quote, not both')
                quote = receipt['text'] if excerpt.whole_read_fragment else excerpt.source_quote
                if not quote or compact(quote) not in compact(receipt['text']):
                    raise ValueError('Excerpt not in actually read page text')
                payload = {'document_id': record.payload['document_id'], 'title': record.payload['title'],
                    'period_end': record.period_end, 'publication_date': record.payload['publication_date'],
                    'excerpt': quote, 'read_receipt_id': excerpt.read_receipt_id,
                    'attribution': 'model_selected_company_disclosure_not_independent_verification', 'truncated': True}
                records.append(self.make_record(record, excerpt.kind, payload, [receipt['page']], observed))
            except ValueError as exc:
                rejected.append({'kind': excerpt.kind, 'reason': str(exc), 'code': 'parse_failed'})
        return records, rejected

    def unverified_fragments(self, record, candidate, rejected, research_round, observed):
        """把已读但未通过财务核验的原文作为明确未核验的业务片段交付，不生成财务行。"""
        groups = {}
        for selection in candidate.selections:
            errors = [item for item in rejected if item.get('metric') == selection.metric]
            if not errors or selection.candidate_id not in self.candidates:
                continue
            try:
                receipt = self.receipts.checked(self.candidates[selection.candidate_id]['receipt_id'], record, research_round)
            except ValueError:
                continue  # 不让未知、跨原件或旧轮次的ID通过降级归档泄漏成已读证据。
            group = groups.setdefault(receipt['read_receipt_id'], {'receipt': receipt, 'failures': []})
            group['failures'].extend(errors)
        records = []
        for identifier, group in groups.items():
            receipt = group['receipt']
            payload = {'document_id': record.payload['document_id'], 'title': record.payload['title'],
                'period_end': record.period_end, 'publication_date': record.payload['publication_date'],
                'excerpt': receipt['text'], 'read_receipt_id': identifier,
                'extraction_status': 'read_unverified', 'unverified_fields': deepcopy(group['failures']),
                'attribution': 'actual_read_fragment_not_verified_financial_rows', 'truncated': True,
                'notice': '原文已找到且已读；失败是本次结构化核验问题，不证明公司未披露。可作带局限的原文分析，不作为已核验金额、同比或已解决缺口。'}
            item = self.make_record(record, 'business', payload, [receipt['page']], observed)
            records.append(item)
            for error in group['failures']:
                error['raw_evidence_id'] = item.evidence_id
                error['source_status'] = 'read_unverified'
        return records

    @staticmethod
    def make_record(base, kind, payload, pages, observed):
        """把实际读页或核验后的摘录转为带来源的公开证据记录。"""
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
        return replace(base, evidence_id=f'cninfo:{base.raw_hash[:16]}:{kind}:model:{digest}', kind=kind,
            retrieved_at=base.retrieved_at, available_at=observed, payload=payload,
            locator='PDF pages ' + ', '.join(map(str, pages)),
            quality='identity_checked_pdf; llm_selected_quoted_evidence; semantic_review_required')
