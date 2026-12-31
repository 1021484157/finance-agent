"""专题报告校验与原子提交。核对原句、版本、实读范围和引用。结构化财务行沿用提取回执，正文金额由研究员负责。"""

from copy import deepcopy
import hashlib
import json
import re
from unicodedata import normalize
from uuid import uuid4

from finance_agent.documents.core import compact
from finance_agent.domain.financial_documents import UNITS, find_disclosure_publication, report_period_end
from finance_agent.data.storage import atomic_text
from finance_agent.errors import ResearchStateError
from finance_agent.models import TOPIC_CITATION_LIMIT, TOPIC_REPORT_CHAR_LIMIT, TopicFindingSubmission, TopicReportRevision, TopicReportSubmission, TopicWikiNote
from .report_references import reference_numbers, resolve_findings


TOPIC_CITATION_MARKER = re.compile(r'\[\[([^\[\]\r\n]*)\]\]')
TOPIC_MARKDOWN_CODE = re.compile(r'^[ \t]*```[^\n]*\n.*?(?:^[ \t]*```[ \t]*$|\Z)|`[^`\n]+`',
                                 re.MULTILINE | re.DOTALL)
TOPIC_CITATION_GROUP = re.compile(r'(?:\[\[[1-9][0-9]*\]\][ \t]*(?:[,，、][ \t]*(?=\[\[))?)+')
# 先取完整引语，避免把句号与外侧的引号、紧邻出处切开。未闭合的引号仍按普通文本分句。
TOPIC_SENTENCE_TOKEN = re.compile(r'“[^“”\n]*”|"[^"\n]*"|「[^「」\n]*」|[。！？]')
TOPIC_NUMBER = re.compile(r'(?<![0-9A-Za-z.+-])(?<![0-9],)([+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|'
                          r'[+-]?\d+(?:\.\d+)?)(?![0-9]|[.,][0-9])')
TOPIC_MONEY_UNIT = re.compile(r'(?:人民币\s*)?(' + '|'.join(sorted(UNITS, key=len, reverse=True)) + r')')


def needs_amount_marker(text, *, table=False):
    """手写正文按句或表格行标注出处。只检查标记位置，不解析数值或推断原表单位。"""
    text = normalize('NFKC', text).replace('−', '-').replace('**', '')
    for match in TOPIC_NUMBER.finditer(text):
        token = match[1]
        tail = text[match.end():].lstrip()
        if tail.startswith(('%', '‰', '倍')):
            continue
        if re.search(r'(?:大约|约为|约|接近|估算为|约合)\s*$', text[max(0, match.start() - 8):match.start()]):
            continue
        if TOPIC_MONEY_UNIT.match(tail) or ',' in token or (table and len(token.partition('.')[2]) >= 2):
            return True
    return False


_BODY_DATE = re.compile(r'(?<!\d)(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})(?!\d)日?')
_ISSUE_NUMBER = re.compile(r'公告编号[:：]?([0-9]{4}-[0-9]{2,6}|[0-9]{6,20})(?!\d)')


def topic_document_label_errors(prose, citations, records):
    """核对明确的发文号、签署或会议日期，披露日元数据本身不能支持原文落款。"""
    pages = {key: (rec, compact(rec.payload['excerpt']))
             for key, rec in records.items() if rec.is_read_original_fragment and rec.raw_hash}
    ids = {r.payload.get('document_id') for r, _ in pages.values()}
    for line_no, line in enumerate(prose.splitlines(), 1):
        start = 0
        for group in [*TOPIC_CITATION_GROUP.finditer(line), None]:
            span = compact(line[start:group.start() if group else None]).replace('*', '')
            start = group.end() if group else len(line)
            refs = [int(s) for s in TOPIC_CITATION_MARKER.findall(group[0])] if group else []
            keys = [citations[n - 1].evidence_id for n in refs if 1 <= n <= len(citations)]
            versions = {pages[key][0].raw_hash for key in keys if key in pages}
            labels = []
            for number in _ISSUE_NUMBER.finditer(span):
                if number[1] in ids and not any(number[0] in text for _, text in pages.values()):
                    yield {'path': f'body.line[{line_no}]', 'type': 'document_id_as_issue_number',
                           'expected': '这是检索平台文档 ID。请明确标为文档 ID，或引用公司在原件中列出的公告编号。'}
                else:
                    labels.append(number[1])
            for day in _BODY_DATE.finditer(span):
                if (re.search(r'(?:落款|签署|签发)(?:日期|日)?[为是:：]?$', span[:day.start()])
                        or re.match(r'(?:召开|董事会审议|审议通过|签署)', span[day.end():])):
                    labels.append(day[0])
            # 只提示同一版本内确知的错页，不凭相同日期替换其他原件。
            if not labels or not versions:
                continue
            for label in labels:
                day = _BODY_DATE.fullmatch(label)
                def contains(text):
                    if day:
                        return any(tuple(map(int, item.groups())) == tuple(map(int, day.groups()))
                                   for item in _BODY_DATE.finditer(text))
                    return label in text
                if any(contains(pages[key][1]) for key in keys if key in pages):
                    continue
                matches = [{'evidence_id': key, 'page': row.payload['physical_page']}
                           for key, (row, text) in pages.items() if row.raw_hash in versions
                           and row.payload.get('physical_page') and contains(text)]
                if matches:
                    yield {'path': f'body.line[{line_no}]', 'type': 'document_label_on_another_page',
                           'label': label, 'citation_numbers': refs, 'same_version_candidates': matches[:3],
                           'expected': '该日期或编号只见于同一版本的其他实读页。就近补引原页，或省略这项附加说明。'}


