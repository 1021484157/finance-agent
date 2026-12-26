"""文档阅读限制、文本定位和原文回执。只登记实际返回的片段，不处理来源审批。"""
import hashlib
import json
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DocumentSettings(BaseModel):
    """同一原件共享扫描与阅读额度。调用方按需提供查询别名。"""
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True, allow_inf_nan=False)

    max_index_pages: int = Field(default=600, ge=1, le=1500)
    max_index_chars: int = Field(default=1_500_000, ge=1000, le=5_000_000)
    index_timeout_seconds: int = Field(default=30, gt=0)
    search_max_results: int = Field(default=8, ge=1, le=12)
    search_query_aliases: dict[str, list[str]] = Field(default_factory=dict, max_length=20)
    read_pages_per_call: int = Field(default=2, ge=1, le=2)
    read_chunk_chars: int = Field(default=1800, ge=200, le=1800)
    max_read_pages_per_document: int = Field(default=16, ge=1, le=60)

    @field_validator('search_query_aliases')
    @classmethod
    def bounded_search_aliases(cls, value):
        """校验定向搜索同义词的数量和长度，保持查询有界。"""
        if any(not key.strip() or len(key) > 200 or not 1 <= len(aliases) <= 8
               or any(not alias.strip() or len(alias) > 200 for alias in aliases)
               for key, aliases in value.items()):
            raise ValueError('检索别名须为非空短词；每个词最多8个别名，每词最多200字符')
        return value


class DocumentPageLimit(ValueError):
    def __init__(self, limit, already_read):
        super().__init__('Per-document unique-page limit reached')
        self.limit, self.already_read = limit, sorted(already_read)


class DocumentReadError(ValueError):
    """读页参数的安全诊断，只携带字段边界，不回显文档内容或任意异常文本。"""
    def __init__(self, path, expected, **bounds):
        """保存模型能直接执行的修正范围；失败请求不产生阅读收据。"""
        super().__init__('Invalid document read parameters')
        self.errors = [{'path': path, 'type': 'out_of_range', 'expected': expected, **bounds}]


def compact(text):
    return re.sub(r'\s+', '', text)


class ReadReceipts(dict):
    """按版本、页码、原文和轮次复用回执；同一片段重读不产生第二份记录。"""

    def issue(self, record, page, offset, text, research_round, source):
        """仅保存返回的部分，续读位置相对当前页的原始文本。"""
        identity = [record.raw_hash, page, offset, text, research_round]
        identifier = 'read:' + hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:24]
        value = {'read_receipt_id': identifier, 'document_id': record.payload['document_id'],
                 'page': page, 'offset': offset, 'text': text, 'research_round': research_round,
                 'next_offset': offset + len(text) if offset + len(text) < len(source['text']) else None,
                 'page_text_truncated': source['truncated'], 'raw_hash': record.raw_hash}
        self[identifier] = value
        return {**value, 'page_characters': len(source['text'])}

    def checked(self, identifier, record, research_round):
        """校验读取收据属于本次指定文档及轮次，不能继承旧声明。"""
        receipt = self.get(identifier)
        if (not receipt or receipt['raw_hash'] != record.raw_hash
                or receipt['document_id'] != record.payload['document_id']
                or receipt['research_round'] != research_round):
            raise ValueError('A real read receipt from this document and collection round is required')
        return receipt
