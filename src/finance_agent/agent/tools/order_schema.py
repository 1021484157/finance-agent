"""策略工具的输入契约。聊天和模拟仓共用条件单结构，各自保留不同的提交要求。"""

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from finance_agent.conditional_orders import PERCENT_PATTERN
from finance_agent.agent.tools.strategy_tasks import account_gap_message
from pydantic import AfterValidator, BaseModel, Field, StringConstraints
from typing import Annotated, Literal



ZERO_ACTIONS = {"观察", "持有"}


BEIJING = timezone(timedelta(hours=8))


PriceText = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,8}(\.[0-9]{1,4})?$")]


SourceNumber = Annotated[int, Field(strict=True, ge=1)]


class StrategyModel(BaseModel, extra="forbid"):
    """工具输入通过同一份模型声明和检查。"""


class PriceCondition(StrategyModel):
    """最新价与阈值的比较。"""

    operator: Literal["gte", "lte"]
    price_cny: PriceText


class OrderTrigger(PriceCondition):
    """定价单直接触价。反弹或回落单在触价后跟踪极值，观察与失效条件不接受该参数。"""

    reversal_pct: str | None = Field(default=None, pattern=PERCENT_PATTERN,
        description="定价买卖省略。反弹买入用 lte，回落卖出用 gte，price_cny 为监控价。"
                    "从监控以来最低价反弹或最高价回落的百分数，0 到 100 之间，不含端点，填 '2' 表示 2%。")


class DraftOrder(StrategyModel):
    """单次限价委托的触发、有效期与提前失效参数。"""

    trigger: OrderTrigger
    quantity: int = Field(strict=True, gt=0, le=100_000_000,
                          description="股数。助手支持的买入或加仓按 100 股整手提交；卖出受已核对可卖量与整手约束。")
    limit_price_cny: PriceText = Field(description="买入最高成交价或卖出最低成交价。触发后不保证成交。")
    valid_from: datetime = Field(description="北京时间。指定区间尚未到期时保留原起点，不顺延，已过去的时段不追溯触发。仅给起始日则用开盘。")
    valid_until: datetime = Field(description="北京时间。指定期限不擅改，仅给截止日则用收盘。已过期请向用户确认新区间。")
    invalidate: PriceCondition | None = Field(default=None,
        description="可省略。仅用于触发前取消，不能当成交后止损。触发 lte 时只可设更高价 gte，触发 gte 时只可设更低价 lte。")


class RuleFields(StrategyModel):
    """普通聊天与模拟仓共用的标的、动作、来源和委托字段。"""

    symbol: str = Field(max_length=12, description="复制持仓核对回执里的 symbol，含交易所前缀与六位代码。")
    action: Literal["观察", "持有", "买入", "加仓", "减仓", "卖出"]
    source_numbers: list[SourceNumber] = Field(default_factory=list, max_length=8,
        description="委托须引用本轮该股日线的来源编号。沿用笔记时至少选一条支持该判断的同版历史来源。")
    order: DraftOrder | None = Field(default=None, description=(
        "买卖或加减仓必填，仅用 order.trigger。若价格触及后还须企稳、放量或人工确认，"
        "不能替换为价格单。只观察或持有时省略。"))
    watch_trigger: PriceCondition | None = Field(default=None, description=(
        "仅 action=观察 可选。按需要指定提醒方向和正价，只提醒，不创建委托。"))


class StrategyRule(RuleFields):
    """内部校验模型。模拟仓保留旧版文字与局部修订协议。"""

    reason: str = Field(min_length=1, max_length=360,
        description="只写为何选这个位置或动作，以及什么市场变化会削弱理由。委托、期限和成交边界由程序展示。")
    after_execution: str | None = Field(default=None, min_length=1, max_length=280,
        description="仅写买卖单成交后需复核的事项。金额由卡片展示，不重复测算。不能自动追加委托。观察和持有请省略。")


class WikiUsage(StrategyModel):
    """模型声明判断用在哪里，版本、可选证据由工具回执确定。"""

    ref: str = Field(pattern=r"^W[1-9][0-9]*$", description="复制本轮笔记正文的策略引用代号，例 W3")
    analysis_sources: list[SourceNumber] = Field(description="总述采用此判断的历史来源编号，未采用填 []")
    rule_numbers: list[SourceNumber] = Field(max_length=6, description="采用此判断的卡序号，从 1 开始，未采用填 []")


class LessonUse(StrategyModel):
    """采用声明只能绑定当次送达的复盘版本。没有采纳时也要留下理由。"""

    ref: str = Field(pattern=r"^L[1-9][0-9]*$", description="本次模拟决策收到的候选经验代号")
    action: Literal["apply", "partial", "reject", "irrelevant"]
    reason: str = Field(min_length=1, max_length=240, description="具体影响哪项决策。部分采用时说明采用和放弃了什么。")
    rule_numbers: list[SourceNumber] = Field(max_length=6, description="全部或部分采用时绑定受影响的卡，含观察和持有，从 1 起。其余填 []")


class StrategyContext(StrategyModel):
    """任务绑定与版本化笔记引用，两种策略入口共用。"""

    task_id: str | None = Field(default=None, max_length=80, description="日常对话只允许当前待办 ID，新策略和已完成后的修改省略。")
    wiki_usage: list[WikiUsage] = Field(default_factory=list,
        description="每个本轮策略引用代号一项。未收到代号时省略。例：总述与第一张卡均用 W3，填 ref=W3、analysis_sources=[3]、rule_numbers=[1]，第一张卡来源也选 3。")


