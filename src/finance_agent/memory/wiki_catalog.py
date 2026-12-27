"""研究百科的索引字段。浏览和工具共用分类，老笔记按可见版本生成缺省值，不改原档。"""

import hashlib
import json
import re

from finance_agent.data.identity import stock_code


LEVELS = {"L1": "事实与证据", "L2": "专题研究", "L3": "投资认知"}
# 只对标题和议题做保守的导航提示。一个议题可以从多个栏目进入。
CATEGORY_HINTS = {
    "公司概况": ("公司概况", "股权", "管理层", "实控人", "股东"),
    "主营业务": ("主营", "产品", "产能", "订单", "业务", "客户"),
    "财务": ("财务", "现金流", "收入", "营收", "利润", "现金", "毛利", "负债", "资产", "应收", "预付",
           "存货", "账龄", "折旧", "货币资金", "政府补助", "扣非", "减值", "盈利", "研发费用"),
    "行业": ("行业", "产业链", "市场份额", "供需", "竞争格局", "景气"),
    "事件": ("事件", "更正", "回购", "分红", "重组", "并购", "扩产", "诉讼"),
    "风险": ("风险", "减值", "坏账", "受限", "质押", "诉讼", "逾期"),
    "投资逻辑": ("投资逻辑", "估值", "护城河", "投资假设", "竞争优势"),
}
CATEGORIES = tuple(CATEGORY_HINTS)
# 老笔记只摘取题名里已经出现的主题词。手工清空 tags 后不再补回。
TITLE_TOPICS = ("现金流", "应收账款", "账龄", "预付款项", "合同负债", "货币资金", "政府补助", "固定资产",
                "毛利率", "存货", "扣非", "营业收入", "研发投入", "净利润", "减值", "回购", "分红",
                "产业链", "市场份额", "半导体", "数据中心", "AI服务器", "PCB")
CATALOG_KEYS = ("level", "categories", "tags", "industries")
TAG_LIMIT = 6
TAG_SIZE = 20
TAG_PATTERN = r"^[a-zA-Z0-9\u3400-\u9fff][a-zA-Z0-9\u3400-\u9fff .+&·_-]*$"


def clean_tag(value):
    """短标签只标记研究主题，不容纳交易指令、账户数据、外链或整段研究文字。"""
    if (not isinstance(value, str) or not 1 <= len(value) <= TAG_SIZE
            or not re.fullmatch(TAG_PATTERN, value) or value.strip() != value
            or re.search(r"持仓|仓位|买入|卖出|可卖|成本价|账户|可用现金|个人偏好|我持有|我的|\d+\s*(?:股|元|万)|^\d+$", value)):
        raise ValueError(f"标签请用 1 至 {TAG_SIZE} 字的公开研究主题，不含交易信息、私人信息或特殊标记。")
    return " ".join(value.split())


def catalog_fields(data):
    """只返回请求明确给出的字段，修订时缺省不覆盖已有分类。空标签数组允许手动清除。"""
    result = {}
    if "level" in data:
        if data["level"] not in tuple(LEVELS):
            raise ValueError("层级 level 只能选 L1、L2 或 L3")
        result["level"] = data["level"]
    if "categories" in data:
        items = data["categories"]
        if not isinstance(items, list) or not 1 <= len(items) <= len(CATEGORIES) or any(
                item not in CATEGORIES for item in items):
            raise ValueError("categories 请选择至少一个栏目：" + "、".join(CATEGORIES))
        result["categories"] = list(dict.fromkeys(items))
    for key in ("tags", "industries"):
        if key not in data:
            continue
        items = data[key]
        if not isinstance(items, list) or len(items) > TAG_LIMIT:
            raise ValueError(f"{key} 必须是数组，最多 {TAG_LIMIT} 个标签")
        unique = {}
        for item in items:
            tag = clean_tag(item)
            unique.setdefault(tag.casefold(), tag)
        result[key] = list(unique.values())
    return result


def note_catalog(note):
    """以笔记本身为单位，不按依赖深度推断投资认知，不从其他版本借用标签。"""
    title = " ".join(filter(None, (note.get("title"), note.get("topic"))))
    categories = note.get("categories")
    if categories is None:
        categories = [name for name, hints in CATEGORY_HINTS.items() if any(key in title for key in hints)]
    level = note.get("level")
    if not level:
        research = note.get("judgment_sources") or any(
            c.get("kind") == "interpretation" or c.get("notes") for c in note.get("claims", []))
        level = "L2" if research else "L1"
    tags = note.get("tags")
    if tags is None:
        tags = [word for word in TITLE_TOPICS if word in title][:TAG_LIMIT]
    return {"level": level, "categories": categories or ["未分类"], "tags": tags}


