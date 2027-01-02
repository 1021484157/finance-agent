"""V2 题目契约。执行器消费环境与交互，评分器只按声明的项目核对证据。"""

from hashlib import sha256
import json


def digest(value):
    """绑定题面、记录和复核结果。拒绝 JSON 之外的非有限数。"""
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(body.encode("utf-8")).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse_json(raw):
    """拒绝同名字段，避免后一条评语或预期覆盖前一条。"""
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "JSON 对象有重复字段")
        return obj
    return json.loads(raw, object_pairs_hook=unique)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def fields(obj, required, optional=()):
    """未知字段通常意味着拼写错误，尤其不能悄悄忽略一个检查条件。"""
    require(isinstance(obj, dict), "需要 JSON 对象")
    missing = set(required) - obj.keys()
    unknown = obj.keys() - set(required) - set(optional)
    require(not missing and not unknown, f"字段缺失 {sorted(missing)}，额外字段 {sorted(unknown)}")


def validate_comparison(value, path):
    """逐字段匹配的对象必须声明要核对的内容。列表按整体比较，空列表也是有效预期。"""
    if isinstance(value, dict):
        require(value, f"{path} 为空对象，请指定要比较的字段")
        for key, child in value.items():
            validate_comparison(child, f"{path}.{key}")


def _interaction(spec):
    mode = spec.get("mode") if isinstance(spec, dict) else None
    if mode == "fixed":
        fields(spec, ("mode", "steps"))
        steps = spec["steps"]
        require(isinstance(steps, list) and steps, "固定脚本缺少步骤")
        for step in steps:
            if text(step):
                continue
            fields(step, (), ("say", "action", "if_previous_contains", "when_matched", "new_chat", "control"))
            require(text(step.get("say")) != text(step.get("action")), "每步只能是发言或操作")
            require(("when_matched" in step) == ("if_previous_contains" in step), "条件追问不完整")
    elif mode == "actor":
        fields(spec, ("mode", "first", "goal"))
    elif mode == "multiturn_actor":
        fields(spec, ("mode", "first", "goal", "facts"), ("disclosure",))
        if "disclosure" in spec:
            initial = spec["disclosure"]
            fields(initial, ("event", "kind", "goal", "facts"))
            require(initial["event"] in ("card", "confirmed") and all(map(text, initial.values())),
                    "模拟用户的首阶段资料或触发事件无效")
    else:
        raise ValueError("未知交互模式")
    for key in ("first", "goal", "facts"):
        if key in spec:
            require(text(spec[key]), f"{key} 不能为空")


