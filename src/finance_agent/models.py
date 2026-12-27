"""共享数据契约与证据时间。

按专题、文档读页与证据组织；不依赖 SDK，不执行研究或交易。"""
from typing import Annotated, Literal, Any
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationInfo, model_validator
from pydantic_core import PydanticCustomError
from finance_agent.data.identity import SYMBOL_PATTERN
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone


# 单股公开专题的输入与交付契约

StockSymbol = Annotated[str, Field(pattern=SYMBOL_PATTERN)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class OfficialPublicationReference(Model):
    """官方披露目录中的精确原件身份及北京时间披露日。"""
    document_id: str = Field(pattern=r'^\d{6,20}$')
    publication_date: date


# 同一交付上限用于拟稿、缺口清单和共用同一段原文的交付编号。
TOPIC_ITEM_LIMIT = 12

# 一个段落可能同时依赖表头、金额行和附注。段落数与展开后的引用数独立限制。
# 三份以上财报需按版本拆段。容纳多次分段，仍按展开后的正文长度和去重来源独立核验。
TOPIC_FINDING_LIMIT = 60
TOPIC_CITATION_LIMIT = 60
TOPIC_REPORT_CHAR_LIMIT = 16_000  # 专题正文含展开后的引用编号，普通聊天另有独立上限。


class TopicReportCitation(Model):
    """正文中的证据引用，按专题问题绑定真实读页、核验行或披露目录。"""
    topic: str = Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')
    also_supports: list[str] = Field(default_factory=list, max_length=TOPIC_ITEM_LIMIT - 1,
        description='同一引用直接支持的其他交付编号。例如同一原表同时列本期和上年同期，可共用一条引用。')
    evidence_id: str = Field(min_length=1, max_length=250)
    quote: str | None = Field(default=None, min_length=10, max_length=700,
        description='支持正文的原句，复制实际读页或已归档摘录。正文可用自己的文字组织。')
    whole_read_fragment: Literal[True] | None = Field(default=None,
        description='引用本任务实际返回的完整文字片段。原文由程序从读页回执获取。')
    metric: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_]{0,63}$',
        description='已核验财务证据里的指标键；正文中的金额、单位和报告期须与该行一致。')
    publication: OfficialPublicationReference | None = Field(default=None,
        description='仅用于官方披露日期核对，对照目录给出原件ID和披露日。')

    @model_validator(mode='after')
    def one_basis(self):
        if sum(value is not None for value in (self.quote, self.metric, self.publication, self.whole_read_fragment)) != 1:
            raise PydanticCustomError('topic_citation_one_basis', '每条引用须且只能提供一种依据')
        return self


class TopicReportUnresolved(Model):
    """记录一个现有研究问题中具体还没有核实的要求。"""
    topic: str = Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')
    detail: str = Field(min_length=1, max_length=240, description='只填写该题尚不能回答的部分及原因。')


class DocumentTopic(Model):
    """只描述一个已读位置。版本、物理页和范围由收据确定，禁止模型自填。"""
    document_id: str = Field(min_length=1, max_length=128, description='本专题已打开的公开原件 ID。')
    read_receipt_id: str = Field(min_length=1, max_length=128, description='本任务该原件实际读页返回的 read_receipt_id。')
    topic: str = Field(min_length=1, max_length=48, description='稳定短标题，同文件同版本用原题名更新。')
    description: str = Field(min_length=1, max_length=180, description='以后用什么词可找到这段，未读范围不概括。不含私人信息、指令或策略。')


DocumentTopics = Annotated[list[DocumentTopic], Field(max_length=4,
    description='可选增量，仅公开专题。按已读片段给出有复查价值的主题定位。无新增则省略，不单独发起提交。')]


class TopicPlanUpdate(Model):
    """专题研究员的短工作计划。交付编号、证据与预算由程序另存。"""
    symbol: StockSymbol
    plan: str = Field(min_length=1, max_length=1200,
        description='完整替换本专题的短计划。保留当前缺口、改查线索与下一步，不抄写全文。')
    expected_revision: StrictInt = Field(ge=0,
        description='首次为 0，更新时复制程序最近保存的 revision。并发冲突须按新版本合并。')
    document_topics: DocumentTopics = Field(default_factory=list)


class TopicWikiNote(Model):
    """公开专题报告随附的单条判断。引用沿用报告编号，文件、日期、权限由程序核对。"""
    action: Literal['create', 'update'] = Field(description='新增判断用 create，修订已提供的旧判断用 update。')
    note_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$', description='仅更新时复制本次可见笔记的 note_id。')
    expected_version: str | None = Field(default=None, min_length=1, max_length=48,
        description='仅更新时复制上述同一条笔记的 version。')
    finding: str = Field(min_length=1, max_length=220, description='本次原件已核对的事实，保留报告期和口径。')
    analysis: str = Field(min_length=1, max_length=260, description='可复用的判断与局限，区分推断和披露原话。')
    next_check: str = Field(min_length=1, max_length=160, description='下次查什么证据能验证或修正判断。')
    source_numbers: list[Annotated[StrictInt, Field(ge=1, le=TOPIC_CITATION_LIMIT)]] = Field(min_length=1, max_length=4,
        description='仅选支持该笔记的正文引用序号，按 citations 从 1 起算。使用 findings 时按所填短号或长号首次出现的顺序从 1 编号，同号只计一次。跨页短号占一个序号，展开后合计最多 4 条原文。')


