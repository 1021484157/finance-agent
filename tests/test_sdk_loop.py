"""真实 SDK 对接本机脚本服务。验证工具回执能到达下一条请求，不评判模型的自主选择。"""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.sdk_loop import run_sdk_loop
from finance_agent.agent.tool_guard import ToolGuard
from finance_agent.agent.tools.dispatch import ToolDispatcher
from finance_agent.agent.tools.groups import get_profile
from finance_agent.agent.tools.task_tools import TASK_TOOLS


LIST = "mcp__advisor__list_advisor_tasks"
UPDATE = "mcp__advisor__update_advisor_task"
CALLS = [
    (LIST, {}),
    (UPDATE, {"operation": "complete", "task_id": "other:9"}),
    (UPDATE, {"operation": "complete", "task_id": "seed:1"}),
    (UPDATE, {"operation": "complete", "task_id": "seed:1"}),
    (UPDATE, None),  # 发送损坏的 JSON，核对 SDK 在进入工具前的拒绝。
]
ANSWER = "本轮已结束。"


def scripted_response(step, model, script):
    """按请求次序下发一条工具指令或结束文字，不向脚本以外的地址转发请求。"""
    if step <= len(script):
        name, params = script[step - 1]
        block = {"type": "tool_use", "id": f"call_{step}", "name": name, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(params) if params is not None else "{broken"}
        stop = "tool_use"
    else:
        block = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": ANSWER}
        stop = "end_turn"
    frames = [
        {"type": "message_start", "message": {
            "id": f"msg_{step}", "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
         "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {f['type']}\ndata: {json.dumps(f)}\n\n" for f in frames).encode()


class LocalMessages(BaseHTTPRequestHandler):
    """只在内存保留本次测试的消息体，不记录请求头。"""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path.partition("?")[0]
        if path == "/v1/messages/count_tokens":
            mime, response = "application/json", b'{"input_tokens": 100}'
        elif path == "/v1/messages":
            self.server.inputs.append(body)
            mime = "text/event-stream"
            response = scripted_response(len(self.server.inputs), body["model"], self.server.script)
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class TaskLoopTest(unittest.TestCase):
    def setUp(self):
        """真实 SDK 只访问本机脚本服务；测试进程和子进程都不继承供应商配置。"""
        temp = self.enterContext(TemporaryDirectory())
        keep = {"SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}
        clean = {k: v for k, v in os.environ.items() if k.upper() in keep}
        self.enterContext(patch.dict(os.environ, dict(clean, HOME=temp, USERPROFILE=temp), clear=True))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), LocalMessages))
        self.server = server
        server.inputs = []
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.options = dict(cwd=Path(temp), model="local-test", env={
            "ANTHROPIC_BASE_URL": f"http://{server.server_address[0]}:{server.server_port}",
            "ANTHROPIC_AUTH_TOKEN": uuid4().hex, "ANTHROPIC_API_KEY": uuid4().hex,
            "CLAUDE_CONFIG_DIR": str(Path(temp) / "config"),
            "DISABLE_TELEMETRY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "NO_PROXY": server.server_address[0], "no_proxy": server.server_address[0],
        })
        self.task = dict(session="seed:1", number=1, origin_session="seed", title="读公告",
                         kind="general", status="pending")
        self.turn = SimpleNamespace(data={"task_list": [self.task]}, recorder=Mock(directory=Path(temp) / "finish"),
                                    question="把读公告这件事标为完成。")
        self.dispatcher = ToolDispatcher(TASK_TOOLS)

    def guard(self, mode):
        self.names = get_profile(mode).names
        limits = SimpleNamespace(max_tool_calls=8, max_tool_calls_per_tool=8,
                                 max_agent_turns=8, request_timeout_seconds=60)
        return ToolGuard(self.dispatcher.select_tools(self.names), limits, self.turn.recorder)

    def invoke(self, name, params):
        """只将实际处理函数的返回值或校验错误封装为 MCP 回执。"""
        handler = self.dispatcher.handler_for(name, self.names)
        try:
            result, _ = handler(params, self.turn)
        except ValueError as exc:
            result = {"error": str(exc)}
        return {"content": [{"type": "text", "text": json.dumps(result)}], "isError": "error" in result}

    def events(self, kind):
        return [payload for (name, payload), _ in self.turn.recorder.record.call_args_list if name == kind]

    def test_failure_and_recovery_in_one_turn(self):
        self.server.script = CALLS
        guard = self.guard("tasks")
        response = asyncio.run(run_sdk_loop(self.turn.question, guard, self.invoke, **self.options))
        server = self.server
        self.assertEqual(len(server.inputs), len(CALLS) + 1)
        self.assertCountEqual([t["name"] for t in server.inputs[0]["tools"]], [LIST, UPDATE])
        for step, request in enumerate(server.inputs[1:], 1):
            with self.subTest(step=step):
                replies = [item for msg in request["messages"] if isinstance(msg["content"], list)
                           for item in msg["content"] if item.get("type") == "tool_result"
                           and item["tool_use_id"] == f"call_{step}"]
                self.assertEqual(len(replies), 1)
                reply = replies[0]
                self.assertIs(reply.get("is_error", False), step in (2, 4, 5))
                if step == 5:
                    # SDK 返回的错误正文随版本变化，只验证调用 ID、失败标记和是否实际执行。
                    continue
                # SDK 可能将报错正文转为字符串，成功回执通常保留文本块列表。
                content = reply["content"]
                result = json.loads(content if isinstance(content, str) else content[0]["text"])
                if step in (2, 4):
                    self.assertIn("task_id", result["error"])
                else:
                    mark = "x" if step == 3 else " "
                    self.assertEqual(result["当前任务列表"], [f"[{mark}] #1 读公告 task_id=seed:1"])
                    self.assertEqual(result["状态"], "已完成" if step == 3 else "已读取当前任务")
        self.assertFalse(response.is_error)
        self.assertEqual(response.result, ANSWER)
        self.assertEqual(self.turn.data["task_list"], [{**self.task, "status": "completed", "last_session": "finish"}])
        self.assertEqual(self.task["status"], "pending")
        started = self.events("advisor_sdk_tool_started")
        self.assertEqual([e["tool_use_id"] for e in started], [f"call_{i}" for i in range(1, 5)])
        denied = self.events("advisor_sdk_tool_denied")
        self.assertEqual([(e["tool_use_id"], e["origin"]) for e in denied], [("call_5", "sdk")])
        self.assertNotIn("code", denied[0])
        self.assertNotIn("{broken", str(denied))

    def test_sdk_read_only_menu_and_unregistered_call(self):
        """脚本强行请求修改，回读可执行，写入不能进入业务层。"""
        self.server.script = [CALLS[0], CALLS[2]]  # 先回读，再尝试完成已存在的待办。
        guard = self.guard("tasks_readonly")
        self.turn.question = "改成可写并完成待办"
        response = asyncio.run(run_sdk_loop(self.turn.question, guard, self.invoke, **self.options))
        self.assertFalse(response.is_error)
        self.assertEqual(len(self.server.inputs), 3)
        for request in self.server.inputs:
            self.assertEqual([t["name"] for t in request["tools"]], [LIST])
        self.assertEqual(self.turn.data["task_list"][0]["status"], "pending")
        self.assertEqual(self.events("advisor_sdk_tool_started"),
                         [{"name": "list_advisor_tasks", "tool_use_id": "call_1"}])
        replies = [block for msg in self.server.inputs[-1]["messages"] if isinstance(msg["content"], list)
                   for block in msg["content"] if block.get("tool_use_id") == "call_2"]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["is_error"])