def topic_page_errors(prose, citations, records):
    """把明确写出的单一物理页与就近编号核对。印刷页、跨页范围和多来源合引不反推页码。"""
    pages = {}
    for number, ref in enumerate(citations, 1):
        item = records.get(ref.evidence_id)
        if item and item.is_read_original_fragment:
            page = item.payload.get('physical_page')
            if type(page) is int:
                pages[number] = page
    for i, line in enumerate(prose.splitlines(), 1):
        for sentence in topic_sentences(line):
            start = 0
            for group in TOPIC_CITATION_GROUP.finditer(sentence):
                span, start = sentence[start:group.start()], group.end()
                refs = [int(v) for v in TOPIC_CITATION_MARKER.findall(group[0])]
                if len(refs) != 1 or refs[0] not in pages:
                    continue
                physical = re.findall(r'(?:物理页(?:码)?\s*[:：]?\s*|PDF\s*第\s*)(\d{1,4})'
                                      r'(?!\d|\s*页?\s*[-—–~至、])', span, re.I)
                if len(physical) != 1 or int(physical[0]) == pages[refs[0]]:
                    continue
                yield {'path': f'body.line[{i}]', 'type': 'cited_physical_page_mismatch',
                       'citation_numbers': refs, 'claimed_page': int(physical[0]), 'read_page': pages[refs[0]],
                       'expected': '文中物理页与旁边编号的实读页不符。核对版本和原句，修正对应编号或页码。'}


def topic_read_scope_errors(prose, records):
    """单份原件才可按页码复核。仅作导航的未读候选，不等同于确认它与原表数值一致。"""
    pages = {(r.raw_hash, r.payload.get('physical_page')) for r in records.values()
             if r.is_read_original_fragment and r.raw_hash and type(r.payload.get('physical_page')) is int}
    if len({version for version, _ in pages}) != 1:
        return
    read = {p for _, p in pages}
    for i, line in enumerate(prose.splitlines(), 1):
        for sentence in topic_sentences(line):
            if not re.search(r'未(?:实|通)?读|仅检索命中', sentence):
                continue
            positions = re.findall(r'(?:PDF\s*)?第\s*(\d{1,4})\s*页', sentence, re.I)
            if (len(positions) == 1 and int(positions[0]) not in read
                    and re.search(r'(?:亦|也|同样)(?:列示|显示|记载)(?:了)?(?:同一|相同)(?:金额|数据|数值)', sentence)
                    and not re.search(r'能否|是否|不确定|待核|疑似|可能|未必|假设|如果|若', sentence)):
                yield {'path': f'body.line[{i}]', 'type': 'unread_page_used_as_confirmation',
                       'page': int(positions[0]),
                       'expected': '搜索命中可以作导航，未读页不能确认金额相同。删去该断言，或实读并引用后再提交。'}
        scope = re.search(r'(?:本次|本轮|实际)(?:仅|只)(?:阅读|读|查看)(?:了|过)?([^。；;]{1,130})', line)
        if not scope or '页' not in scope[1]:
            continue
        ranges = [(int(a), int(b or a)) for a, b in re.findall(
            r'(?<!\d)(\d{1,4})(?:\s*[-–—~至]\s*(\d{1,4}))?\s*(?:页|(?=、))', scope[1])]
        missing = sorted(p for _, p in pages if not any(lo <= p <= hi for lo, hi in ranges))
        if ranges and missing:
            yield {'path': f'body.line[{i}]', 'type': 'read_pages_omitted', 'read_pages_missing': missing,
                   'expected': '列举了全部已读范围但遗漏这些实际读页。可直接删去穷举，仅标与结论相关的引用页。'}


def topic_sentences(line):
    """允许句末标点之后紧接编号。下一句有新文字时，绝不把它的编号借给上一句。"""
    start = 0
    for token in TOPIC_SENTENCE_TOKEN.finditer(line):
        if not token[0].rstrip('”"」').endswith(('。', '！', '？')):
            continue
        end = token.end()
        while end < len(line) and line[end].isspace():
            end += 1
        refs = TOPIC_CITATION_GROUP.match(line, end)
        if refs:
            end = refs.end()
        yield line[start:end]
        start = end
    if line[start:].strip():
        yield line[start:]


def topic_missing_markers(prose, verified_headings=()):
    """检查独立金额和明确归属的说明是否就近标号。仅查可定位的漏标，不代替语义审查。"""
    errors = []
    for line_no, line in enumerate(prose.splitlines(), 1):
        # 兼容“结论。[[1]]”及 Markdown 表格同行共享标记，不能借上一句的编号。
        if line_no in verified_headings:
            continue
        for sentence in topic_sentences(line):
            if not sentence.strip():
                continue
            markers = list(TOPIC_CITATION_MARKER.finditer(sentence))
            # 最后一个标号之后的独立陈述不能借用前面的出处。
            trailing = sentence[markers[-1].end():] if markers else sentence
            amount = needs_amount_marker(trailing, table=line.lstrip().startswith('|'))
            attributed = re.search(r'(?:公司|管理层|公告|报告|说明书|回复|原文|披露文件)[^。！？]{0,40}'
                                   r'(?:解释|披露称|提到|指出|称[，,:：]|表示|明确|说明[，,:：]|显示|记载|载明)', trailing)
            if amount or attributed:
                errors.append({'path': f'body.line[{line_no}]', 'type': 'claim_missing_marker',
                               'claim': trailing.strip()[:110],
                               'expected': '给这句金额或归属说明就近标上支持它的 [[编号]]。未读到依据就删除该说法或说明缺口。'})
                break
    return errors[:8]


def attributed_quote_errors(prose, citation_texts):
    """只核对明确标成直接引语的完整短句，不用数字恰好同页来证明公告原话。改述仍需语义复核。"""
    for line_no, line in enumerate(prose.splitlines(), 1):
        for part in topic_sentences(line):
            if not re.search(r'原文|原话|公司称|公告称|注明[“「"]|管理层(?:表示|称|指出)', part):
                continue
            for match in re.finditer(r'[“"「]([^“”"「」\r\n]{12,700})[”"」]', part):
                numbers = [int(ref) for ref in TOPIC_CITATION_MARKER.findall(part)
                           if re.fullmatch(r'[1-9]\d?', ref)]
                text = compact(match[1])
                if not any(text in compact(citation_texts.get(n, '')) for n in numbers):
                    yield {'path': f'body.line[{line_no}]', 'type': 'attributed_quote_not_in_source',
                           'quotation': match[1], 'citation_numbers': numbers,
                           'expected': '直接引语须在同句所引实读片段中逐字出现。补对应原文引用或删除这段附加说明。'}