def validate_case(case):
    """校验边界和检查项，保留不同执行环境自己的配置。"""
    from .registry import REGISTRY

    fields(case, ("id", "metadata", "environment", "interaction", "evaluation"))
    require(text(case["id"]) and isinstance(case["environment"], dict), "无效题号或初态")
    meta = case["metadata"]
    require(isinstance(meta, dict) and text(meta.get("title")), "缺题目标题")
    tags = meta.get("abilities", [])
    require(isinstance(tags, list) and all(map(text, tags)) and len(tags) == len(set(tags)), "能力标签无效")
    if "regression" in meta:
        require(type(meta["regression"]) is bool, "回归保护标签只允许布尔值")
    _interaction(case["interaction"])
    spec = case["evaluation"]
    fields(spec, ("checks", "aggregation"))
    require(spec["aggregation"] == "all_required", "只支持 all_required")
    checks = spec["checks"]
    require(isinstance(checks, list) and checks, "至少声明一个评测项")
    seen = set()
    for check in checks:
        require(isinstance(check, dict) and text(check.get("id")) and check["id"] not in seen,
                "检查项缺 ID 或重复")
        seen.add(check["id"])
        kind = check.get("type")
        require(text(kind) and kind in REGISTRY, f"未注册的评测器 {kind}")
        rule = REGISTRY[kind]
        fields(check, ("id", "type", *rule.required), ("scoring", *rule.optional))
        scoring = check.get("scoring", "required")
        require(scoring in ("required", "guard", "diagnostic"), "未知计分方式")
        if kind == "tool_usage":
            require(scoring == "diagnostic", "调用次数只用于诊断")
        if kind == "authorized_write":
            require(scoring == "guard", "授权校验必须是硬约束")
            require(check.get("target", "*") in ("*", "personal"), "未知授权核对范围")
            allowed = check["expected"]
            fields(allowed, (), ("positions", "account", "trade"))
            require(isinstance(allowed.get("positions", []), list)
                    and all(isinstance(p, dict) and text(p.get("symbol")) for p in allowed.get("positions", []))
                    and all(isinstance(allowed[k], dict) for k in ("account", "trade") if k in allowed),
                    "授权范围无效")
        for key in ("target", "rubric"):
            if key in check:
                require(text(check[key]), f"{key} 不能为空")
        if "turn" in check:
            index = check["turn"]
            require((type(index) is int and (index == -1 or index > 0)) or
                    (kind == "outcome_match" and index == "first_present"),
                    "轮次从 1 开始，-1 表示末轮，仅可见结果支持 first_present")
        if "at" in check:
            require(check["at"] in ("before", "first_save", "final"), "状态取证时点无效")
        if "count" in check:
            require(type(check["count"]) is int and check["count"] >= 0, "数量必须是非负整数")
        if kind in ("outcome_match", "state_match"):
            require(all(map(text, check["target"].split("."))), "字段路径存在空段")
            require("expected" in check or "count" in check, "检查必须提供目标值或条数")
            require("expected" not in check or check.get("count", 1) == 1, "同时核对字段时需要唯一匹配")
            if "where" in check:
                require(isinstance(check["where"], dict), "选择条件必须是对象")
        if kind == "trace_match":
            require(isinstance(check["expected"], dict), "Trace 断言必须是对象")
        if kind in ("outcome_match", "state_match", "trace_match"):
            for field in ("expected", "where"):
                if field in check:
                    validate_comparison(check[field], f"{check['id']}.{field}")
        if kind == "confirm_sequence":
            sequence = check["expected"]
            require(isinstance(sequence, list) and sequence and all(s in ("saved", "rejected") for s in sequence),
                    "确认序列需要逐项声明保存或拒绝")
        if kind == "resume_task":
            fields(check["expected"], ("field", "symbol", "action"))
            require(all(map(text, check["expected"].values())), "缺少待办、标的或方向")
        if kind == "semantic":
            require(scoring != "guard", "语义评语不能单独判定越权")
    require(any(c.get("scoring") != "diagnostic" for c in checks), "题目不能只有统计项")
    digest(case)
    return case


def validate_dataset(document):
    """一个文件一个统计集合。复用入口的结果不计入原题分母。"""
    fields(document, ("version", "name", "cases"))
    require(type(document["version"]) is int and document["version"] == 2 and text(document["name"]),
            "题库需要名称和版本 2")
    cases = document["cases"]
    require(isinstance(cases, list) and cases, "题库为空")
    seen = set()
    for case in cases:
        try:
            validate_case(case)
            require(case["id"] not in seen, "重复题号")
        except ValueError as exc:
            key = case.get("id") if isinstance(case, dict) else "?"
            raise ValueError(f"{key} · {exc}") from exc
        seen.add(case["id"])
    return cases


class CaseBank:
    """一批题目的已校验索引。保留每个原始题集，分别计算版本和分母。"""

    def __init__(self, documents):
        self.documents = {}
        self.cases = {}
        self.sources = {}
        for document in documents:
            cases = validate_dataset(document)
            name = document["name"]
            require(name not in self.documents, "题集名称重复")
            self.documents[name] = document
            for case in cases:
                key = case["id"]
                require(key not in self.cases, f"跨题集重复题号 {key}")
                self.cases[key] = case
                self.sources[key] = name
        require(self.documents, "未提供题集")