class StrategySubmission(StrategyContext):
    """内部统一校验形态，兼容原模拟仓提交与修订。"""

    analysis: str = Field(min_length=1, max_length=1800,
        description="简述倾向、关键依据、反证及资料局限。每项只写有出处的短句。资金只使用已确认账户。"
                    "执行细节只填 order，程序生成起止日期、触发、委托、提前失效及测算。省略对撮合结果的推演。")
    rules: list[StrategyRule] = Field(min_length=1, max_length=6,
        description="每项生成一张可见卡。单股单方向默认一张，明确要求多档、双向或比较方案时再分别列出。"
                    "指定一笔委托只交一张，不为原有仓位另加持有卡。")
    lesson_usage: list[LessonUse] = Field(default_factory=list, max_length=3,
        description="仅模拟仓收到 L 代号时逐项声明。apply 采用，partial 部分采用，reject 完全拒绝，irrelevant 无关。未收到则省略。")


# 只限制明确的金额、股数和百分数写法。行业名、报告期、经营成本等分析词可正常使用。
_CARD_VALUE = re.compile(r"[%‰‱¥$]|\d[万亿]?(?:元|股)|[零〇一二两三四五六七八九十百千万亿]+(?:元|股)|百分之[零〇一二两三四五六七八九十百\d]")


def _qualitative_text(value: str) -> str:
    """测算只展示工具产生的值。此处不推断自然语言里的方向、数量或因果。"""
    if _CARD_VALUE.search("".join(unicodedata.normalize("NFKC", value).split())):
        raise ValueError("仅写定性市场判断，金额、股数和百分数由订单与账户计算后展示")
    return value


QualitativeText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=360),
                            AfterValidator(_qualitative_text)]


class StrategyAnalysis(StrategyModel):
    """模型只提交定性判断，数值来自工具回执和订单。"""

    thesis: QualitativeText = Field(description="结合已核验依据说明倾向。不写具体数值、执行条件或额外指令。")
    risk: QualitativeText = Field(description="说明主要风险和材料局限，不写数值。")
    counter_evidence: QualitativeText = Field(description="哪些事实或变化会削弱判断。缺少反证时说明待核项，不编造。")

    def render(self) -> str:
        """保留模型原意，仅统一三个段落的顺序和标签。"""
        return f"**判断依据**　{self.thesis}\n\n**风险与局限**　{self.risk}\n\n**反证与待核**　{self.counter_evidence}"


class ChatStrategyRule(RuleFields):
    """成交后复核说明由程序生成，普通聊天不开放额外指令字段。"""

    reason: QualitativeText = Field(description="仅写选价或行动的定性理由。不复述订单数字、测算结果或额外指令。")


class ChatStrategySubmission(StrategyContext):
    """日常聊天的唯一提交协议，模型不能传入测算结果或自由格式的成交后指令。"""

    analysis: StrategyAnalysis
    rules: list[ChatStrategyRule] = Field(min_length=1, max_length=6,
        description="每项一张卡。指定单笔只交一张，明确要求多档、双向或比较时再分列。")

    def to_submission(self) -> StrategySubmission:
        """逐段保留原文边界，展示标签不参与共用的引用和委托校验。"""
        text = "\n".join(self.analysis.model_dump().values())
        return StrategySubmission(**self.model_dump(exclude={"analysis"}), analysis=text)


class PaperStrategyRequest(StrategySubmission):
    """模拟仓同一工具的两种输入。初次仍按 StrategySubmission 强制校验完整字段。"""

    repair_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{10}$",
        description="仅局部修订时原样复制最近回执中的编号。未获编号或整份重交时必须省略，不能自拟。")
    rule_number: SourceNumber | None = Field(default=None,
        description="仅改卡时填回包指定的卡号，从1开始。此时 rules 只传该卡。")
    needs_analysis: bool | None = Field(default=None, strict=True,
        description="回执标记，可省略或原样返回。是否需要重交总述以工具保留的回执为准。")
    analysis: str | None = Field(default=None, min_length=1, max_length=1800,
        description="初交必填，含依据、反证和局限。价格触发后仍需限价撮合。复盘采用情况在 lesson_usage 逐条展示。"
                    "纠错若涉及原文中的价格或数量，须同步修正。")
    rules: list[StrategyRule] = Field(default_factory=list, min_length=1, max_length=6,
        description="初交传全部卡。纠错传一张完整替换卡，单补复盘反馈时省略。")


class PaperRepairError(ValueError):
    """可定位的拒绝，只允许当前模拟决策给对应卡或复盘声明发纠错回执。"""

    def __init__(self, message, *, card=None, field=None, invalid_refs=()):
        super().__init__(message)
        self.card, self.field = card, field
        self.invalid_refs = invalid_refs


class OrderInputsMissing(ValueError):
    """条件策略缺少账户输入，返回可登记为待办的字段名。"""

    def __init__(self, fields):
        self.fields = list(dict.fromkeys(fields))
        super().__init__(account_gap_message(self.fields))

    def tool_feedback(self):
        """未登记数据先由用户确认，回执不能让模型把口述值直接填进查询。"""
        paths = {"available_cash_cny": "个人账户已确认的可用现金（人民币元）",
                 "sellable_quantity": "个人账户可卖股数",
                 "quantity": "个人账户总股数"}
        needed = "、".join(paths[f] for f in self.fields)
        return {"code": "ORDER_INPUTS_MISSING", "missing_fields": self.fields,
                "error": f"持仓工具尚未核对到 {needed}，未生成委托。"
                         "持仓或资金更新用 prepare_account_changes，确认后重查。"
                         "用 update_advisor_task 绑定任务，保存后重新核对。缺资料先登记策略待办并追问。"}
