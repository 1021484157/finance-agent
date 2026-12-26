"""核验结构化 Wiki 引用、可展示格式和显式算式。交易意图与理由由模型根据上下文判断。"""

import re

from finance_agent.calculations import check_number_order
from finance_agent.agent.tools.order_schema import PaperRepairError


def validate_strategy_wiki(submission, sources, reads, *, wiki=None, cutoff=None):
    """按本轮回执核对各位置和提交时的可用版本。历史模拟只检查截止时已知的更正。"""
    declared = {item.ref: item for item in submission.wiki_usage}
    if len(declared) != len(submission.wiki_usage) or declared.keys() != reads.keys():
        known = "、".join(f"{key} 对应来源 {list(r.numbers)}" for key, r in reads.items())
        raise ValueError(f"wiki_usage 须逐项声明本轮正文且代号不重复。{known or '本轮未读笔记正文，省略该字段'}。"
                         "总述填 analysis_sources，卡序号填 rule_numbers（从 1 开始），未用均填 []。")
    # 旧聊天可带有相同 URL 甚至相同笔记。仅本轮正文回执中分配的编号可作为笔记依据。
    by_number = {n: key for key, read in reads.items() for n in read.numbers}
    symbols = {rule.symbol for rule in submission.rules}

    def check_number(number, field, allowed):
        if number > len(sources):
            raise ValueError(f"{field} 来源编号须引用本轮已提供的来源。")
        row = sources[number - 1]
        ref = by_number.get(number)
        if not ref:
            if row.get("wiki_note_id") or row.get("wiki_note_version"):
                raise ValueError(f"{field} 来源 {number} 是旧链接。请回读该笔记正文并使用本轮历史来源编号。")
            return None
        read = reads[ref]
        if (row.get("wiki_note_id"), row.get("wiki_note_version")) != (read.identifier, read.version):
            raise ValueError(f"{field} 来源 {number} 与 {ref} 实读版本不一致，请重新核对笔记。")
        if row.get("symbol") not in allowed:
            raise ValueError(f"{field} 来源 {number} 的笔记标的与策略不符。")
        return ref

    analysis_numbers = []
    for key, usage in declared.items():
        if any(n > len(submission.rules) for n in usage.rule_numbers):
            raise ValueError(f"wiki_usage {key} 的 rule_numbers 只能填 1 至 {len(submission.rules)} 的卡序号。")
        if usage.analysis_sources or usage.rule_numbers:
            read = reads[key]
            current = wiki.research_note(read.identifier) if wiki else None
            note = wiki.note_at(current, cutoff, read.version) if current else None
            if not note or (not cutoff and current["saved_at"] != read.version) or wiki.needs_review(note, cutoff):
                raise ValueError(f"wiki_usage {key} 对应笔记已变化、撤回或待复核。请回读可用版本，"
                                 "或移除旧判断及引用并将原代号两列留空。")
        for number in usage.analysis_sources:
            if check_number(number, "wiki_usage.analysis_sources", symbols) != key:
                raise ValueError(f"wiki_usage {key} 的 analysis_sources 仅可选 {list(reads[key].numbers)}。")
            analysis_numbers.append(number)
    for index, rule in enumerate(submission.rules, 1):
        field = f"rules[{index - 1}].source_numbers"
        selected = {check_number(n, field, {rule.symbol}) for n in rule.source_numbers}
        for key, usage in declared.items():
            if (index in usage.rule_numbers) != (key in selected):
                raise ValueError(f"第 {index} 张卡的 {field} 与 wiki_usage {key} 不一致。采用时在本卡选择"
                                 f"支持判断的来源 {list(reads[key].numbers)}，并在 rule_numbers 填 {index}。"
                                 "未采用则移除相应判断和引用，完整重交。")
    return list(dict.fromkeys(analysis_numbers))


def _check_strategy_text(text, field, number=None):
    """定位不可直接发布的原文字段。只退回重写，不猜被替换的字或替模型改数字。"""
    label = f"第{number}张 {field}" if number else field
    if not text.strip():
        raise PaperRepairError(f"{label} 不能为空。", card=number, field=field)
    if re.search(r"\[\s*tool\s*[:：]\s*[\w.-]+\s*\]", text, re.I):
        raise PaperRepairError(f"{label} 含工具占位符。请删除占位符，仅引用本轮已核实来源。", card=number, field=field)
    if "\ufffd" in text:
        raise PaperRepairError(f"{label} 含损坏字符，请依据已核实信息重写。", card=number, field=field)
    try:
        check_number_order(text, explicit_only=True)
    except ValueError as exc:
        detail = str(exc).removeprefix("策略总述") if field != "analysis" else str(exc)
        raise PaperRepairError(f"{label} {detail}", card=number, field=field) from exc


def strategy_text_errors(submission):
    """一次反馈全部格式错误，保留卡号和字段供历史模拟局部修订。"""
    fields = [(key, getattr(rule, key), i) for i, rule in enumerate(submission.rules, 1)
              for key in ("reason", "after_execution")]
    for key, text, number in [*fields, ("analysis", submission.analysis, None)]:
        if text is not None:
            try:
                _check_strategy_text(text, key, number)
            except PaperRepairError as exc:
                yield exc