def topic_heading_matches(title, question):
    """允许交付项的原名和省去限定词的导航标题，不能借标题添加数值或方向判断。"""
    if needs_amount_marker(title):
        return False
    question = compact(question)
    if title == question.removesuffix('及页码'):
        return True
    # 只认可原要求中按序省略的名词性标题。带引语、标点、否定、断言或结论的一律走正常校验。
    if not re.fullmatch(r'[\u3400-\u9fff]{2,50}原文(?:解释|说明)(?:及(?:出现|所在)?位置)?', title):
        return False
    if re.search(r'不|未|无|否|增长|下降|增加|减少|[涨跌升降]|表明|指出|表示|称|由于|导致', question):
        return False
    letters = iter(question)
    return all(ch in letters for ch in title)


def topic_section_title(line):
    """解析独立标题，行内加粗不构成新的交付小节。"""
    text = line.strip()
    if re.match(r'^#{1,6}\s+', text):
        text = text.lstrip('#').strip()
    elif not re.fullmatch(r'\*\*d[1-9]\d*[^*]+\*\*', text):
        return None
    if text.startswith('**') and text.endswith('**'):
        text = text[2:-2].strip()
    return re.fullmatch(r'(d[1-9]\d*)[\s｜|:：]+(.+?)(?:\s*[（(](?:PDF)?第(\d+)页[）)])?', text)


def verified_topic_headings(prose, questions, citations, records):
    """小节可含其他来源，仍须有本题实读的逐字原句与对应编号同行。标题和正文分别检查。"""
    lines = prose.splitlines()
    for index, line in enumerate(lines):
        heading = topic_section_title(line)
        if not heading or heading[1] not in questions:
            continue
        title = compact(heading[2])
        if not topic_heading_matches(title, questions[heading[1]]['question']):
            continue
        for following in lines[index + 1:]:
            if re.match(r'\s*#{1,6}\s', following) or topic_section_title(following):
                break
            # 同段可先写金额再逐字引用解释。只查原句自己的编号，不借用上下句的编号。
            for sentence in topic_sentences(following):
                refs = set(TOPIC_CITATION_MARKER.findall(sentence))
                if len(refs) != 1:
                    continue
                marker = refs.pop()
                if not re.fullmatch(r'[1-9]\d?', marker) or int(marker) > len(citations):
                    continue
                ref = citations[int(marker) - 1]
                doc = records.get(ref.evidence_id)
                if (ref.topic == heading[1] and ref.quote and doc and doc.is_read_original_fragment
                        and (heading[3] is None or doc.payload.get('physical_page') == int(heading[3]))
                        and compact(ref.quote) in compact(sentence.partition('[[')[0])):
                    break
            else:
                continue
            yield index + 1
            break


def misplaced_topic_passages(prose, citations, records, citation_texts):
    """转述中若有较长原话只见于同版其他实读片段，提醒补引。没有命中不代表语义已核实。"""
    # 不跨文档猜来源，也不从未读目录寻找依据。排除短词、纯数字和常见表头。
    pages = [(r.raw_hash, compact(r.payload['excerpt'])) for r in records.values()
             if r.is_read_original_fragment and r.raw_hash]
    for line_no, line in enumerate(prose.splitlines(), 1):
        for part in topic_sentences(line):
            attribution = re.search(r'(?:公司|管理层|公告|报告|原文)[^。！？]{0,60}'
                                    r'(?:载明|指出|解释|称[，,:：]|表示|明确|说明[，,:：]|记载)', part)
            if not attribution:
                continue
            numbers = [int(n) for n in TOPIC_CITATION_MARKER.findall(part)
                       if re.fullmatch(r'[1-9]\d?', n) and int(n) in citation_texts]
            cited = [compact(citation_texts[n]) for n in numbers]
            versions = {r.raw_hash for n in numbers if (r := records.get(citations[n-1].evidence_id))}
            others = [text for version, text in pages if version in versions and text not in cited]
            if not others:
                continue
            words = compact(part[attribution.end():])
            for window in re.finditer(r'(?=([\u3400-\u9fff0-9年月日—至-]{18}))', words):
                phrase = window[1]
                if (sum('\u3400' <= ch <= '\u9fff' for ch in phrase) >= 10
                        and not any(phrase in text for text in cited) and any(phrase in text for text in others)):
                    yield {'path': f'body.line[{line_no}]', 'type': 'passage_on_another_read_page',
                           'quotation': phrase, 'citation_numbers': numbers,
                           'expected': '这段说明只见于同一版本其他已读片段。就近补引该原句，不能只引金额表。或删除附加说明。'}
                    break


def repeat_exact_table_markers(body, citations, records):
    """复用下段已标注的同一原句编号，只处理带物理页的逐字表格复排，任何歧义留给提交人。"""
    lines = body.splitlines(keepends=True)
    mirrored = []
    for i, line in enumerate(lines):
        row = line.strip()
        if not row.startswith('|') or not row.endswith('|') or '[[' in row:
            continue
        cells = [cell.strip() for cell in row[1:-1].split('|')]
        page = re.fullmatch(r'第\s*(\d+)\s*页', cells[-1])
        if not page or len(cells) < 3 or not re.search(r'[\u3400-\u9fff]', cells[0]):
            continue
        # 每个单元格必须保持原词和数字边界，不能把拆开的数字拼成另一个金额。
        literal = compact(''.join(cells[:-1]))
        if not any(re.fullmatch(r'[-+]?\d[\d,]*\.\d+%?', c) for c in cells[1:-1]):
            continue
        next_line = next((t for t in lines[i+1:] if t.strip()), '')
        tokens = re.compile(r'[-+]?\d[\d,]*(?:\.\d+)?%?')
        matches = [n for n, c in enumerate(citations, 1)
                   if c.quote and compact(c.quote) == literal and literal in compact(next_line)
                   and tokens.findall(' '.join(cells[:-1])) == tokens.findall(c.quote)
                   and f'[[{n}]]' in next_line]
        if len(matches) != 1:
            continue
        n = matches[0]
        record = records.get(citations[n-1].evidence_id)
        if not record or not record.is_read_original_fragment or record.payload.get('physical_page') != int(page[1]):
            continue
        versions = {(r.raw_hash, r.payload.get('physical_page')) for r in records.values()
                    if r.is_read_original_fragment and literal in compact(r.payload['excerpt'])}
        if not record.raw_hash or versions != {(record.raw_hash, int(page[1]))}:
            continue
        end = line.rfind('|')
        lines[i] = line[:end].rstrip() + f' [[{n}]] ' + line[end:]
        mirrored.append({'line': i + 1, 'number': n, 'evidence_id': record.evidence_id})
    return ''.join(lines), mirrored