def catalog_filters(params):
    """标签筛选限于查询。精确回读沿用原来的编号、版本、期间和权限。"""
    filters = {k: params[k] for k in ("category", "level", "tag", "industry") if k in params}
    if not filters:
        return {}
    if ("query" not in params and params.get("mode") not in ("index", "catalog")) or "id" in params or "correction_pair" in params:
        raise ValueError("筛选仅用于 catalog 或 index，精读请删除目录筛选字段。")
    if "category" in filters and filters["category"] not in (*CATEGORIES, "未分类"):
        raise ValueError("category 请使用目录中的栏目名")
    if "level" in filters:
        catalog_fields({"level": filters["level"]})
    for field in ("tag", "industry"):
        if field in filters:
            filters[field] = clean_tag(filters[field])
    return filters


def matches_catalog(note, filters):
    """多条件取交集，只处理已经过标的和时间过滤的版本。"""
    info = note_catalog(note)
    return (("level" not in filters or filters["level"] == info["level"])
            and ("category" not in filters or filters["category"] in info["categories"])
            and ("industry" not in filters or any(
                word.casefold() == filters["industry"].casefold() for word in note.get("industries", [])))
            and ("tag" not in filters or any(t.casefold() == filters["tag"].casefold() for t in info["tags"])))


def note_summary(note, limit=100):
    """摘要复用已有的概括或发现。截断留标记，已被更正的判断不再当作摘要。"""
    if note.get("wiki_state") == "review":
        return "依据已变化，待复核。"
    text = " ".join((note.get("description") or note.get("finding") or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# 栏目和主题可以多选，行业只用显式标注。旧笔记的普通标签仍可按 tag 找回。
GROUPS = ("category", "industry", "stock", "tag", "level")


def catalog_groups(notes, group_by):
    """只统计已经获准查阅的版本。每组一条下钻条件，不包含笔记内容或来源。"""
    if group_by not in GROUPS:
        raise ValueError("group_by 请选择 " + "、".join(GROUPS))
    buckets = {}
    missing = multiple = 0
    for note in notes:
        info = note_catalog(note)
        labels = {"category": info["categories"], "industry": note.get("industries", []),
                  "tag": info["tags"], "level": [info["level"]],
                  "stock": [note["symbol"]] if note.get("symbol") else []}[group_by]
        # 单篇同一标签只计一次，跨行业的笔记也只在总数中计一次。
        distinct = {label.casefold(): label for label in labels}
        missing += int(not distinct)
        multiple += int(len(distinct) > 1)
        for label in distinct.values():
            if group_by == "stock":
                name, params = note["stock"] or label, {"stocks": [stock_code(label)]}
            else:
                name, params = label, {group_by: label}
            row = buckets.setdefault(label.casefold(), {"名称": name, "条数": 0, "筛选": params})
            row["条数"] += 1
    rows = sorted(buckets.values(), key=lambda row: (-row["条数"], row["名称"]))
    if group_by == "industry":
        counts = {"行业种类数": len(rows), "已标注行业的笔记数": len(notes) - missing,
                  "未标注行业的笔记数": missing, "属于多个行业的笔记数": multiple}
    else:
        counts = {"分组数量": len(rows), "未标注此维度": missing, "属于多个分组的笔记数": multiple}
    return rows, counts


def wiki_page(items, params, limit):
    """将续页位置绑定到筛选条件及其实际结果。修订或切换范围后要求重查，游标不授予权限。"""
    size = params.get("limit", limit)
    if type(size) is not int or not 1 <= size <= 10:
        raise ValueError("limit 须为 1 至 10 的整数")
    scope = {k: v for k, v in params.items() if k not in ("cursor", "limit")}
    token = hashlib.sha256(json.dumps([scope, items], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    start = 0
    if "cursor" in params:
        cursor = params["cursor"]
        match = isinstance(cursor, str) and re.fullmatch(r"([0-9a-f]{16}):([1-9][0-9]{0,8})", cursor)
        if not match or match[1] != token or int(match[2]) >= len(items):
            raise ValueError("cursor 与当前范围或目录版本不符，请去掉 cursor 从第一页重查。")
        start = int(match[2])
    end = start + size
    more = {"下一页": {**params, "cursor": f"{token}:{end}"}} if end < len(items) else {}
    return items[start:end], more
