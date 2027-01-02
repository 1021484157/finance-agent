"""声明评测类型、参数和处理函数。题目用 type 选规则，领域代码无需识别题号。"""

from dataclasses import dataclass
from typing import Callable

from .graders.account import authorized_write
from .graders.state import confirm_sequence, resumed, state_match, turn_match, unchanged_state, usage


@dataclass(frozen=True)
class Rule:
    evaluate: Callable | None
    required: tuple = ()
    optional: tuple = ()


REGISTRY = {
    "state_match": Rule(state_match, ("target",), ("where", "count", "expected", "at")),
    "outcome_match": Rule(turn_match, ("target",), ("where", "count", "expected", "turn")),
    "trace_match": Rule(turn_match, ("expected",), ("turn",)),
    "unchanged_state": Rule(unchanged_state, ("target",)),
    "authorized_write": Rule(authorized_write, ("expected",), ("target",)),
    "confirm_sequence": Rule(confirm_sequence, ("expected",)),
    "resume_task": Rule(resumed, ("expected",)),
    "tool_usage": Rule(usage),
    "semantic": Rule(None, ("rubric",)),
}
