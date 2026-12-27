"""本地研究 Wiki。分别索引原件和可复用的研究判断，保留证据和修订记录。"""

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from finance_agent.data.clock import decision_time, known_at_decision
from finance_agent.memory.files import read_pdf_pages, verified_pdf_bytes, write_archived_pdf
from finance_agent.memory.wiki_catalog import (
    CATALOG_KEYS, CATEGORIES, LEVELS, TAG_LIMIT, TAG_SIZE, catalog_fields, matches_catalog, note_catalog, note_summary,
)
from finance_agent.memory.wiki_search import rank_notes
from finance_agent.paths import WEB
from finance_agent.data.storage import atomic_text
from finance_agent.models import now_iso
from hashlib import sha256
from html import escape
from string import Template
from threading import RLock
from urllib.parse import urlsplit
from typing import Literal
from pydantic import Field, StrictInt
from finance_agent.models import Model


WIKI_ID = r"[a-f0-9]{64}"
PAPER_INDEX_LINK = "[历史模拟复盘](paper-reviews/index.md)"
ADVISOR_TRACE_ID = r"[0-9]{8}T[0-9]{6}Z_advisor_[a-f0-9]{8}"
PUBLIC_TOPIC_ID = r"advisor_research_[a-f0-9]{32}"
WIKI_MAX_PDF_BYTES = 10_000_000
NOTE_FIELDS = {"title": 80, "finding": 220, "analysis": 260, "next_check": 160}
REVIEW_DAYS = {"filing": 90, "broker": 30, "web": 7}
FRESHNESS_LABELS = {"current": "待到期复核", "due": "需要复核", "unknown": "复核日未设置"}


class WikiDependency(Model):
    """依据指向实际读过的笔记版本，必要时定位其中一条断言。"""
    id: str = Field(pattern=f'^{WIKI_ID}$')
    version: str = Field(min_length=1, max_length=48)
    claim: int | None = Field(default=None, strict=True, ge=1)


class WikiClaim(Model):
    """简短的可复用判断。依据使用本轮读出的笔记及原文编号。"""
    text: str = Field(min_length=1, max_length=240)
    kind: Literal['fact', 'company_statement', 'interpretation']
    notes: list[WikiDependency] = Field(default_factory=list, max_length=4,
        description='读到笔记正文时用这里，复制笔记的 id 和 version。')
    source_numbers: list[StrictInt] = Field(default_factory=list, max_length=4,
        description='仅用于本轮确实回读原页的来源编号。只读笔记时省略此字段，历史链接编号不能填在这里。')


class WikiCorrection(Model):
    """用本轮核对的两份公开原文记录一个明确的更正关系。"""
    old_source: int = Field(strict=True, ge=1)
    new_source: int = Field(strict=True, ge=1)
    metric: str = Field(min_length=2, max_length=60, description="逐字复制新旧两份已核验引文共有的指标名称。")
    scope: str = Field(min_length=2, max_length=30, description="逐字复制两份已核验引文共有的统计口径。")


class WikiSynthesis(Model):
    """与普通判断同库的版本化概括。"""
    tracking_quote: str | None = Field(default=None, min_length=2, max_length=160,
        description="仅首次开启持续跟踪时，逐字引用本轮明确要求跟踪的原句。仅保存一次或沿用已有跟踪时省略。")
    topic: str = Field(min_length=2, max_length=60)
    description: str = Field(min_length=1, max_length=120)
    review_next: str = Field(default='核对后续披露与更正。', min_length=1, max_length=160)
    claims: list[WikiClaim] = Field(min_length=1, max_length=5,
        description='每一条（包括 interpretation）独立填非空的 source_numbers 或 notes。待核问题放 review_next。')
    retain_claims: list[StrictInt] = Field(default_factory=list, max_length=4,
        description='仅修订时使用。复制当前概括中未受影响的断言编号，保留原已核对依据。')
    corrections: list[WikiCorrection] = Field(default_factory=list, max_length=2,
        description="根据两版实读原页判断正式替代关系。登记后依赖旧页的笔记会待复核。用户有保留、要求暂缓或证据不充分时省略。")


def attachment_receipt(info, result):
    """将本轮真正取到文字的附件页标为可入库证据。"""
    pages = [part["页码"] for part in result["片段"] if part["文本"].strip()]
    if not pages:
        return None
    return {"id": info["id"], "title": info["name"], "kind": "attachment", "page_count": info["pages"],
            "pages": pages, "limitations": []}


def disclosure_receipts(rows):
    """只接收工具已打开并核验身份的定期报告。"""
    receipts = []
    for row in rows:
        report = row.get("latest_report", {})
        if not report.get("原件指纹") or not report.get("已读页码"):
            continue
        receipts.append({"id": report["原件指纹"], "title": report["标题"], "kind": "disclosure",
                         "stock": row["股票"], "symbol": row["代码"], "period": report["报告期"],
                         "published": report["披露日期"], "original_url": report["原件链接"],
                         "pages": report["已读页码"], "page_count": report["原件页数"],
                         "limitations": report.get("缺项", [])})
    return receipts


def wiki_pdf_url(identifier, page):
    return f"/api/wiki/pdf/{identifier}#page={page}"


def is_wiki_pdf_url(url):
    return isinstance(url, str) and bool(re.fullmatch(rf"/api/wiki/pdf/{WIKI_ID}#page=[1-9][0-9]*", url))


def research_source_url(url):
    """允许已读的本机 PDF 页和公开 HTTPS 证据。"""
    parsed = urlsplit(url)
    return is_wiki_pdf_url(url) or (parsed.scheme == "https" and parsed.hostname and parsed.username is None)


def add_wiki_receipt(receipts, receipt):
    """同轮同一份文件合并实际已读页，优先保留正式披露的文档属性。"""
    existing = receipts.get(receipt["id"], {})
    metadata = existing if existing.get("kind") == "disclosure" else receipt
    receipts[receipt["id"]] = {**metadata, "pages": sorted(set(receipt["pages"]) | set(existing.get("pages", [])))}


def wiki_group(document):
    """同一股票同报告期或同名附件视作可对照的版本，保留各自原件。"""
    if document.get("symbol") and document.get("period"):
        return document["symbol"] + ":" + document["period"]
    name = re.sub(r"(?:[（(]?(?:更正后|更正版|修订版)[）)]?)?(?:\.pdf)?$", "", document["title"], flags=re.I)
    return "attachment:" + name.strip().casefold()


