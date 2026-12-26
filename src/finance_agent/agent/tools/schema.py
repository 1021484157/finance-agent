"""通用工具参数与说明。注册基础工具无需导入策略、账户或具体数据源。"""


def advisor_tool_schema(model):
    """展开无循环的 Schema 引用，提供给 SDK MCP 工具。"""
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def expand(item):
        if isinstance(item, dict):
            if "$ref" in item:
                return expand(definitions[item["$ref"].split("/")[-1]])
            # Pydantic 自动生成的展示标题不是参数约束。保留名为 title 的真实业务字段。
            return {key: expand(value) for key, value in item.items()
                    if key != "title" or not isinstance(value, str)}
        if isinstance(item, list):
            return [expand(value) for value in item]
        return item

    return expand(schema)


def workspace_tool(name, purpose, usage, effect, result, boundary, properties):
    """用统一的用途、适用、数据与影响、返回、边界定义助手本地工具。"""
    return {"name": name, "description": (
        f"用途：{purpose}\n适用：{usage}\n数据与影响：{effect}\n返回：{result}\n边界：{boundary}"
    ), "input_schema": {"type": "object", "properties": properties,
                        "required": list(properties), "additionalProperties": False}}