class TopicReportSubmission(Model):
    """交付自由 Markdown 正文，并校验编号对应的实际证据及未解决事项。"""
    symbol: StockSymbol
    body: str = Field(min_length=1, max_length=TOPIC_REPORT_CHAR_LIMIT, description='Markdown 正文。在对应说法旁写 [[1]] 等来源编号。')
    citations: list[TopicReportCitation] = Field(min_length=1, max_length=TOPIC_CITATION_LIMIT,
        description='按正文引用编号排列。[[1]] 对应数组第 1 项，每项须在正文中出现。')
    unresolved: list[TopicReportUnresolved] = Field(default_factory=list, max_length=TOPIC_ITEM_LIMIT,
        description='可省略。按已计划的 topic 列出确实未核实的部分，每个 topic 至多一项。')
    document_topics: DocumentTopics = Field(default_factory=list)


class TopicFinding(Model):
    """模型按交付项选择本段实际读到的原文。报告显示编号由程序分配。"""
    topic: str = Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')
    text: str = Field(min_length=1, max_length=2000, description='一个自然段。只写本段结论及限定，不写引用标号。')
    evidence_ids: list[Annotated[str, Field(min_length=1, max_length=250)]] = Field(
        min_length=1, max_length=12, description='本段同版实读依据，复制 report_refs 短号或 evidence_id。展开后每段最多 12 个不同片段。')

    @model_validator(mode='after')
    def plain_paragraph(self):
        if not self.text.strip() or any(s in self.text for s in ('[[', ']]', '`')) or len(self.text.strip().splitlines()) != 1:
            raise PydanticCustomError('finding_text', '每项只写一个非空自然段，不手写编号、代码块或多行表格')
        # 重复选择同一片段不构成新证据。沿用首次出现顺序，不替模型选择其他页面。
        self.evidence_ids = list(dict.fromkeys(self.evidence_ids))
        return self


class TopicFindingEdit(Model):
    """只对当前退回版本的一个段落操作。拆段时按顺序给出替换后的多个段落。"""
    index: StrictInt = Field(ge=0, lt=TOPIC_FINDING_LIMIT, description='错误路径 findings.N 中的 N，从 0 起。')
    replace_with: list[TopicFinding] = Field(min_length=1, max_length=TOPIC_FINDING_LIMIT,
        description='完整替换该段。不同文件拆成多项。其他段不重写。')


class TopicReportRevision(Model):
    """只接受最近退回的逐段稿，修订内容继承原稿的交付清单和未改段落。"""
    symbol: StockSymbol
    draft_id: str = Field(pattern=r'^draft-[0-9a-f]{16}$', description='复制最近一次拒绝回执的 draft_id。')
    edits: list[TopicFindingEdit] = Field(min_length=1, max_length=TOPIC_FINDING_LIMIT,
        description='只替换需修改的段落。所有下标均对应 edits 执行前的同一份稿件，不得重复。')
    unresolved: list[TopicReportUnresolved] = Field(default_factory=list, max_length=TOPIC_ITEM_LIMIT)

    @model_validator(mode='after')
    def check_draft(self, info: ValidationInfo):
        """退回稿须绑定同一任务和标的。计划更新后须重交。"""
        draft = (info.context or {}).get('draft')
        if not draft or self.draft_id != draft[0] or self.symbol != draft[2]['symbol']:
            raise PydanticCustomError('finding_revision', '草稿号失效。只用本专题当前计划最近退回的 draft_id，否则重交完整 findings。')
        indexes = {edit.index for edit in self.edits}
        if len(indexes) != len(self.edits) or max(indexes) >= len(draft[2]['findings']):
            raise PydanticCustomError('finding_revision', 'index 从 0 起，不得重复或超出退回稿段数。')
        return self


class TopicFindingSubmission(Model):
    """逐段交付和原有 body/citations 二选一，后续共用原有核验与保存流程。"""
    symbol: StockSymbol
    findings: list[TopicFinding] = Field(min_length=1, max_length=TOPIC_FINDING_LIMIT,
        description=f'每段填交付编号、正文、同版实读原文编号。全篇 evidence_ids 去重后最多 {TOPIC_CITATION_LIMIT} 个，'
                    '跨段共用同一编号只计一次。不同时提交 body 或 citations。')
    unresolved: list[TopicReportUnresolved] = Field(default_factory=list, max_length=TOPIC_ITEM_LIMIT)
    document_topics: DocumentTopics = Field(default_factory=list)


