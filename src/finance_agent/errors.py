"""共用错误类型与安全失败信号。

只生成机器可识别的诊断，不运行 SDK、不渲染报告、不输出密钥或任意拒绝值。"""
import re


# 任务与来源错误

class TaskFailure(RuntimeError):
    def __init__(self, failure):
        self.failure = failure
        super().__init__(failure['reason'])


def failure(stage, code, reason, next_action, *, retryable=False, status='failed', **details):
    """构造或记录明确失败信号，保留阶段、原因及下一步动作。"""
    return {'stage': stage, 'code': code, 'status': status, 'reason': reason,
            'retryable': retryable, 'next_action': next_action, **details}


def exception_failure(exc, stage):
    """将已知异常归类为有限恢复信号，不泄漏原始异常中的敏感内容。"""
    if isinstance(exc, TaskFailure):
        return exc.failure
    text = str(exc)
    if isinstance(exc, TimeoutError):
        return failure(stage, 'STAGE_TIMEOUT', '阶段执行超过时间上限', '保留已完成结果，检查服务状态后重新发起任务')
    if 'structured' in text.lower() or 'successful result' in text.lower():
        return failure(stage, 'STRUCTURED_OUTPUT_MISSING', '未取得可校验的结构化结果', '查看同一 Session 的工具反馈；不将自由文本当作策略发布')
    if 'budget' in text.lower():
        return failure(stage, 'CALL_BUDGET_EXHAUSTED', '调用预算已耗尽', '停止自动重试，检查失败原因后由用户重新发起任务',
                       budget_kind=getattr(exc, 'budget_kind', 'unspecified'), recovery_allowed=False)
    if 'financial' in text.lower() or 'blocking review' in text.lower():
        return failure(stage, 'EVIDENCE_OR_REVIEW_BLOCKED', '证据不足或存在阻断意见，候选计划未通过校验',
                       '补充有效财报；没有充分依据时仅提交观察与资料缺口')
    return failure(stage, 'VALIDATION_REJECTED' if isinstance(exc, ValueError) else 'STAGE_FAILED',
                   '程序校验拒绝本阶段结果' if isinstance(exc, ValueError) else '阶段未能完成',
                   '查看业务审计定位具体错误；不发布未经校验的建议', error_type=type(exc).__name__)


def sdk_result_failure(result, stage):
    """保留 SDK 终止结果里的真实 Proxy 预算原因，不笼统归为 Schema 错误。"""
    if (getattr(result, 'is_error', False)
            and getattr(result, 'api_error_status', None) == 402
            and 'Finance model-call budget exhausted; do not retry' in (getattr(result, 'result', '') or '')):
        match = re.search(r'budget_kind=(model_calls|cumulative_spend|run_spend)', result.result or '')
        return failure(stage, 'CALL_BUDGET_EXHAUSTED',
                       '本地模型请求次数或费用预留门禁已停止任务',
                       '停止自动重试；按budget_kind区分请求次数、单次费用或历史累计费用，核对原生日志并结算未用预留，不自动追加或重置预算。',
                       budget_kind=match[1] if match else 'legacy_unspecified', recovery_allowed=False)
    return None


def sdk_subagent_failure(message, calls):
    """识别原生子 Agent 轮次耗尽的部分结果，不能将通知完成当作研究通过。"""
    if getattr(message, 'subtype', None) != 'task_notification':
        return None
    data = getattr(message, 'data', {})
    if not isinstance(data, dict):
        return None
    call = calls.get(data.get('tool_use_id'), {})
    if call.get('role') != 'coordinator' or call.get('name') != 'Agent':
        return None
    match = re.match(r'NOTE: this agent stopped at its (\d+)-turn limit before finishing\.', data.get('summary', ''))
    if not match:
        return None
    role = call['input'].get('subagent_type')
    return failure('collection' if role == 'source-researcher' else 'analysis', 'SUBAGENT_TURN_LIMIT',
        'SDK子Agent达到轮次上限，仅返回局部结果；冻结或简报已记录不等于委派完成。',
        '查看该角色Trace，调整任务范围或SDK turn预算后重跑；不重复委派、伪造完成收据或跳过门禁。',
        actor=role, sdk_turn_limit=int(match[1]), recovery_allowed=False)


def evidence_gap(kind, stage='analysis', *, selectors=None):
    """描述实际缺少的证据类型，不混淆技术故障与研究局限。"""
    return failure(stage, 'EVIDENCE_UNAVAILABLE', f'本次查询未取得可验证的 {kind} 证据',
                   '此缺失仅适用于返回的查询条件，不代表其他报告期、类别或整个研究均无资料。'
                   '使用已读且适用的证据；仅对足以改变结论的重大缺口登记补采。'
                   '是否不足由实际覆盖与专家复核判断，不编造来源或推断未来事实。',
                   status='insufficient_evidence', kind=kind, scope='query', selectors=selectors or {})


# 正文格式错误

class NumericProseError(ValueError):
    def __init__(self, fields):
        self.offending_fields = fields
        super().__init__('Final prose contains numeric figures reserved for program-rendered tables; this is an output-format error, not missing evidence')


class UnreadableProseError(ValueError):
    """模型说明含替代字符，必须明确重写，不能静默猜测缺字或修改来源原文。"""
    def __init__(self, fields, numeric_fields=()):
        """只反馈已知输出字段路径，不回显账户/证据文字。"""
        self.unreadable_fields = list(fields)
        self.numeric_fields = list(numeric_fields)
        self.offending_fields = list(dict.fromkeys([*fields, *numeric_fields]))
        super().__init__('Final model prose contains Unicode replacement characters; repair text, not evidence or strategy')


# 引用错误

class CitationValidationError(ValueError):
    """Precise citation repair facts; never echo arbitrary rejected input."""
    def __init__(self, errors):
        self.errors = errors
        self.offending_fields = list(dict.fromkeys(item['path'] for item in errors))
        super().__init__(errors[0]['reason'])


# 研究状态错误

class ResearchStateError(ValueError):
    """Only controller-authored diagnostics, never arbitrary exception text."""
    def __init__(self, reason, next_action, **context):
        super().__init__(reason)
        self.feedback = {'stage': 'analysis', 'code': 'RESEARCH_STATE_REJECTED',
                         'status': 'failed', 'reason': reason, 'retryable': False,
                         'next_action': next_action, **context}