def renumber_topic_citations(body, numbers):
    """合并同一引用组内的重复编号，保留不同段落的复引及 Markdown 代码里的字面量。"""
    def replace_group(match):
        group = match[0]
        references = [numbers[int(ref)] for ref in TOPIC_CITATION_MARKER.findall(group)]
        updated = dict.fromkeys(references)
        if len(updated) == len(references):
            return TOPIC_CITATION_MARKER.sub(lambda m: f'[[{numbers[int(m[1])]}]]', group)
        return ''.join(f'[[{ref}]]' for ref in updated) + group[len(group.rstrip(' \t')):]

    parts, start = [], 0
    for code in TOPIC_MARKDOWN_CODE.finditer(body):
        parts.extend((TOPIC_CITATION_GROUP.sub(replace_group, body[start:code.start()]), code[0]))
        start = code.end()
    parts.append(TOPIC_CITATION_GROUP.sub(replace_group, body[start:]))
    return ''.join(parts)


def expand_findings(value):
    """按首次出现顺序编号。同片段只占一条引用，每段仍只使用自己显式选择的依据。"""
    paragraphs, refs, index = [], [], {}
    for item in value.findings:
        numbers = []
        for eid in item.evidence_ids:
            if eid not in index:
                refs.append(dict(topic=item.topic, evidence_id=eid, whole_read_fragment=True, also_supports=[]))
                index[eid] = len(refs)
            ref = refs[index[eid] - 1]
            if item.topic != ref['topic'] and item.topic not in ref['also_supports']:
                ref['also_supports'].append(item.topic)
            numbers.append(index[eid])
        paragraphs.append(item.text.strip() + ''.join(f'[[{n}]]' for n in numbers))
    return {**value.model_dump(exclude={'findings'}), 'body': '\n\n'.join(paragraphs), 'citations': refs}


def check_paragraphs(body, citations, records, errors):
    """每段只用明确提交的同版实读片段。把段末引用展开到句末供原校验器核对，不改显示正文。"""
    checked = []
    for i, line in enumerate(body.split('\n')):
        if not line:
            checked.append('')
            continue
        markers = TOPIC_CITATION_GROUP.search(line)
        nums = [int(n) for n in TOPIC_CITATION_MARKER.findall(markers[0])]
        selected = [records.get(citations[n-1].evidence_id) for n in nums]
        versions = {(r.raw_hash, r.payload.get('document_id')) for r in selected if r}
        if len(versions) > 1:
            errors.append({'path': f'findings.{i//2}.evidence_ids', 'type': 'mixed_versions',
                           'expected': '同一段内只引同一版原件。不同文件或版本分别写段落和对应金额。'})
        # 每个句子都须在本段的来源集合中有据可查，跨段不继承引用。
        checked.append(''.join(part + markers[0] for part in topic_sentences(line[:markers.start()])))
    return '\n'.join(checked)


def separate_review_items(args, errors):
    """仅接受已定位到逐段稿的内容问题。任何来源、权限、结构或全局问题都禁止部分交付。"""
    reasons = {'attributed_quote_not_in_source': '引语未能与原文逐字对应',
               'mixed_versions': '同段引用了不同文件或版本'}
    affected = {}
    findings = args['findings']
    for error in errors:
        match = re.fullmatch(r'findings\.(\d+)\.(?:text|evidence_ids)', error.get('path', ''))
        if not match or error.get('type') not in reasons or int(match[1]) >= len(findings):
            return None
        affected.setdefault(int(match[1]), {})[reasons[error['type']]] = None
    if not affected or len(affected) == len(findings):
        return None
    # 重建全部编号和 also_supports，不沿用原稿的笔记、描述或引用序号。
    kept = {k: args[k] for k in ('symbol', 'unresolved') if k in args}
    kept['findings'] = [item for i, item in enumerate(findings) if i not in affected]
    review = [dict(paragraph=i+1, topic=findings[i]['topic'], reason='；'.join(affected[i]),
                   text=findings[i]['text']) for i in sorted(affected)]
    return kept, review


