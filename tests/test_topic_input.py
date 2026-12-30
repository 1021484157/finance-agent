"""用模拟研究需求核对主聊天与研究员共享的公开问题契约。"""

import unittest

from pydantic import ValidationError

from finance_agent.agent.deep_research.jobs import PublicTopic, PublicTopicInput
from finance_agent.agent.tools.schema import advisor_tool_schema


class TopicInputTests(unittest.TestCase):
    def setUp(self):
        self.args = dict(stock="模拟股份", public_question="为判断回款质量，请核对半年报经营现金流与应收账款。",
                         period="2025 年上半年", published_through="2025-08-31",
                         required_sources=["filings"], deliverables=["经营现金流净额", "应收账款"])

    def test_one_visible_question(self):
        schema = advisor_tool_schema(PublicTopicInput)
        self.assertIn("public_question", schema["required"])
        self.assertNotIn("purpose", schema["properties"])
        self.assertNotIn("purpose", schema["required"])
        self.assertFalse(schema["additionalProperties"])
        draft = PublicTopicInput.model_validate(self.args)
        request = PublicTopic(**draft.model_dump(), symbol="sh.600000").model_dump(mode="json")
        self.assertEqual(request["public_question"], self.args["public_question"])
        self.assertNotIn("purpose", request)

    def test_research_fields_preserve_the_submitted_scope(self):
        """是否核对官方披露日由具名字段指定，正文提到日期不改变证据类型。"""
        for text in ("核对半年报的披露日期", "请查一下半年报是什么时候披露的", "核对正文落款日期"):
            with self.subTest(text=text):
                draft = PublicTopicInput(**{**self.args, "deliverables": [text]})
                self.assertEqual(draft.deliverables, [text])
                self.assertEqual(draft.publication_dates_for, [])
        dates = {**self.args, "deliverables": [], "publication_dates_for": ["半年报"]}
        self.assertEqual(PublicTopicInput(**dates).publication_dates_for, ["半年报"])
        for fields in ({"publication_dates_for": []}, {"publication_dates_for": ["半年报", "半年报 "]},
                       {"published_through": "9999-12-31"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                PublicTopicInput(**{**dates, **fields})

    def test_reject_hidden_field_and_invalid_question(self):
        for fields in ({"purpose": "额外用途"}, {"public_question": "  "}, {"public_question": "字" * 601}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                PublicTopicInput.model_validate({**self.args, **fields})
