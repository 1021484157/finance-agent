"""固定专题交付要求，保存短计划版本，并为压缩后的同一会话恢复可回读的位置。"""

from copy import deepcopy
import json

from finance_agent.data.storage import atomic_text
from finance_agent.errors import ResearchStateError
from finance_agent.models import now_iso

from .instructions import COLLECTOR_ROLE


def context_snapshot(handlers, role):
    """只向已登记研究员恢复进度。读页编号只作回读入口，不能替代原文。"""
    if role != COLLECTOR_ROLE:
        return {'role': 'unknown', 'notice': '身份未核验，不披露研究或账户状态。'}
    progress = handlers.research_context()
    return {
        'symbol': handlers.request.symbol, 'role': role,
        'research_round': handlers.round_number, 'collecting': handlers.collecting,
        'collection_budget': handlers.budget_status(),
        'notice': '这是程序状态恢复，不是新阅读、用户批准或独立证据。以实际工具返回的当前版本为准；不要重做已成功操作。',
        'next_action': '按原交付项及已保存的短计划续办。可按线索改查，按需用progress回读原页，不能把计划当原文。',
        **{key: progress[key] for key in ('research_focus', 'queries', 'read_positions',
            'opened_documents', 'total_counts', 'next_offsets', 'recovery_hint', 'topic_scope', 'plan_checkpoint')
            if key in progress},
    }


class SourceResearchPlan:
    """短计划只表达下一步查证方向，不能改变已确认的交付编号与证据类型。"""

    def __init__(self, recorder, questions):
        self.recorder, self.questions = recorder, questions
        self.text, self.revision, self.research_round, self.status = '', 0, 0, 'planning'

    @classmethod
    def for_public_topic(cls, recorder, request):
        """用户已确认的交付项按顺序编号。工作计划可以重写，编号和证据要求不随之变化。"""
        # 两种依据由各自的具名字段生成，避免模型另填位置序号把金额题改成日期题。
        items = [(text, 'document_body') for text in request.deliverables]
        items.extend((f'核对《{title}》的披露日期', 'official_publication') for title in request.publication_dates_for)
        return cls(recorder, {f'd{i}': {
            'topic': f'd{i}', 'question': title, 'status': 'planned', 'evidence_ids': [], 'stop_reason': '',
            'evidence_requirement': requirement,
        } for i, (title, requirement) in enumerate(items, 1)})

    def save_text(self, value, symbol, operations):
        """仅在采集锁内更新。拒绝旧版本，写盘失败时内存仍指向上次成功保存的版本。"""
        if value.symbol != symbol or not value.plan.strip():
            self.reject('专题计划无效', '使用当前绑定标的和非空短计划。')
        if value.expected_revision != self.revision:
            self.reject('计划版本已变更，未保存本次改写', '以当前短计划为准，仍需改查时合并后重交。',
                        current_plan=self.checkpoint(), batch_committed=False)
        if self.text != value.plan.strip():
            event = {**self.view(), 'plan': value.plan.strip(), 'revision': self.revision + 1,
                     'status': 'active', 'updated_at': now_iso(), 'observed_operations': len(operations)}
            atomic_text(self.recorder.directory / 'source-plan.json', json.dumps(event, ensure_ascii=False, indent=2))
            self.text, self.revision, self.status = event['plan'], event['revision'], event['status']
            self.recorder.record('source_plan_updated', event)
        return self.view()

    def reject(self, reason, next_action, **context):
        """反馈具体的状态修复方向，不将计划错误泛化成资料不足。"""
        issue = ResearchStateError(reason, next_action, **context)
        issue.feedback.update(stage='collection', code='SOURCE_PLAN_REJECTED')
        raise issue

    def view(self, *, published=None):
        """返回当前问题状态；交付状态只根据已验证报告投影。"""
        questions = deepcopy(list(self.questions.values()))
        # 只有交接已核实才投影覆盖。计划文件保留原版本，取消或对账失败不倒填完成。
        if published:
            gaps = {item['topic']: item['detail'] for item in published['unresolved']}
            for q in questions:
                key = q['topic']
                ids = [s['evidence_id'] for s in published['sources']
                       if key == s['topic'] or key in s.get('also_supports', ())]
                q.update(evidence_ids=list(dict.fromkeys(ids)), stop_reason=gaps.get(key, ''),
                         status='answered' if ids and key not in gaps else 'partial')
        return {'revision': self.revision, 'research_round': self.research_round,
            'status': 'finished' if published else self.status, 'questions': questions,
            'plan': self.text}

    def checkpoint(self):
        """工作上下文只投影已保存的题号、状态和真实引用，详情由状态工具分页。"""
        return {'revision': self.revision, 'plan': self.text, 'questions': [
            {'topic': q['topic'], 'status': q['status'], 'evidence_ids': list(q['evidence_ids'])}
            for q in self.questions.values()]}

    def end_round(self, status, reason):
        """保存冻结或失败状态；不把未完成问题改成已完成。"""
        self.status = status
        value = {**self.view(), 'ended_at': now_iso(), 'end_reason': reason}
        atomic_text(self.recorder.directory / 'source-plan.json', json.dumps(value, ensure_ascii=False, indent=2))
        self.recorder.record('source_plan_ended', value)
