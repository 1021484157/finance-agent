"""将参数模型转换为工具注册使用的输入约束。"""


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
