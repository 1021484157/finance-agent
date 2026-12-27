"""隔离本次研究可见的业务时刻。磁盘写入时间、网络超时和审计时间始终用真实时钟。"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))
_DECISION_TIME: ContextVar[datetime | None] = ContextVar("advisor_decision_time", default=None)


def decision_time() -> datetime | None:
    """未进入历史决策时，不把普通的披露截止误当作用户当时已经写下判断。"""
    return _DECISION_TIME.get()


@contextmanager
def historical_view(at: datetime | None):
    """嵌套查档只能收紧观察上限。异常退出后恢复调用方的范围，不改全局 Wiki。"""
    if at is None:
        yield
        return
    if at.utcoffset() is None:
        raise ValueError("历史决策时点必须包含时区")
    limit = at.astimezone(BEIJING)
    token = _DECISION_TIME.set(min(limit, decision_time() or limit))
    try:
        yield
    finally:
        _DECISION_TIME.reset(token)


def known_at_decision(record: dict) -> bool:
    """模拟写入使用业务形成时间，普通记录用实际版本时间。时区缺失时不向历史决策展示。"""
    limit = decision_time()
    if not limit:
        return True
    try:
        formed = datetime.fromisoformat(record.get("simulated_formed_at") or record["saved_at"])
        return formed.utcoffset() is not None and formed <= limit
    except (TypeError, ValueError, KeyError):
        return False