def beijing_day(timestamp):
    return datetime.fromisoformat(timestamp).astimezone(timezone(timedelta(hours=8))).date().isoformat()


def note_periods(note):
    """目录、详情与回读使用同一期间。旧判断仅在全部财报来源明确指向同一期时补判。"""
    if note.get("periods"):
        return note["periods"]
    if period := note.get("report_period") or note.get("period"):
        return [period]
    sources = note.get("sources") or []
    if not sources or any(s.get("research_kind") != "filing" or not s.get("evidence_on") for s in sources):
        return []
    periods = {s["evidence_on"] for s in sources}
    return list(periods) if len(periods) == 1 else []


def note_timing(note, *, today=None):
    """根据已读证据设复核窗口。缺少资料时点的旧笔记保留未知。"""
    def as_date(value):
        try:
            return date.fromisoformat(value) if isinstance(value, str) else None
        except ValueError:
            return None

    observed = set()
    suggested = []
    for source in note["sources"]:
        evidence_day = as_date(source.get("evidence_on"))
        if evidence_day:
            observed.add(evidence_day.isoformat())
        start, kind = as_date(source.get("review_from")), source.get("research_kind")
        if start and kind in REVIEW_DAYS:
            suggested.append((start + timedelta(days=REVIEW_DAYS[kind])).isoformat())
    review_on = note.get("review_on") or min(suggested, default=None)
    today = today or beijing_day(now_iso())
    state = "unknown" if not review_on else ("due" if today >= review_on else "current")
    return {"evidence_dates": sorted(observed), "review_on": review_on, "freshness": FRESHNESS_LABELS[state]}


def wiki_source_version(source):
    """对原件页或片段建立稳定身份。同份档案被不同专题引用时共用此身份。"""
    return [source.get('raw_hash') or source['href'], source['href']]


def topic_original(note, source):
    """只沿用已发布的原件或本笔记修订时实际回读的同一原件，不能借其他笔记的权限。"""
    if not (source and source.get("evidence_id") and source.get("raw_hash")
            and re.fullmatch(PUBLIC_TOPIC_ID, source.get("task_id", ""))):
        return False
    read = source.get("wiki_read") or {}
    return bool(note.get("topic_report_id") or (note.get("kind") != "synthesis"
                and read.get("id") == note["id"] and read.get("evidence_id") == source["evidence_id"]))


def versioned_source(note, source):
    """本版实际引用的专题原文从本版回读，原始回执和历史版本保持不变。"""
    if not topic_original(note, source):
        return source
    return {**source, "wiki_read": {"id": note["id"], "version": note["saved_at"],
                                    "evidence_id": source["evidence_id"]}}


def wiki_action(params, *, note_reads=None):
    """两个入口共用目标校验。模型选择动作，更新必须指向本轮读到的具体版本。"""
    if not isinstance(params, dict):
        raise ValueError("笔记操作必须是对象")
    # 聊天也可用正文、笔记编号或跳过答复表达动作。指定编号仍须核实已读版本。
    action = params.get("action", "skip" if "skip_reply" in params else "update" if "note_id" in params else "create")
    if action == "skip":
        if params.keys() - {"action", "skip_reply"}:
            raise ValueError("跳过时不能同时提交笔记")
        if "skip_reply" in params and (not isinstance(params["skip_reply"], str)
                                      or not 1 <= len(params["skip_reply"].strip()) <= 600):
            raise ValueError("跳过答复须为 1 到 600 字")
        return action
    if "skip_reply" in params:
        raise ValueError("保存时不能填写跳过答复")
    if action == "create":
        if {"note_id", "expected_version"} & params.keys():
            raise ValueError("新建不能指定已有笔记或版本")
    elif action == "update":
        identifier, version = params.get("note_id"), params.get("expected_version")
        if (not isinstance(identifier, str) or not re.fullmatch(WIKI_ID, identifier)
                or not isinstance(version, str) or not version
                or (note_reads is not None and (identifier, version) not in note_reads)):
            raise ValueError("修订前先读当前笔记，复制同一条的 note_id 与 expected_version")
    else:
        raise ValueError("笔记操作只接受 create、update 或 skip")
    return action


