"""真实 SDK 对接本机脚本服务。验证工具回执能到达下一条请求，不评判模型的自主选择。"""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finance_agent.agent.task_session import run_task_turn


LIST = "mcp__advisor__list_advisor_tasks"
UPDATE = "mcp__advisor__update_advisor_task"
CALLS = [
    (LIST, {}),
    (UPDATE, {"operation": "complete", "task_id": "other:9"}),
    (UPDATE, {"operation": "complete", "task_id": "seed:1"}),
    (UPDATE, {"operation": "complete", "task_id": "seed:1"}),
    (UPDATE, None),  # 发送损坏的 JSON，核对 SDK 在进入工具前的拒绝。
]
ANSWER = "读公告已完成。"


def scripted_response(step, model):
    """按请求次序下发一条工具指令或结束文字，不向脚本以外的地址转发请求。"""
    if step <= len(CALLS):
        name, params = CALLS[step - 1]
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
            response = scripted_response(len(self.server.inputs), body["model"])
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class TaskLoopTest(unittest.TestCase):
    def test_failure_and_recovery_in_one_turn(self):
        task = dict(session="seed:1", number=1, origin_session="seed", title="读公告",
                    kind="general", status="pending")
        # 测试进程不将实际供应商配置或自定义请求头交给 SDK 子进程。
        keep = {"SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}
        clean = {k: v for k, v in os.environ.items() if k.upper() in keep}
        with (TemporaryDirectory() as temp, patch.dict(os.environ, dict(clean, HOME=temp, USERPROFILE=temp), clear=True),
              ThreadingHTTPServer(("127.0.0.1", 0), LocalMessages) as server):
            server.inputs = []
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                text, tasks, events = asyncio.run(run_task_turn(
                    "把读公告这件事标为完成。", [task], session="finish", work_dir=Path(temp),
                    model="local-test", env={
                        "ANTHROPIC_BASE_URL": f"http://{server.server_address[0]}:{server.server_port}",
                        "ANTHROPIC_AUTH_TOKEN": uuid4().hex, "ANTHROPIC_API_KEY": uuid4().hex,
                        "DISABLE_TELEMETRY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                        "NO_PROXY": server.server_address[0], "no_proxy": server.server_address[0],
                    }))
            finally:
                server.shutdown()
                worker.join()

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
        self.assertEqual(text, ANSWER)
        self.assertEqual(tasks, [{**task, "status": "completed", "last_session": "finish"}])

        self.assertEqual(task["status"], "pending")
        calls = [e["payload"] for e in events if e["kind"] == "advisor_tool"]
        self.assertEqual([e["tool_use_id"] for e in calls], [f"call_{i}" for i in range(1, 5)])
        self.assertEqual([e["ok"] for e in calls], [True, False, True, False])

        denied = [e["payload"] for e in events if e["kind"] == "advisor_sdk_tool_denied"]
        self.assertEqual([(e["tool_use_id"], e["origin"]) for e in denied], [("call_5", "sdk")])
        self.assertNotIn("code", denied[0])
        self.assertNotIn("{broken", str(events))