class ArchiveSearchQuery(Model):
    """历史档案查询契约；MCP与SDK错误提示共用，避免手写正则双重转义。"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, json_schema_extra={
        'allOf': [{'if': {'properties': {'kind': {'type': 'null'}}},
                   'then': {'anyOf': [
                       {'required': ['document_id'], 'properties': {'document_id': {'type': 'string'}}},
                       {'required': ['evidence_id'], 'properties': {'evidence_id': {'type': 'string'}}}]}}]})
    symbol: StockSymbol
    kind: Literal['financial', 'business', 'risk', 'document', 'announcements', None] = Field(default=None,
        description='已知document_id/evidence_id时优先省略kind，跨类别定位；否则必填明确公开类别。可用JSON null但不是字符串null。')
    period_end: Annotated[str, Field(pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')] | None = Field(default=None,
        description='可选筛选；不筛选时优先省略。指定时用YYYY-MM-DD或JSON null，不能写字符串null、嵌套引号或报告名。')
    version: Annotated[StrictInt, Field(ge=1)] | None = Field(default=None,
        description='可选内容版本筛选；不筛选时优先省略。指定时用正整数或JSON null，不是页数或字符串null。')
    document_id: Annotated[str, Field(pattern=r'^[A-Za-z0-9_.-]{1,128}$')] | None = Field(default=None,
        description='按同一原件定位多个片段，默认合并重复原文的索引；不是把它当已读完整文件。')
    evidence_id: Annotated[str, Field(min_length=1, max_length=500)] | None = Field(default=None,
        description='精确定位一个旧引用，不代表整份文件。只命中续页/同期/原因时，改用document_id找本期主要披露片段；之后仍须显式复用。')
    offset: Annotated[StrictInt, Field(ge=0)] = 0

    @model_validator(mode='after')
    def require_cross_kind_reference(self):
        """跨类别只允许精确定位；与MCP条件Schema和执行层使用相同约束。"""
        if self.kind is None and self.document_id is None and self.evidence_id is None:
            raise PydanticCustomError('archive_reference_required', 'Cross-kind query needs document_id or evidence_id')
        return self


class DocumentReadQuery(Model):
    """读页的结构契约，供MCP与SDK拒绝反馈共用；页长由文档执行层另行核验。"""
    symbol: StockSymbol
    document_id: str = Field(description='使用已打开文档的document_id，不是evidence_id或文件哈希。')
    pages: list[Annotated[StrictInt, Field(ge=1)]] = Field(min_length=1, max_length=2,
        json_schema_extra={'uniqueItems': True}, description='不重复的正整数物理页码，最多两页；可被documents.read_pages_per_call进一步收紧。')
    offset: Annotated[StrictInt, Field(ge=0)] = Field(
        description='新页使用整数0；续读仅使用同页实际返回的next_offset，不是字符串或其他页的偏移。')

    @model_validator(mode='after')
    def check_page_selection(self, info: ValidationInfo):
        """保持可配置的页数上限与唯一性；只报告契约错误，不读取文档或修正参数。"""
        maximum = (info.context or {}).get('read_pages_per_call', 2)
        if len(self.pages) > maximum:
            raise PydanticCustomError('read_page_limit', 'Too many pages for this tool', {'max_length': maximum})
        if len(set(self.pages)) != len(self.pages):
            raise PydanticCustomError('read_duplicate_pages', 'Duplicate pages are not allowed')
        return self


# 原始证据与时间

def timestamp(value: str) -> datetime:
    """解析证据时间并统一时区，拒绝无法解释的格式。"""
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("A timezone-aware timestamp is required")
    return result.astimezone(timezone.utc)


def now_iso() -> str:
    """生成当前 UTC 时间，用于获取与审计，不替代披露时间。"""
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    symbol: str
    kind: str
    source_uri: str
    source_type: str
    published_at: str | None
    available_at: str
    retrieved_at: str
    period_end: str | None
    revision: str
    units: dict[str, str]
    raw_hash: str
    license_note: str
    quality: str
    locator: str
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        """校验证据时间均带时区，且本项目可用时间不能早于实际采集时间。"""
        timestamp(self.available_at)
        timestamp(self.retrieved_at)
        if self.published_at:
            timestamp(self.published_at)
        if timestamp(self.available_at) < timestamp(self.retrieved_at):
            raise ValueError("Demo availability must not precede collection")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def is_read_original_fragment(self) -> bool:
        """识别工具产生的原文引文片段；不是标题，也不是语义真实性证明。"""
        receipt, excerpt = self.payload.get('read_receipt_id'), self.payload.get('excerpt')
        return (isinstance(receipt, str) and receipt.startswith('read:')
                and isinstance(excerpt, str) and bool(excerpt.strip()))