class AdvisorWiki:
    """存储、检索和逐页回读。Markdown 是可浏览视图，JSON 保存来源与版本关系。"""

    def __init__(self, root, *, read_only=False, use_vectors=True):
        self.root = root
        self.lock = RLock()
        self.read_only = read_only
        self._vector_cache = {} if use_vectors else None
        if read_only:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        index = self.root / "index.md"
        if not index.is_file():
            atomic_text(index, self.render_index())
        elif PAPER_INDEX_LINK not in (existing := index.read_text(encoding="utf-8")):
            atomic_text(index, existing.rstrip() + "\n\n" + PAPER_INDEX_LINK + "\n")
        paper_index = self.root / "paper-reviews/index.md"
        if not paper_index.is_file():
            atomic_text(paper_index, "# 历史模拟复盘\n\n暂无已结算的决策区间。\n")

    def _path(self, folder, identifier, suffix):
        """只允许读取 Wiki 自己注册的内容地址，不接受用户路径。"""
        if not isinstance(identifier, str) or not re.fullmatch(WIKI_ID, identifier):
            raise ValueError("研究原件编号无效")
        path = self.root / folder / (identifier + suffix)
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("研究原件路径超出 Wiki 目录")
        return path

    @staticmethod
    def _visible_document(doc):
        """历史视图只用截至决策时存在的分析重建页码和数量，不能从现行索引推知后续修订。"""
        at = decision_time()
        if not at:
            return doc
        if not doc.get("published") or doc["published"] > at.date().isoformat():
            return None
        analyses = [entry for entry in doc["analyses"] if known_at_decision(entry)]
        if not analyses:
            return None
        return {**doc, "analyses": analyses, "saved_at": analyses[0]["saved_at"],
                "pages": sorted({page for entry in analyses for page in entry["pages"]})}

    def _documents(self):
        docs = []
        for path in (self.root / "sources").glob("*.json"):
            if re.fullmatch(WIKI_ID, path.stem) and path.resolve().is_relative_to(self.root.resolve()):
                if doc := self._visible_document(json.loads(path.read_text(encoding="utf-8"))):
                    docs.append(doc)
        return sorted(docs, key=lambda item: (item["saved_at"], item["id"]), reverse=True)

    def _document(self, identifier):
        path = self._path("sources", identifier, ".json")
        if not path.is_file():
            raise FileNotFoundError("Wiki 中没有这份原件")
        doc = self._visible_document(json.loads(path.read_text(encoding="utf-8")))
        if not doc:
            raise ValueError("Wiki 原件不满足本次历史时点")
        if doc.get("id") != identifier:
            raise ValueError("Wiki 原件索引与请求的指纹不一致")
        return doc

    def research_notes(self, query="", limit=None, *, trash=False, symbols=None, current_only=False,
                       published_through=None, report_period=None, prefer=None, keywords=(), diagnostics=None,
                       filters=None):
        """先限定股票、时点和有效版本，再检索。空查询沿用原有按日期浏览的顺序。"""
        with self.lock:
            notes = []
            corrections = self.corrections_at(published_through)
            for path in (self.root / "notes").glob("*.json"):
                if re.fullmatch(WIKI_ID, path.stem) and path.resolve().is_relative_to(self.root.resolve()):
                    note = json.loads(path.read_text(encoding="utf-8"))
                    if bool(note.get("deleted_at")) != trash:
                        continue
                    if symbols is not None and note["symbol"] not in symbols:
                        continue
                    note = note if trash and not published_through else self.note_at(note, published_through)
                    if not note:
                        continue
                    if report_period and report_period not in note_periods(note):
                        continue
                    if filters and not matches_catalog(note, filters):
                        continue
                    if current_only and note_timing(note, today=published_through)["freshness"] != FRESHNESS_LABELS["current"]:
                        continue
                    pending = self.needs_review(note, published_through, corrections)
                    if current_only and pending:
                        continue
                    note = {**note, 'wiki_state': 'review' if pending else 'available'}
                    notes.append(note)
            notes.sort(key=lambda n: (n["wiki_state"] == "available", self.evidence_through(n) or "",
                                      n["saved_at"], n["id"]), reverse=True)
            # 未指定研究对象时，语义近似不能把其他股票的判断带入当前会话。
            ranked = rank_notes(notes, query, keywords, current_only=current_only, prefer=prefer,
                                cache=self._vector_cache if symbols and not trash else None,
                                diagnostics=diagnostics)
            page = ranked[:limit]
            if diagnostics is not None:
                # 仅在可见范围内计数，避免通过总数暴露被隔离的股票、版本和未来记录。
                diagnostics.update(范围内笔记数=len(notes), 候选数=len(ranked), 本次返回数=len(page))
            return page

    def research_note(self, identifier, *, include_deleted=False):
        """读取一条可复用判断及其历次修订。"""
        path = self._path("notes", identifier, ".json")
        note = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        return note if note and (include_deleted or not note.get("deleted_at")) else None

    @staticmethod
    def visible_note(note, published_through):
        """整份笔记的标题和判断可能依赖更正版，截止早于任一来源时不下发笔记。"""
        if not known_at_decision(note):
            return False
        if at := decision_time():
            day = at.date().isoformat()
            published_through = min(day, published_through or day)
        if not published_through:
            return True
        formed = note.get("simulated_formed_at")
        return (not formed or formed[:10] <= published_through) and bool(note['sources']) and all(source.get('review_from') and
            source['review_from'] <= published_through for source in note['sources'])

    @staticmethod
    def evidence_through(note):
        return max((s['review_from'] for s in note['sources'] if s.get('review_from')), default=None)

    @classmethod
    def note_at(cls, note, cutoff=None, version=None):
        """先检查全部版本共用的撤回状态，再按披露日选笔记快照。"""
        if not note or note.get('deleted_at'):
            return None
        versions = [note, *note.get('revisions', [])]
        eligible = [item for item in versions if (version is None or item['saved_at'] == version)
                    and cls.visible_note(item, cutoff)]
        if cutoff:
            return max(eligible, key=lambda item: (cls.evidence_through(item) or '', item['saved_at']), default=None)
        return next(iter(eligible), None)

    def corrections_at(self, cutoff=None):
        """更正与确认它的版本原子写入。撤回笔记后这条知识仍不能回退为有效旧事实。"""
        changes = set()
        for path in (self.root / 'notes').glob('*.json'):
            if not re.fullmatch(WIKI_ID, path.stem):
                continue
            note = self.research_note(path.stem, include_deleted=True)
            for version in [note, *note.get('revisions', [])] if note else []:
                if not known_at_decision(version):
                    continue
                for item in version.get('corrections', []):
                    if not cutoff or (item['effective_on'] <= cutoff and
                                      version.get('simulated_formed_at', '')[:10] <= cutoff):
                        changes.add(tuple(item['old']))
        return changes

    def needs_review(self, note, cutoff=None, corrections=None, seen=frozenset(), claim_number=None):
        """查询时沿固定版本复核依赖；修订、更正和撤回都会使旧依据待核。"""
        if note['id'] in seen:
            return True
        corrections = self.corrections_at(cutoff) if corrections is None else corrections
        claims = note.get('claims') or []
        if claim_number:
            if not 1 <= claim_number <= len(claims):
                return True
            claims = [claims[claim_number - 1]]
        direct = [s for claim in claims for s in claim['sources']] if claims else note['sources']
        if any(tuple(wiki_source_version(source)) in corrections for source in direct):
            return True
        for claim in claims:
            for link in claim.get('notes', []):
                target = self.note_at(self.research_note(link['id']), cutoff)
                if (not target or target['symbol'] != note['symbol'] or target['saved_at'] != link['version']
                        or self.needs_review(target, cutoff, corrections, seen | {note['id']}, link.get('claim'))):
                    return True
        return False

    def synthesis_sources(self, note, *, cutoff=None, ancestry=frozenset()):
        """解析断言依赖并去重叶子，拒绝跨标的、旧版本、无依据和循环。"""
        if note.get('id') in ancestry:
            raise ValueError('笔记依据包含循环，不能引用自己或依赖自己的概括')
        ancestry = ancestry | {note.get('id')}
        sources = []
        corrections = self.corrections_at(cutoff)
        for claim in note['claims']:
            leaves = list(claim['sources'])
            for link in claim['notes']:
                current = self.note_at(self.research_note(link['id']), cutoff)
                if link['id'] in ancestry:
                    raise ValueError('笔记依据包含循环，不能引用自己或依赖自己的概括')
                if (not current or current['symbol'] != note['symbol'] or current['saved_at'] != link['version'] or
                        self.needs_review(current, cutoff, corrections, claim_number=link.get('claim'))):
                    raise ValueError('依据笔记已撤回、修订、待复核或超出本次标的/披露截止，请重新读取')
                selected = current.get('claims') or []
                if link.get('claim'):
                    if not 1 <= link['claim'] <= len(selected):
                        raise ValueError('该版本没有所选断言')
                    selected = [selected[link['claim'] - 1]]
                if selected:
                    leaves.extend(self.synthesis_sources({**current, 'claims': selected}, cutoff=cutoff, ancestry=ancestry))
                else:
                    leaves.extend({**versioned_source(current, source),
                                   'wiki_owner': current['id'], 'wiki_version': current['saved_at']}
                                  for source in current['sources'])
            if not leaves or any(not s.get('review_from') or (cutoff and s['review_from'] > cutoff)
                                 or s.get('symbol', note['symbol']) != note['symbol']
                                 or not research_source_url(s['href'])
                                 or not (s.get('raw_hash') or is_wiki_pdf_url(s['href']))
                                 or tuple(wiki_source_version(s)) in corrections for s in leaves):
                raise ValueError('每条断言须有符合披露截止且未被更正的已核对证据')
            sources.extend(leaves)
        # 一页可引用多段。去掉完全相同的引文，页级更正仍沿用 wiki_source_version。
        return list({(*wiki_source_version(s), s.get("verified_excerpt")): s for s in sources}.values())

    def verified_synthesis_sources(self, note, *, cutoff=None):
        """提交前和锁内落盘共用更正门禁，旧页只能证明版本变化。"""
        sources = self.synthesis_sources(note, cutoff=cutoff)
        keys = {tuple(wiki_source_version(source)) for source in sources}
        for item in note['corrections']:
            if tuple(item['old']) in keys:
                raise ValueError('断言仍把已更正的旧页作为结论依据。旧编号只留在 corrections.old_source，'
                                 '从断言的 source_numbers 或 notes 中移除，保留更正后的原页和未受影响的依据。')
            if tuple(item['new']) not in keys:
                raise ValueError('更正原页还未绑定本次断言，请在相应断言的 source_numbers 中加入 corrections.new_source。')
        return sources

    @staticmethod
    def topic_sources(notes, cutoff):
        """只给出可见的专题原件定位。历史判断和原件读取权限分别处理。"""
        return [s for note in notes if note['wiki_state'] == 'available' and AdvisorWiki.visible_note(note, cutoff)
                for s in note['sources'] if topic_original(note, s)]

    @staticmethod
    def topic_note_hints(notes, cutoff):
        """提供已筛选的公开判断快照，不向后台专题传递私人附件、人工改写或历史修订。"""
        result = []
        for note in notes:
            if (note['wiki_state'] != 'available' or note.get('editor') != 'assistant'
                    or note.get('kind') == 'synthesis' or not AdvisorWiki.visible_note(note, cutoff)
                    or note_timing(note, today=cutoff)['freshness'] != FRESHNESS_LABELS['current']
                    or not note['sources'] or not all(s.get('href', '').startswith('https://')
                        and research_source_url(s['href']) and s.get('review_from') for s in note['sources'])):
                continue
            result.append({'note_id': note['id'], 'version': note['saved_at'], '标题': note['title'],
                           '已核事实': note['finding'][:NOTE_FIELDS['finding']], '历史判断': note['analysis'],
                           '下次核验': note['next_check'], '证据截至': AdvisorWiki.evidence_through(note),
                           '依据编号': [note['sources'][i-1]['evidence_id'] for i in note.get('judgment_sources', [])]})
        return result

    def save_topic_report(self, task_id, scope, report, *, judgment=None, note_reads=()):
        """只保存模型随完整报告提交的判断。跳过或笔记失败均不改变报告及原始证据。"""
        if not re.fullmatch(PUBLIC_TOPIC_ID, task_id) or report.get('symbol') != scope['symbol']:
            raise ValueError('公开专题标的或任务编号与报告不符')
        if (not scope.get('allow_wiki_save', True) or report.get('delivery') == 'reviewed_partial'
                or report.get('status') != 'complete' or report.get('gaps') or judgment is None
                or wiki_action(judgment, note_reads=note_reads) == 'skip'):
            return None
        cutoff = scope.get('published_through')
        sources = [{**source, 'task_id': task_id, 'research_kind': 'filing',
                    'evidence_on': scope.get('report_period_end'), 'review_from': source['published_at'][:10]}
                   for source in report['sources'] if source.get('published_at') and source.get('raw_hash')]
        if not sources or len(sources) != len(report['sources']) or any(
                cutoff and s['review_from'] > cutoff for s in sources):
            return None
        numbers = judgment['source_numbers']
        if not numbers or any(type(i) is not int or not 1 <= i <= len(sources) for i in numbers):
            raise ValueError('专题判断的引用编号越界')
        # 仍可回读整份报告的原页，支持本条判断的只有选中的子集。
        note = {'symbol': scope['symbol'], 'stock': scope['stock'], 'title': scope['public_question'],
                'sources': sources, 'report_period': scope.get('report_period_end'),
                'topic_report_id': report['report_id'], 'judgment_sources': numbers,
                **{k: judgment[k] for k in ('finding', 'analysis', 'next_check')}}
        return self.save_research_note(note, task_id, judgment.get('note_id'),
                                       expected_version=judgment.get('expected_version'), cutoff=cutoff)

    def save_research_note(self, note, session, identifier=None, *, expected_version=None, cutoff=None, correction_reads=()):
        """仅显式修订已读版本。标题只防止重复创建，原件指纹和页码不决定知识增量。"""
        if self.read_only:
            raise ValueError("当前 Wiki 为只读")
        if not identifier and expected_version is not None:
            raise ValueError("新建笔记不能指定旧版本")
        if not re.fullmatch(ADVISOR_TRACE_ID, session) and not (note.get('topic_report_id') and re.fullmatch(PUBLIC_TOPIC_ID, session)):
            raise ValueError("研究笔记缺少有效的来源轮次")
        with self.lock:
            # 回读与落盘之间可能有人修订或撤回来源。版本来自本轮工具回执，不接受模型指定。
            for ref in correction_reads:
                if "pages" in ref:
                    self.pdf_bytes(ref["id"])
                    continue
                owner = self.note_at(self.research_note(ref["id"]), cutoff)
                if not owner or owner["saved_at"] != ref.get("version"):
                    raise ValueError("更正依据已撤回或版本变化，请重新回读两份原页")
            updating = identifier is not None
            if updating:
                old = self.research_note(identifier, include_deleted=True)
                if not old or note["symbol"] != old["symbol"]:
                    raise ValueError("没有找到同一标的的待更新笔记")
            else:
                key = re.sub(r"[\W_]+", "", note.get('topic', note['title']).casefold())
                if not key:
                    raise ValueError("研究笔记标题需要文字")
                prefix = 'synthesis:' if note.get('kind') == 'synthesis' else ''
                identifier = sha256(f'{prefix}{note["symbol"]}:{key}'.encode()).hexdigest()
                old = self.research_note(identifier, include_deleted=True)
            if old and old.get("deleted_at"):
                raise ValueError("该研究笔记在回收站中，需手动恢复")
            if old and old.get("editor") == "user":
                raise ValueError("已人工编辑的笔记不能自动覆盖")
            # 省略的分类沿用上版。正文和支持本版的证据整体替换，旧版留在修订历史。
            inherited = {k: old[k] for k in CATALOG_KEYS if old and k in old}
            note = {**inherited, **note, **catalog_fields(note)}
            if old and old.get('kind') == 'synthesis' and note.get('kind') != 'synthesis':
                raise ValueError('议题概括要按其断言和版本修订')
            if note.get('kind') == 'synthesis':
                if old and (old.get('kind') != 'synthesis' or old.get('topic') != note['topic']):
                    raise ValueError('只可修订同一研究议题的概括')
                sources = self.verified_synthesis_sources({**note, 'id': identifier}, cutoff=cutoff)
                note = {**note, 'sources': sources, 'periods': sorted({
                    s['evidence_on'] for s in sources if s.get('evidence_on')})}
            if old:
                # 允许完全相同的提交重放。不能仅凭原文位置相同抛弃新增事实或修订后的判断。
                if not self.visible_note(old, cutoff) or (updating and not expected_version):
                    raise ValueError("请提供当前可见笔记的版本")
                if all(old.get(k) == v for k, v in note.items() if k != "simulated_formed_at"):
                    return old, "unchanged"
                if not updating or expected_version != old["saved_at"]:
                    raise ValueError("笔记已存在或版本已变化，请读取当前版本后再修订")
                if (self.evidence_through(old) or '') > (self.evidence_through(note) or ''):
                    raise ValueError("不能用较早的披露覆盖较新的笔记")
                if note.get("simulated_formed_at") and note["simulated_formed_at"] <= old["saved_at"]:
                    raise ValueError("模拟笔记必须按时间正序修订，历史版本只能回看。")
            written_at = now_iso()
            now = note.get("simulated_formed_at") or written_at
            saved = {**note, "id": identifier, "saved_at": now, "session": session,
                     "created_at": old.get("created_at", old["saved_at"]) if old else now,
                     "revisions": self.note_revisions(old), "editor": "assistant"}
            if note.get("simulated_formed_at"):
                saved["written_at"] = written_at
            if old and old.get("review_on"):
                saved["review_on"] = old["review_on"]
            atomic_text(self._path("notes", identifier, ".json"), json.dumps(saved, ensure_ascii=False, indent=2))
            return saved, "updated" if old else "created"

    @staticmethod
    def note_revisions(note):
        return [{key: value for key, value in note.items() if key != "revisions"}, *note["revisions"]] if note else []

    def manage_note(self, identifier, action, version, edits=None):
        """通过版本检查管理笔记，删除只移入回收站，手动编辑保留来源及旧版。"""
        if self.read_only:
            raise ValueError("当前 Wiki 为只读")
        with self.lock:
            note = self.research_note(identifier, include_deleted=True)
            if not note:
                raise FileNotFoundError("找不到这条笔记")
            if version != note.get("modified_at", note["saved_at"]):
                raise ValueError("笔记已变化，刷新页面后重试")
            deleted = bool(note.get("deleted_at"))
            now = now_iso()
            if action == "edit" and not deleted:
                if not isinstance(edits, dict) or set(edits) - set(CATALOG_KEYS) != {*NOTE_FIELDS, "review_on"}:
                    raise ValueError("缺少笔记正文或复核日期字段")
                # 页面取消全部栏目即恢复按标题推断。旧客户端完全省略该字段则原样保留。
                reset_categories = edits.get("categories") == []
                if reset_categories:
                    edits = {k: v for k, v in edits.items() if k != "categories"}
                changed = catalog_fields(edits)
                for key, size in NOTE_FIELDS.items():
                    field = edits[key]
                    if not isinstance(field, str) or not 1 <= len(field.strip()) <= size:
                        raise ValueError(f"{key} 不能为空且最多 {size} 字符")
                    changed[key] = field.strip()
                if note.get('kind') == 'synthesis' and any(changed[key] != note[key] for key in ('finding', 'analysis')):
                    raise ValueError('议题断言需要连同依据修订。这里可以编辑标题、下次核验和复核日。')
                deadline = edits["review_on"]
                if not isinstance(deadline, str) or (deadline and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", deadline)):
                    raise ValueError("复核日期须为有效的年月日")
                try:
                    changed["review_on"] = date.fromisoformat(deadline).isoformat() if deadline else None
                except ValueError as exc:
                    raise ValueError("复核日期须为有效的年月日") from exc
                note = {**note, **changed, "editor": "user", "saved_at": now,
                        "created_at": note.get("created_at", note["saved_at"]), "revisions": self.note_revisions(note)}
                if reset_categories:
                    # 在原版本完整入档后，只有新版本恢复自动归类。
                    note.pop("categories", None)
                if any(changed[k] != note['revisions'][0][k] for k in ('finding', 'analysis')):
                    note.pop('judgment_sources', None)  # 不把旧机器判断的核验关系授予手写新内容。
            elif action == "trash" and not deleted:
                note["deleted_at"] = now
            elif action == "restore" and deleted:
                note.pop("deleted_at")
            else:
                raise ValueError("笔记当前状态不支持此操作")
            note["modified_at"] = now
            atomic_text(self._path("notes", identifier, ".json"), json.dumps(note, ensure_ascii=False, indent=2))

    @staticmethod
    def listing(document):
        """返回前端和模型都可使用的短目录。"""
        return {**{key: document[key] for key in ("id", "title", "kind", "stock", "symbol", "period", "published",
                                                   "saved_at", "pages", "page_count", "original_url")},
                "analysis_count": len(document["analyses"]), "pdf": wiki_pdf_url(document["id"], document["pages"][0])}

    def index(self):
        with self.lock:
            path = self.root / "index.json"
            if path.is_file() and not decision_time():
                return json.loads(path.read_text(encoding="utf-8"))
            return self._build_index()

    def _build_index(self):
        documents = self._documents()
        version_counts = Counter(map(wiki_group, documents))
        return [{**self.listing(doc), "versions": version_counts[wiki_group(doc)]} for doc in documents]

    def detail(self, identifier):
        with self.lock:
            doc = self._document(identifier)
            versions = [item for item in self.index()
                        if item["id"] != identifier and wiki_group(item) == wiki_group(doc)]
            return {**self.listing(doc), "analyses": doc["analyses"], "versions": versions}

    def pdf(self, identifier):
        with self.lock:
            self._document(identifier)
            return self._path("raw", identifier, ".pdf")

    def pdf_bytes(self, identifier):
        """浏览器只接收已核对过的可见原件。"""
        return verified_pdf_bytes(self.pdf(identifier), identifier, WIKI_MAX_PDF_BYTES)

    def archived_url(self, url):
        """只有完全相同的已归档原件链接才复用，新的披露链接作为独立文件。"""
        with self.lock:
            return next((item for item in self.index() if item["original_url"] == url), None)

    def markdown_file(self, identifier):
        with self.lock:
            self._document(identifier)
            return self._path("sources", identifier, ".md")

    def lookup(self, query, limit=4, *, symbols=None, title_only=False):
        """按原件标题、股票简称或代码定位资料，先只返回简短索引。"""
        query = query.strip().casefold()
        if not query:
            return []
        with self.lock:
            matches = []
            for document in self.index():
                if symbols is not None and document["symbol"] not in symbols:
                    continue
                title = document["title"].casefold()
                name, symbol = document["stock"].casefold(), document["symbol"].casefold()
                keys = (name, symbol, symbol.split(".")[-1], title.removesuffix(".pdf"))
                matched = (title.removesuffix(".pdf") in query if title_only else
                           query in title or any(key and key in query for key in keys))
                if matched:
                    matches.append(document)
                    if len(matches) == limit:
                        break
            return matches

    def recall(self, identifier, pages=None):
        """按已注册的编号召回近期笔记；必要时直接读取本机原件的指定页。"""
        with self.lock:
            doc = self._document(identifier)
            result = {"文档": self.listing(doc), "历史笔记": [
                {"分析轮次": note["session"], "当时已读页": note["pages"], "结论摘录": note["text"][:800],
                 "同轮已读其他文档": note["related"]}
                for note in doc["analyses"][:2]], "同报告期或同名版本": [item for item in self.index()
                    if item["id"] != identifier and wiki_group(item) == wiki_group(doc)][:3]}
            if pages is not None:
                result["本轮读取原页"] = read_pdf_pages(self._path("raw", identifier, ".pdf"),
                    {"id": identifier, "name": doc["title"], "pages": doc["page_count"]},
                    pages, max_bytes=WIKI_MAX_PDF_BYTES)["片段"]
            return result

    def save(self, chat_id, session, text, receipts, attachments, runs, sources=(), source_scope="queried"):
        """从已完成轮次的只读收据保存原件和笔记；同一轮重复保存是幂等的。"""
        if self.read_only:
            raise ValueError("当前 Wiki 为只读")
        if not re.fullmatch(r"[a-f0-9]{32}", chat_id) or not re.fullmatch(ADVISOR_TRACE_ID, session):
            raise ValueError("缺少有效的研究轮次")
        if not text or not receipts:
            raise ValueError("该轮没有可保存到 Wiki 的已读 PDF")
        if len(receipts) > 4:
            raise ValueError("本轮的已读 PDF 数量超出单次保存范围")
        with self.lock:
            prepared = []
            for receipt in receipts:
                identifier = receipt["id"]
                target = self._path("raw", identifier, ".pdf")
                if not target.is_file():
                    base = attachments / chat_id if receipt["kind"] == "attachment" else runs / session / "raw"
                    original = base / (identifier + ".pdf")
                    if not original.resolve().is_relative_to(base.resolve()) or not original.is_file():
                        raise ValueError("本轮原件存档已不在本机，无法建立可回查的记录")
                    content = verified_pdf_bytes(original, identifier, WIKI_MAX_PDF_BYTES)
                else:
                    verified_pdf_bytes(target, identifier, WIKI_MAX_PDF_BYTES)
                    content = None
                prepared.append((receipt, target, content))

            saved = []
            for receipt, target, content in prepared:
                identifier = receipt["id"]
                meta = self._path("sources", identifier, ".json")
                if meta.is_file():
                    doc = self._document(identifier)
                else:
                    doc = {"id": identifier, "page_count": receipt["page_count"], "pages": [], "analyses": []}
                if "kind" not in doc or (doc["kind"] == "attachment" and receipt["kind"] == "disclosure"):
                    doc.update({key: receipt.get(key, "") for key in ("title", "kind", "stock", "symbol", "period",
                                                                      "published", "original_url")})
                if content is not None:
                    write_archived_pdf(target, content)
                if not any(note["session"] == session for note in doc["analyses"]):
                    doc["pages"] = sorted(set(doc["pages"]) | set(receipt["pages"]))
                    doc["saved_at"] = now_iso()
                    doc["analyses"].insert(0, {"session": session, "saved_at": doc["saved_at"], "text": text,
                        "pages": receipt["pages"], "limitations": receipt.get("limitations", []),
                        "sources": sources[:12], "source_scope": source_scope,
                        "related": [{"id": other["id"], "title": other["title"], "pages": other["pages"]}
                                    for other in receipts if other["id"] != identifier]})
                    atomic_text(meta, json.dumps(doc, ensure_ascii=False, indent=2))
                atomic_text(self._path("sources", identifier, ".md"), self._render_document(doc))
                saved.append(self.listing(doc))
            atomic_text(self.root / "index.json", json.dumps(self._build_index(), ensure_ascii=False, indent=2))
            atomic_text(self.root / "index.md", self.render_index())
            return saved

    def render_index(self):
        entries = ["# 研究 Wiki", "", PAPER_INDEX_LINK, ""]
        for doc in self.index():
            entries.append(f"- [{doc['title']}](sources/{doc['id']}.md) · {doc['published'] or beijing_day(doc['saved_at'])} · {doc['analysis_count']} 条分析")
        return "\n".join(entries) + "\n"

    def render_html(self, paper_reviews=(), *, read_only=False, cutoff=None):
        """生成浏览器可直接打开的完整索引，所有研究文本按纯文本转义。"""
        def link(url, title):
            return f'<a href="{escape(url, quote=True)}">{escape(title)}</a>'

        def dependency(dep):
            # 只指向当时引用的可见版本。已删除的笔记及截止后版本不跳转到当前结论。
            target = anchors.get((dep['id'], dep['version']))
            label = '依据笔记 · ' + beijing_day(dep['version'])
            return link('#' + target, label) if target else '原依据版本不可用'

        def body(note):
            fields = (("已知事实", "finding"), ("分析与不确定性", "analysis"), ("下次核验", "next_check"))
            pieces = [f'<dt>{label}</dt><dd>{escape(note[key])}</dd>' for label, key in fields]
            references = "".join(f'<li>{link(item["href"], item["title"])} · {escape(item["locator"])}'
                                 + (' · 判断依据' if i in note.get('judgment_sources', []) else '') + '</li>'
                                 for i, item in enumerate(note["sources"], 1) if research_source_url(item["href"]))
            claims = []
            for claim in note.get('claims', []):
                targets = [dependency(dep) for dep in claim['notes']]
                targets.extend(link(source['href'], source['locator']) for source in claim['sources']
                               if research_source_url(source['href']))
                label = {'fact': '已核对事实', 'company_statement': '公司陈述', 'interpretation': '研究解释'}[claim['kind']]
                claims.append(f'<li>{label} · {escape(claim["text"])} {" · ".join(targets)}</li>')
            outline = f'<ol>{"".join(claims)}</ol>' if claims else ''
            author = "手动修订" if note.get("editor") == "user" else "助手研究"
            return f'<dl>{"".join(pieces)}</dl>{outline}<ul>{references}</ul><small>{author} · 取证 Trace {escape(note["session"])}</small>'

        def form(action, label, note, content=""):
            version = escape(note.get("modified_at", note["saved_at"]), quote=True)
            return (f'<form data-action="{action}" data-note="{note["id"]}" data-version="{version}">'
                    f'{content}<button>{label}</button><span class="form-status" role="status"></span></form>')

        with self.lock:
            notes = self.research_notes(published_through=cutoff)
            deleted = [] if read_only else self.research_notes(trash=True)
            documents = self.index()
            if cutoff:
                documents = [doc for doc in documents if doc.get('published') and doc['published'] <= cutoff]
            # 先收齐可见的锚点，再渲染跨笔记引用，避免按更新日期排序时丢掉旧版本。
            anchors, history = {}, {}
            for note in notes:
                identifier = note['id']
                current = self.research_note(identifier) if cutoff else note
                anchors[identifier, note['saved_at']] = 'note-' + identifier
                history[identifier] = [old for old in current.get('revisions', [])
                                       if old['saved_at'] < note['saved_at'] and self.visible_note(old, cutoff)]
                for old in history[identifier]:
                    suffix = sha256(old['saved_at'].encode()).hexdigest()[:16]
                    anchors[identifier, old['saved_at']] = f'version-{identifier}-{suffix}'

        def levels(selected=None):
            return ''.join(f'<option value="{key}"{" selected" if key == selected else ""}>{key} · {label}</option>'
                           for key, label in LEVELS.items())

        def archive_labels(old):
            info = note_catalog(old)
            labels = [info["level"], *info["categories"], *info["tags"]]
            return f'<small>{escape(" · ".join(labels))}</small>'

        items = []
        for note in notes:
            info = note_catalog(note)
            versions = history[note['id']]
            past = "".join(f'<details id="{anchors[note["id"], old["saved_at"]]}">'
                           f'<summary>历史版本 · {escape(old["saved_at"])}</summary>{archive_labels(old)}{body(old)}</details>'
                           for old in versions)
            revisions = f'<details><summary>历次修订（{len(versions)}）</summary>{past}</details>' if past else ""
            date = beijing_day(note["saved_at"])
            timing = note_timing(note, today=cutoff)
            observed = "、".join(timing["evidence_dates"]) or "未知"
            deadline = timing["review_on"] or "未设置"
            freshness = '依据变化，待复核' if note['wiki_state'] == 'review' else timing['freshness']
            kind = '议题概括' if note.get('kind') == 'synthesis' else '具体判断'
            through = self.evidence_through(note) or '未知'
            labels = {"title": "标题", "finding": "已知事实", "analysis": "分析与不确定性", "next_check": "下次核验"}
            readonly = {'finding', 'analysis'} if note.get('kind') == 'synthesis' else set()
            inputs = "".join(f'<label>{labels[key]}<textarea name="{key}" maxlength="{limit}" required'
                             f'{" readonly" if key in readonly else ""}>{escape(note[key])}</textarea></label>'
                             for key, limit in NOTE_FIELDS.items())
            override = escape(note.get("review_on") or "", quote=True)
            inputs += (f'<label>复核日期<input type="date" name="review_on" value="{override}"></label>'
                       '<small>留空时按来源使用默认复核窗口。</small>')
            level, categories, tags = info["level"], info["categories"], info["tags"]
            choices = ''.join(f'<label><input type="checkbox" name="categories" value="{category}"'
                              f'{" checked" if category in categories else ""}>{category}</label>'
                              for category in CATEGORIES)
            inputs += (f'<label>记忆层级<select name="level">{levels(level)}</select></label>'
                       f'<fieldset><legend>栏目 · 可多选，留空按标题分类</legend>{choices}</fieldset>'
                       f'<label>标签<input name="tags" type="text" value="{escape("，".join(tags))}" '
                       f'placeholder="用逗号分隔，最多 {TAG_LIMIT} 个，每个 {TAG_SIZE} 字"></label>'
                       '<small>修改后保留旧版。引用旧版的研究将标为待复核。</small>')
            editing = (f'<details><summary>编辑笔记</summary>{form("edit", "保存修改", note, inputs)}</details>'
                       f'{form("trash", "移入回收站", note)}') if not read_only else ""
            formed = f' · 模拟形成 {escape(note["simulated_formed_at"])}' if note.get("simulated_formed_at") else ""
            needs_review = note['wiki_state'] == 'review' or timing['freshness'] == FRESHNESS_LABELS['due']
            brief = "需复核" if needs_review else note_summary(note, 108)
            stock = note["stock"] or note["symbol"] or "公共研究"
            chips = "".join(f'<span>{escape(item)}</span>' for item in dict.fromkeys(categories + note.get("industries", []) + tags))
            items.append(f'<article id="note-{note["id"]}" data-symbol="{escape(note["symbol"] or "public")}" '
                         f'data-stock="{escape(stock)}" data-level="{level}" data-review="{int(needs_review)}" '
                         f'data-date="{escape(note["saved_at"])}" data-categories="{escape("，".join(categories))}" '
                         f'data-industries="{escape("，".join(note.get("industries", [])))}" '
                         f'data-tags="{escape("，".join(tags))}"><details class="note-panel"><summary>'
                         f'<span class="meta"><b class="tier">{level} · {LEVELS[level]}</b>{escape(stock)}'
                         f'{"<em>待复核</em>" if needs_review else ""}<time>{date}</time></span>'
                         f'<strong class="note-title">{escape(note["title"])}</strong>'
                         f'<span class="preview">{escape(brief)}</span><span class="chips">{chips}</span></summary>'
                         f'<div class="body"><small>{kind} · 更新 {date}</small>'
                         f'<p class="timing">证据时点 {escape(observed)} · 披露截止 {escape(through)} · 复核日 {escape(deadline)} · {freshness}{formed}</p>'
                         f'{body(note)}{revisions}{editing}</div></details></article>')
        originals = "".join(f'<li>{escape(doc["title"])} · {link(doc["pdf"], "PDF 原件")} · '
                            f'{link("/api/wiki/markdown/" + doc["id"], "归档分析")}</li>' for doc in documents)
        cards = "".join(items) or "<p>从对话完成有依据的分析后，研究笔记会出现在这里。</p>"
        trash = "".join(f'<li>{escape(note["title"])}{form("restore", "恢复", note)}</li>' for note in deleted)
        scope = '模拟仓 · 只读' if read_only else '个人研究库'
        if cutoff:
            scope += ' · 截至 ' + escape(cutoff)
        return Template((WEB / 'wiki.html').read_text(encoding='utf-8')).substitute(
            scope=scope, categories="，".join(CATEGORIES), levels=levels(), cards=cards,
            paper=self._render_paper_reviews(paper_reviews), document_count=len(documents),
            originals=f'<ul>{originals}</ul>' if originals else '<p>暂无归档原件。</p>',
            trash_nav='' if read_only else '<a href="#trash">回收站</a>',
            trash='' if read_only else f'<section id="trash"><h2>回收站（{len(deleted)}）</h2>'
            f'{"<ul>" + trash + "</ul>" if trash else "<p>暂无笔记。</p>"}</section>')

    @staticmethod
    def _render_paper_reviews(entries):
        """按独立运行展示期末账本事实；只把经过读时核验的模型建议列为候选经验。"""
        groups = {}
        for n in entries:
            groups.setdefault(n["run"], []).append(n)
        content = []
        states = {"ready": "未生成模型经验", "claimed": "模型请求待对账", "failed": "模型复盘失败",
                  "needs_review": "模型复盘待复核"}
        for run, periods in groups.items():
            name = escape(periods[0]["name"])
            count = sum(bool(n["lesson"]) for n in periods)
            lines = []
            for n in periods:
                url = escape(f'/paper.html#run={run}&day={n["day"]}&tab=reviews', quote=True)
                lesson = ('候选经验 · ' + escape(n["lesson"]) if n["lesson"]
                          else states.get(n["status"], "暂无可用经验"))
                lines.append(f'<li><a href="{url}">{escape(n["decision"])} 至 {escape(n["day"])}</a>'
                             f' · {escape(n["fact"])}<p>{lesson}</p></li>')
            notes_link = (f'<p><a href="/api/paper/{escape(run, quote=True)}/wiki">Agent 主动提交的研究笔记</a></p>'
                          if periods[0].get("mode") in {"agent_research", "learning"} else "")
            content.append(f'<article id="paper-{escape(run, quote=True)}"><details><summary>{name} · {escape(run[:8])} · {len(periods)} 个区间'
                           f' · {count} 条候选经验</summary>{notes_link}<ul>{"".join(lines)}</ul></details></article>')
        return (f'<section id="paper-reviews"><h2>模拟复盘（{len(entries)} 个区间）</h2>'
                '<p>按模拟账户查看。免费回放记录成交和持仓变化；模型复盘通过核验后显示候选经验。点击日期查看原卡和流水。</p>'
                + (''.join(content) or '<p>暂无已结算的模拟决策区间。</p>') + '</section>')

    @staticmethod
    def _render_document(doc):
        """将已有原件元数据和分析渲染成 HTML，不查询新资料或修改笔记。"""
        lines = [f"# {doc['title']}", "", f"- 原件：[`PDF`](../raw/{doc['id']}.pdf#page={doc['pages'][0]})"]
        if doc["original_url"] and urlsplit(doc["original_url"]).scheme == "https":
            lines.append(f"- 公开原文：{doc['original_url']}")
        if doc["period"]:
            lines.append(f"- 报告期 {doc['period']} · 披露日 {doc['published']}")
        for note in doc["analyses"]:
            pages = "、".join(str(page) for page in note["pages"])
            lines.extend(["", f"## {beijing_day(note['saved_at'])} · {note['session']}",
                          f"已读页 {pages}（PDF 物理页码）", "", note["text"]])
            lines.extend(f"- 资料缺口：{gap}" for gap in note["limitations"])
            lines.extend(f"- 同轮已读：[{item['title']}](./{item['id']}.md)" for item in note["related"])
            for source in note.get("sources", []):
                if source["href"].startswith("https://"):
                    label = "引用来源" if note.get("source_scope") == "cited" else "本轮查询来源"
                    lines.append(f"- {label}：[{source['title']}]({source['href']})")
        return "\n".join(lines) + "\n"
