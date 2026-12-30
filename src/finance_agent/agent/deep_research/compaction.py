"""专题自动压缩的进度备份与恢复。压缩时机由 SDK 决定，程序不申请或发送命令。"""

import json

from .instructions import COLLECTOR_ROLE
from .plan import context_snapshot


def save_checkpoint(recorder, handlers, session, generation, trigger):
    """PreCompact 不保证携带子任务标识，备份公开进度但不认定已完成压缩。"""
    with handlers.lock:
        state = context_snapshot(handlers, COLLECTOR_ROLE)
    checkpoint = recorder.sanitize({'generation': generation, 'session_id': session,
        'scope': 'session', 'trigger': trigger, 'state': state})
    with (recorder.directory / 'context-checkpoints.jsonl').open('a', encoding='utf-8') as file:
        file.write(json.dumps(checkpoint, ensure_ascii=False) + '\n')
    recorder.record('context_precompact', checkpoint)


def restore_payload(handlers, generation, skill_used, limit):
    """按 UTF-8 字节预算生成本次研究进度，超限只保留可回查的版本及位置。"""
    with handlers.lock:
        state = context_snapshot(handlers, COLLECTOR_ROLE)
    state['own_skill_already_executed'] = skill_used
    state['session_compactions'] = generation
    encoded = json.dumps(state, ensure_ascii=False)
    if len(encoded.encode('utf-8')) <= limit:
        return state, encoded

    # 结构化缩减，避免截断 JSON 或引用编号。完整计划和阅读记录仍可通过工具读取。
    checkpoint = state['plan_checkpoint']
    state = {k: state[k] for k in ('symbol', 'role', 'collection_budget',
        'session_compactions', 'own_skill_already_executed', 'notice')} | {
        'published_through': state['topic_scope']['published_through'],
        'full_state_requires_tools': True,
        'plan_checkpoint': {'revision': checkpoint['revision'], 'questions': [
            {'topic': q['topic'], 'status': q['status']} for q in checkpoint['questions']]}}
    state['recovery_hint'] = ('get_collection_status 的 progress 可回读完整计划和阅读位置，'
                              'research_questions 可分页回读原交付要求。按剩余额度和收尾要求续办。')
    encoded = json.dumps(state, ensure_ascii=False)
    if len(encoded.encode('utf-8')) <= limit:
        return state, encoded
    return None
