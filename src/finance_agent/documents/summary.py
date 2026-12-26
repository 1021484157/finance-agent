"""文档的分层摘录。只处理当前索引的可见文本，不创建读页收据、外部请求或研究结论。"""

from collections import Counter
from bisect import bisect_right
import re

CHAPTER = re.compile(r'^第[一二三四五六七八九十百零\d]+[章节]')


def _sections(pages, headings):
    """优先按书签切分，同页标题保留父子路径。无书签时找节标题，长段按物理页分组。"""
    starts, path, chapters = {}, {}, []
    for item in headings:
        level = item['level']
        path = {k: v for k, v in path.items() if k < level}
        title = item['title'].strip()
        if not re.search(r'[^\W\d_]', title):
            continue  # 一些表格把行号或金额也标成 PDF 书签。
        if level == 1:
            chapters.append((item['page'], title))
        path[level] = title
        starts[item['page']] = list(path.values())[-3:]
    if not starts:
        for number, page in enumerate(pages, 1):
            if page:
                title = re.search(r'(?m)^[ \t]*第[一二三四五六七八九十百零\d]+[章节][^\n]{1,48}$',
                                  page['text'][:320])
                if title and not re.search(r'\.{3}|…{2}', title[0]):
                    starts[number] = [title[0].strip()]
                    chapters.append((number, title[0].strip()))
    starts.setdefault(1, [])
    boundaries = sorted(starts) + [len(pages) + 1]
    blocks = []
    for first, after in zip(boundaries, boundaries[1:]):
        for page in range(first, after, 20):
            blocks.append((page, min(page + 19, after - 1), starts[first]))
    # 同页可以有两节，共用物理页入口，不能因为后一个标题覆盖了前一个就丢掉目录项。
    formal = [(p, t) for p, t in chapters if CHAPTER.match(re.sub(r'\s+', '', t))]
    return blocks, sorted(formal or chapters, key=lambda x: x[0])


def _candidates(pages, first, last):
    """保留原始字符偏移。弱化重复页眉、页脚和纯数值行，不拼接表格数字。"""
    for number in range(first, last + 1):
        page = pages[number - 1]
        if not page:
            continue
        for match in re.finditer(r'[^\s。！？][^\n。！？]*[。！？]?', page['text']):
            text = match[0].rstrip()
            if len(text) > 140:
                # 长行优先在句末结束，避免把截断的金额读作完整数字。
                stop = re.search(r'[.!?](?=\s)', text[:140])
                text = text[:stop.end()] if stop else re.sub(r'[\d,.\-]+$', '', text[:140]).rstrip()
            key = re.sub(r'[\s\d，,.-]+', '', text).casefold()
            if len(key) >= 4:
                yield key, number, match.start(), text


def summarize_sections(index, headings):
    """从各节抽取有区分度的原句作导航。缺页、无文本、页内截断分别计数，不推定全文已读。"""
    pages = index['pages']
    blocks, chapters = _sections(pages, headings)
    frequency = Counter(key for key, *_ in _candidates(pages, 1, len(pages)))
    sections = []
    for first, last, path in blocks:
        section = {'page': first, 'end_page': last, 'heading_path': path}
        best = max(_candidates(pages, first, last),
                   key=lambda c: min(len(c[0]), 60) / frequency[c[0]], default=None)
        if best:
            _, page, offset, text = best
            section['excerpt_hint'] = {'page': page, 'offset': offset, 'text': text}
            if not headings and not path and frequency[best[0]] == 1 and not chapters:
                section['lead'] = text[:60]
        sections.append(section)
    if not chapters:
        chapters = [(s['page'], s['lead']) for s in sections if 'lead' in s]
    starts = [s['page'] for s in sections]
    directory = [{'title': title[:60], 'page': page, 'offset': bisect_right(starts, page) - 1}
                 for page, title in chapters[:12]]
    text_pages = sum(bool(page and page['text'].strip()) for page in pages)
    shortened = sum(bool(page and page.get('truncated')) for page in pages)
    outline = {'summary_kind': 'extractive_navigation_only', 'total_pages': index['total_pages'],
               'page_limit': len(pages), 'indexed_pages': index['indexed_pages'], 'text_pages': text_pages,
               'shortened_pages': shortened, 'unindexed_pages': index['total_pages'] - index['indexed_pages'],
               'partial': text_pages < index['total_pages'] or bool(shortened),
               'section_count': len(sections), 'chapters': directory, 'chapters_truncated': len(chapters) > len(directory)}
    return outline, sections