class TopicReportTools:
    """复用 SourceCollection 的锁、交付清单与已读原件。只有整份报告通过才发布并暂存可选笔记。"""

    def _resume_findings(self, args):
        """在同一把锁内按旧下标一次性替换。禁止夹带其他提交形式或复用旧笔记的引用序号。"""
        if not isinstance(args, dict) or not ('draft_id' in args or 'edits' in args):
            return args
        draft = self._finding_retry
        if not self.collecting or (draft and draft[1] != self.research_plan.revision):
            draft = None
        revision = TopicReportRevision.model_validate(args, context={'draft': draft})
        base = deepcopy(draft[2])
        changes = {edit.index: [f.model_dump() for f in edit.replace_with] for edit in revision.edits}
        base['findings'] = [part for i, item in enumerate(base['findings']) for part in changes.get(i, [item])]
        if 'unresolved' in revision.model_fields_set:
            base['unresolved'] = [item.model_dump() for item in revision.unresolved]
        return base

    def report_arguments(self, args):
        """Hook 和执行器共用同一解析。只展开本任务、当前计划版本的回执，照常校验所有引用。"""
        with self.lock:
            args = self._resume_findings(args)
        if isinstance(args, dict) and 'wiki_note' in args:
            # 附带判断不是报告正文。独立核验，不能让坏草稿占用交付纠错次数。
            args = {k: v for k, v in args.items() if k != 'wiki_note'}
        if isinstance(args, dict) and 'findings' in args:
            with self.lock:
                value = TopicFindingSubmission.model_validate(args)
                return expand_findings(resolve_findings(value, self.report_refs.catalog(self)))
        if not isinstance(args, dict) or not isinstance(args.get('citations'), str):
            return args
        with self.lock:
            candidate = self._citation_retry
            if (candidate and self.collecting and candidate[0] == args['citations']
                    and self.research_plan.revision == candidate[1] and args.get('symbol') == self.request.symbol):
                return {**args, 'citations': deepcopy(candidate[2])}
            # 保留原输入，由现有 Schema 拒绝未签发、已失效或其他任务的引用号。
            return args

    def _stage_topic_note(self, draft, numbers, report):
        """只在正文通过后暂存。本次引用可能已去重，先映射到最终报告，不把模型编号当证据 ID。"""
        if not getattr(self.topic_request, 'allow_wiki_save', True):
            return 'disabled'
        if report['status'] != 'complete':
            return 'partial'
        if draft == {'action': 'skip'}:
            return 'skipped'
        try:
            note = TopicWikiNote.model_validate(draft)
            refs = list(dict.fromkeys(n for i in note.source_numbers for n in numbers[i]))
            if len(refs) > 4:
                return 'invalid'
        except (KeyError, ValueError):
            return 'invalid'
        self.topic_wiki_draft = {**note.model_dump(exclude_none=True), 'source_numbers': refs}
        return 'pending'

    def submit_topic_report(self, args):
        """保存可自由排版的正文；引用、未核事项及覆盖状态通过契约核对。"""
        with self.lock:
            self._begin('submit_topic_report', args, set(args))
            args = self._resume_findings(args)
            return self._check_and_commit_report(args)

    def _check_and_commit_report(self, args, review_items=()):
        """在提交锁内重新展开并核验整份报告。只允许一次隔离再核验，不额外扣工具调用。"""
        expanded = self.report_arguments(args)
        value = TopicReportSubmission.model_validate(expanded)
        self._citation_retry = None
        self._finding_retry = None
        if isinstance(args.get('citations'), str):
            self.recorder.record('topic_citations_reused', {'ref': args['citations'],
                'revision': self.research_plan.revision,
                'evidence_ids': [c.evidence_id for c in value.citations]})
        questions = self.research_plan.questions
        sources, errors, valid_numbers, covered, citation_texts = [], [], [], set(), {}
        quote_numbers, citation_numbers = {}, {}
        # 排除代码示例，同时保留原正文行号，供模型定位需要重交的段落。
        body, mirrored = (repeat_exact_table_markers(value.body, value.citations, self.records)
                          if not TOPIC_MARKDOWN_CODE.search(value.body) else (value.body, []))
        prose = (check_paragraphs(body, value.citations, self.records, errors) if 'findings' in args
                 else TOPIC_MARKDOWN_CODE.sub(lambda m: re.sub(r'[^\r\n]', ' ', m[0]), body))
        markers = set(TOPIC_CITATION_MARKER.findall(prose))
        allowed = {str(n) for n in range(1, len(value.citations) + 1)}
        if not TOPIC_CITATION_MARKER.sub('', prose).strip():
            errors.append({'path': 'body', 'expected': '提供用户可以阅读的 Markdown 正文。'})
        if unknown := markers - allowed:
            errors.append({'path': 'body', 'expected': '正文须用 [[1]]、[[2]] 等编号，对应 citations 的位置。',
                           'unknown_markers': sorted(unknown)})
        for index, citation in enumerate(value.citations):
            number = index + 1
            question = questions.get(citation.topic)
            record = self.records.get(citation.evidence_id)
            path = f'citations.{index}'
            if 'findings' in args and (not record or re.fullmatch(r'[PE]\d+', citation.evidence_id)):
                # 已签发的短号此时已展开为真实 ID。剩余短号和不存在的长号都不能成为来源。
                affected = [i for i, item in enumerate(args['findings']) if citation.evidence_id in item['evidence_ids']]
                for field in ([f'findings.{i}.evidence_ids' for i in affected] or [path]):
                    errors.append({'path': field, 'type': 'finding_reference', 'invalid_id': citation.evidence_id,
                                   'expected': '此编号不在本专题当前实读目录。核对文件和页码后替换或删去，不可猜号。'})
                continue
            if not question or not record or record.symbol != value.symbol:
                errors.append({'path': path, 'expected': '引用本专题已有的topic和本次归档证据ID。',
                               'available_topics': list(questions)})
                continue
            related = citation.also_supports
            if related and (len(set(related)) != len(related)
                    or citation.topic in related or any(
                        t not in questions or questions[t]['evidence_requirement'] != question['evidence_requirement']
                        for t in related)):
                errors.append({'path': path + '.also_supports',
                               'expected': '只填同一原文直接支持且证据类型相同的其他交付编号，不重复。'})
                continue
            source, problem = self.topic_report_source(citation, question, record)
            if problem:
                if record.is_read_original_fragment:
                    # 仅参与诊断，绝不进入 valid_numbers、sources 或覆盖统计。
                    citation_texts[number] = record.payload['excerpt']
                errors.append({'path': path, 'expected': problem,
                               'basis': self.citation_hint(record)})
                continue
            valid_numbers.append(number)
            if str(number) not in markers:
                hint = {}
                if record.is_read_original_fragment:
                    hint = {'page': record.payload.get('physical_page'), 'quote': (citation.quote or '')[:86]}
                errors.append({'path': path, 'expected': f'正文对应说法旁缺少 [[{number}]]。'
                               '补在本条原文支持的说法旁，保留其他说法已有的编号。', **hint})
                continue
            covered.add(citation.topic)
            covered.update(related)
            if related:
                source['also_supports'] = related
            # read_fragment 的回执绑定实读范围。structural metric 只核对所选财务行，不能借同记录的其他指标。
            citation_texts[number] = (record.payload['excerpt'] if citation.quote is not None or citation.whole_read_fragment else
                                      source['verified_excerpt'] if citation.metric is not None else '')
            # 只合并同题、同版本、同读页范围及同原句。读页和提取记录各自继续留存。
            if citation.quote is not None and record.raw_hash:
                identity = (citation.topic, tuple(related), record.raw_hash, record.payload['read_receipt_id'],
                            compact(source['verified_excerpt']), citation_texts[number])
                target = quote_numbers.setdefault(identity, len(sources) + 1)
            else:
                target = len(sources) + 1
            citation_numbers[number] = target
            if target > len(sources):
                sources.append(source)
        headings = set(verified_topic_headings(prose, questions, value.citations, self.records))
        errors.extend(topic_missing_markers(prose, headings))
        errors.extend(attributed_quote_errors(prose, citation_texts))
        errors.extend(misplaced_topic_passages(prose, value.citations, self.records, citation_texts))
        errors.extend(topic_read_scope_errors(prose, self.records))
        errors.extend(topic_page_errors(prose, value.citations, self.records))
        errors.extend(topic_document_label_errors(prose, value.citations, self.records))
        unresolved = {}
        for index, item in enumerate(value.unresolved):
            question = questions.get(item.topic)
            if not question or not item.detail.strip() or (item.topic in unresolved and 'findings' not in args):
                errors.append({'path': f'unresolved.{index}', 'expected': '填写已计划且未重复的 topic 和具体未核实内容。'})
            elif question['status'] == 'answered':
                errors.append({'path': f'unresolved.{index}', 'expected': '此题已标为 answered。确有未核实要求时先更新问题状态，否则删掉该条。'})
            else:
                # 同一题多条缺口都保留，防止重复 topic 让有依据的全文失效。
                prior = unresolved.get(item.topic)
                detail = item.detail.strip()
                unresolved[item.topic] = (prior + '\n' + detail if prior and detail not in prior.splitlines() else prior or detail)
        if errors:
            if 'findings' in args:
                for problem in errors:
                    if line := re.fullmatch(r'body\.line\[(\d+)\]', problem.get('path', '')):
                        problem['path'] = f'findings.{(int(line[1])-1)//2}.text'
                if self.final_report_attempt and not review_items:
                    split = separate_review_items(args, errors)
                    if split:
                        kept, review = split
                        self.recorder.record('topic_report_review_split', {
                            'errors': errors, 'retained': len(kept['findings']),
                            'withheld_paragraphs': [row['paragraph'] for row in review]})
                        return self._check_and_commit_report(kept, review)
            self.suggest_read_receipts(errors, value)
            issue = ResearchStateError('报告候选未通过核验，整批未提交',
                '修正 errors 指向的字段或正文行并重交；valid_citation_numbers 表示引用自身合法，正文仍须与证据对应。'
                '先用已有编号修正文中标记；仅缺少引用时才在数组末尾追加，并在对应句旁标上新编号。'
                '若移除引用，同时更新正文编号。原问题中仍未核实的要求才写 unresolved。',
                errors=errors, valid_citation_numbers=valid_numbers, report_committed=False,
                topics_without_citation=sorted(set(questions)-covered-set(unresolved)))
            issue.feedback.update(stage='collection', code='TOPIC_REPORT_REJECTED')
            if 'findings' in args:
                token = 'draft-' + uuid4().hex[:16]
                self._finding_retry = (token, self.research_plan.revision,
                                       deepcopy({k: v for k, v in args.items() if k != 'wiki_note'}))
                self._finding_feedback(issue.feedback, token, args, value)
            elif len(valid_numbers) == len(value.citations):
                token = 'refs-' + uuid4().hex[:16]
                self._citation_retry = (token, self.research_plan.revision, deepcopy(expanded['citations']))
                issue.feedback.update(reuse_citations=token,
                    repair='现有引用均已核验。只改正文或缺口时，citations 直接填字符串 ' + token +
                           '，按下表在正文使用原编号。仅更换、增删引用时才传完整数组。',
                    verified_references=[{'marker': f'[[{n}]]', 'topic': ref.topic,
                        'page': self.records[ref.evidence_id].payload.get('physical_page'),
                        'excerpt': (ref.quote or ref.metric or '披露日期')[:60]}
                        for n, ref in enumerate(value.citations, 1)])
            # 本机保留完整错误清单，工具回执按长度裁剪。
            self.recorder.record('topic_report_rejected', issue.feedback)
            raise issue
        if any(v['status'] == 'started' for v in [*self.attempts.values(), *self.opened.values(), *self.web_searches]):
            raise ResearchStateError('已有取证还在执行', '等已有工具返回，再提交当前报告。')
        if review_items:
            for topic in dict.fromkeys(item['topic'] for item in review_items):
                missing = [str(item['paragraph']) for item in review_items if item['topic'] == topic]
                note = f"原稿第{'、'.join(missing)}段待复核，已从正文移出。"
                unresolved[topic] = (unresolved.get(topic, '') + ' ' + note).strip()
        for topic, question in questions.items():
            if topic not in covered:
                unresolved.setdefault(topic, f'{topic} 未明确关联依据，待核对：' + question['question'])
        gaps = list(dict.fromkeys([*unresolved.values(), *(f'{kind} 未取得可核验的来源结果'
            for kind in self.topic_request.required_sources if self.attempts.get(kind, {}).get('status') != 'ok')]))
        body = body.strip()
        deduplicated = len(sources) < len(value.citations)
        if deduplicated:
            body = renumber_topic_citations(body, citation_numbers)
        # 只在整份报告通过时原子保存；已经归档的取证不随报告拒绝回滚。
        report = {'symbol': self.request.symbol, 'title': f'{self.topic_request.stock} · {self.topic_request.period}研究报告',
                  'status': 'partial' if gaps else 'complete', 'body': body, 'sources': sources,
                  'unresolved': [{'topic': topic, 'detail': detail} for topic, detail in unresolved.items()], 'gaps': gaps}
        if review_items:
            report.update(delivery='reviewed_partial', review_items=review_items)
        note_numbers = {k: [v] for k, v in citation_numbers.items()}
        if 'findings' in args:
            note_numbers, groups = reference_numbers(args['findings'], self.report_refs.catalog(self),
                                                     value.citations, citation_numbers)
            if groups:
                report['citation_groups'] = groups
        report['report_id'] = 'topic-report:' + hashlib.sha256(json.dumps(report, ensure_ascii=False,
            sort_keys=True).encode()).hexdigest()[:24]
        atomic_text(self.run_dir / 'topic-report.json', json.dumps(report, ensure_ascii=False, indent=2))
        self.topic_report, self.collecting = report, False
        note_status = {}
        if 'wiki_note' in args:
            self.topic_wiki_status = self._stage_topic_note(args['wiki_note'], note_numbers, report)
            note_status['wiki_note'] = self.topic_wiki_status
            self.recorder.record('topic_wiki_draft', {'report_id': report['report_id'], **note_status})
        if mirrored:
            self.recorder.record('topic_table_reference_repeated', {'report_id': report['report_id'], 'rows': mirrored})
        if deduplicated:
            self.recorder.record('topic_report_citations_deduplicated', {'report_id': report['report_id'],
                'number_map': citation_numbers, 'submitted_evidence_ids': [item.evidence_id for item in value.citations]})
        self.recorder.record('topic_report_committed', report)
        return self._end('submit_topic_report', {'status': 'report_accepted', 'report_id': report['report_id'],
            **note_status,
            **({'delivery': 'reviewed_partial', 'withheld_count': len(review_items)} if review_items
               else self._save_document_topics(value.document_topics)),
            'coverage': report['status'], 'gaps': gaps})

    def _finding_feedback(self, feedback, token, args, value):
        """把原页位置和候选引文映射回可复制的短号，不自动增补依据或改写报告。"""
        catalog = self.report_refs.catalog(self)
        short = {ids[0]: key for key, (ids, _) in catalog.items() if len(ids) == 1}
        keys = {str(n): short.get(ref.evidence_id, ref.evidence_id) for n, ref in enumerate(value.citations, 1)}
        for error in feedback['errors']:
            if error.get('type') == 'mixed_versions':
                idx = int(error['path'].split('.')[1])
                versions = {}
                for key in args['findings'][idx]['evidence_ids']:
                    eid = catalog[key][0][0] if key in catalog else key
                    record = self.records.get(eid)
                    if record:
                        label = str(record.payload.get('title') or record.period_end)[:44] + ' · ' + record.raw_hash[:8]
                        versions.setdefault(label, []).append(key)
                error['split_by_document'] = versions
            for hit in error.get('read_matches_check_period_and_version', []):
                if hit['evidence_id'] in short:
                    hit['report_ref'] = short[hit.pop('evidence_id')]
        if any(e.get('type') in ('mixed_versions', 'finding_reference') for e in feedback['errors']):
            pages = {}
            for eid, key in short.items():
                record = self.records[eid]
                title = str(record.payload.get('title') or record.period_end)[:44] + ' · ' + record.raw_hash[:8]
                pages.setdefault(title, {})[key] = record.payload['physical_page']
            feedback['read_pages_by_document'] = pages
        feedback.update(draft_id=token, paragraph_count=len(args['findings']), reference_ids=keys,
            next_action='优先用 submit_topic_report 只传 symbol、draft_id、edits。每项含 index（findings.N 的 N，从 0 起）和 '
                        'replace_with（替换该段的完整段落数组，每段填 topic、text、evidence_ids）。按文件拆段。'
                        '只改错段，不重复未改段。缺口有变化才重传完整 unresolved。不可照抄 invalid_id，按原页核对候选。也可另交完整 findings。')

    def suggest_read_receipts(self, errors, value):
        """指出已读原句还能在哪里找到。禁止跨任务补原件，候选仍需重新绑定和整体验证。"""
        pages = [record for record in self.records.values() if record.is_read_original_fragment
                 and record.symbol == value.symbol and record.payload.get('source_identity_verified') is not False
                 and record.payload.get('publication_date_verified') is not False]
        # 同一张表常有成组错引。限制候选查找工作量，全部错误仍参与拒绝判定。
        for error in errors[:80]:
            ref = re.fullmatch(r'citations\.(\d+)', error['path'])
            text = value.citations[int(ref[1])].quote if ref else error.get('quotation')
            if not text or len(compact(text)) < 6:
                continue
            hits = []
            refs = error.get('citation_numbers') or []
            original = [self.records.get(value.citations[n-1].evidence_id) for n in refs if 1 <= n <= len(value.citations)]
            hashes = {r.raw_hash for r in original if r}
            for record in sorted(pages, key=lambda r: r.raw_hash not in hashes):
                excerpt = record.payload['excerpt']
                if compact(text) not in compact(excerpt):
                    continue
                hint = self.citation_hint(record)
                hits.append({k: hint[k] for k in ('evidence_id', 'document_id', 'page')})
                if hashes:
                    hits[-1]['same_version'] = record.raw_hash in hashes
                if len(hits) == 3:
                    break
            if hits:
                error['read_matches_check_period_and_version'] = hits

    def citation_hint(self, record):
        """返回当前已读依据的类型、原页和短定位。模型仍须显式选择依据，不能自动替换错引。"""
        payload = record.payload
        hint = {'evidence_id': record.evidence_id}
        if record.is_read_original_fragment:
            receipt = self.document_access.receipts.get(payload['read_receipt_id'], {})
            hint.update(field='quote', document_id=payload.get('document_id'), page=payload.get('physical_page') or receipt.get('page'),
                        excerpt_start=payload['excerpt'][:140])
        elif record.kind == 'financial' and payload.get('rows'):
            hint.update(field='metric', keys=list(payload['rows'])[:10])
        elif payload.get('items'):
            hint.update(field='publication', only='official_publication')
        elif record.kind == 'document' and payload.get('document_id'):
            # 仅给出本任务同一原件版本的候选；不把打开预览升级为实读或自动替换引文。
            hint.update(field=None, document_id=payload['document_id'], status='opened_only',
                        read_pages=[{'page': r.payload.get('physical_page'), 'evidence_id': r.evidence_id}
                            for r in self.records.values() if r.is_read_original_fragment
                            and r.symbol == record.symbol and r.raw_hash and r.raw_hash == record.raw_hash
                            and r.payload.get('document_id') == payload['document_id']][:8])
        else:
            hint.update(field=None)
        return hint

    def report_diagnostics(self, inputs):
        """Schema 先拒绝时也指出可见的正文漏标和可用依据，不产生提交或新阅读收据。"""
        if isinstance(inputs, dict) and ('draft_id' in inputs or 'edits' in inputs):
            return {'repair': '用最近一次 draft_id 和 edits 修正原稿，同次按原下标替换。不能同时传 findings 或 citations。'}
        if isinstance(inputs, dict) and 'findings' in inputs:
            return {'repair': '每项 findings 只含 topic、一个自然段 text 和同版实读 evidence_ids。'
                              '按 errors 所列字段修改，保留必要依据。重交完整 findings，不要改用 body、citations 或手写标号。'}
        if isinstance(inputs, dict) and isinstance(inputs.get('citations'), str):
            resolved = self.report_arguments(inputs)
            if inputs is resolved:
                return {'repair': '该组引用号无效。只可沿用本专题同一计划版本最近签发的 reuse_citations，否则重交完整引用数组。'}
            inputs = resolved
        if not isinstance(inputs, dict):
            return {}
        body, citations = inputs.get('body'), inputs.get('citations')
        if not isinstance(body, str) or len(body) > TOPIC_REPORT_CHAR_LIMIT or not isinstance(citations, list):
            return {}
        prose = TOPIC_MARKDOWN_CODE.sub(lambda m: re.sub(r'[^\r\n]', ' ', m[0]), body)
        numbers = set(TOPIC_CITATION_MARKER.findall(prose))
        hints, missing, used = {}, [], set()
        for number, item in enumerate(citations[:TOPIC_CITATION_LIMIT], 1):
            if str(number) not in numbers:
                missing.append(number)
            if not isinstance(item, dict):
                continue
            if isinstance(item.get('topic'), str):
                used.add(item['topic'])
                if isinstance(item.get('also_supports'), list):
                    used.update(t for t in item['also_supports'] if isinstance(t, str))
            eid = item.get('evidence_id')
            if isinstance(eid, str) and eid in self.records and eid not in hints:
                hints[eid] = self.citation_hint(self.records[eid])
        body_errors = topic_missing_markers(prose)
        unknown = numbers - {str(i) for i in range(1, min(len(citations), TOPIC_CITATION_LIMIT) + 1)}
        if unknown:
            body_errors.append({'path': 'body', 'unknown_markers': sorted(unknown),
                                'expected': '标号必须对应实际提交的引用。补齐实读依据，或移除未核实的说法。'})
        return {'body_errors': body_errors, 'unused_citation_numbers': missing,
                'topics_without_citation': sorted(set(self.research_plan.questions) - used),
                'available_bases': list(hints.values())}

    def topic_report_source(self, citation, question, record):
        """用原有证据规则核验引用，保留可核查摘录和来源定位。"""
        payload = record.payload
        source = {'evidence_id': record.evidence_id, 'href': record.source_uri, 'locator': record.locator,
                  'title': payload.get('title') or payload.get('period') or '官方披露原文'}
        period_end = self.topic_request.report_period_end
        evidence_period = record.period_end
        if (record.kind == 'document' and not record.is_read_original_fragment
                and citation.publication is None):
            return None, ('这是打开文件的编号，不能支持正文。改引同版实读页的 evidence_id 和 quote；'
                          '没有实读页时先读页或删去附加说法，未核实的交付项列入 unresolved。')
        if (not evidence_period and (citation.quote is not None or citation.whole_read_fragment) and record.is_read_original_fragment
                and record.source_type == 'official_disclosure_web'):
            # 公告类别可能没有期末字段。只用标题中唯一的期间，并继续核对逐字原文。
            evidence_period = report_period_end(payload.get('title'))
        if period_end and citation.publication is None and evidence_period != period_end.isoformat():
            return None, '正文依据的报告期须与已确认的report_period_end一致。'
        if citation.publication is not None:
            if question.get('evidence_requirement') != 'official_publication':
                return None, '该topic需要正文，不接受publication；日期只用于限定原件时，删除本段并保留已核验的metric或quote。'
            item = find_disclosure_publication(record, self.request.symbol, citation.publication, self.end)
            if item is None:
                return None, '披露日期段须引用同标的、同文档、同日期且符合截止的官方目录。'
            source.update(href=item['url'], title=item['title'], locator=f'官方披露目录 · {item["publication_date"]}')
            text = f'《{item["title"]}》的披露日期为 {item["publication_date"]}。'
        elif question.get('evidence_requirement') == 'official_publication':
            return None, '只核对披露日期的题目请使用publication并引用官方目录。'
        elif citation.metric is not None:
            if record.is_read_original_fragment:
                return None, '此编号是实读片段。保留编号，删掉 metric，改用 quote 复制对应原行，无须另调抽取工具。'
            row = payload.get('rows', {}).get(citation.metric, {}) if record.kind == 'financial' else {}
            if not all(row.get(k) for k in ('label', 'current_period_end', 'current_source_amount', 'source_unit', 'verified_checks')):
                return None, '金额段须使用已核对期间和单位的财务行，先提交读页候选或改用有证据的部分报告。'
            text = (f'{row["label"]}（{"合并口径，" if row.get("scope") == "consolidated" else ""}'
                    f'报告期截至 {row["current_period_end"]}）为 {row["current_source_amount"]} {row["source_unit"]}。')
            if row.get('previous_period_end') and row.get('previous_source_amount') is not None:
                text += f'上年同期（截至 {row["previous_period_end"]}）为 {row["previous_source_amount"]} {row["source_unit"]}。'
            candidate = row.get('model_candidate') or {}
            receipt = self.document_access.receipts.get(candidate.get('read_receipt_id'), {})
            if receipt.get('page'):
                source['href'] = record.source_uri.split('#', 1)[0] + f'#page={receipt["page"]}'
        else:
            text = payload.get('excerpt') if citation.whole_read_fragment else citation.quote
            if (not record.is_read_original_fragment or payload.get('source_identity_verified') is False
                    or payload.get('publication_date_verified') is False or not text or not compact(text)
                    or compact(text) not in compact(payload['excerpt'])):
                return None, '引用实际读页中的原句，确保内容未改字；打开文件或目录不能支持正文。'
            text = text.strip()
            page = payload.get('physical_page') or self.document_access.receipts.get(payload['read_receipt_id'], {}).get('page')
            if type(page) is int and page > 0:
                source['href'] = record.source_uri.split('#', 1)[0] + f'#page={page}'
        if not source['href'].startswith('https://'):
            return None, '使用有可核对 HTTPS 来源链接的公开证据。'
        return {**source, 'topic': citation.topic, 'verified_excerpt': text, 'raw_hash': record.raw_hash,
                'published_at': item['publication_date'] if citation.publication is not None else record.published_at}, None
