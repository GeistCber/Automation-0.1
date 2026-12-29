"""Isolated Antigravity ACP v1 without desktop, filesystem, terminal or scheduling access."""

import json
import queue
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .intake import QUESTION


class AcpError(RuntimeError):
    def __init__(self, message, code="acp_failure"):
        super().__init__(message)
        self.code = code


def classify(message):
    text = message.lower()
    if any(
        x in text for x in ("quota", "resource_exhausted", "usage limit", "credit balance", "额度")
    ):
        return "quota"
    if any(x in text for x in ("rate limit", "429", "too many requests")):
        return "rate_limit"
    if any(x in text for x in ("authentication required", "unauthenticated", "sign in")):
        return "authentication"
    return "acp_failure"


def parse_answer(text):
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        value = json.loads(stripped)
    except ValueError:
        code = classify(text)
        if code == "quota":
            raise AcpError("反重力报告额度不足，本次没有取得可核对的结果", code) from None
        raise AcpError(f"反重力未返回可核对的 JSON ({code})", code) from None
    if type(value) is not dict:
        raise AcpError("反重力返回值必须为单个对象")
    return value


class Antigravity:
    name = "antigravity-acp"

    def __init__(self, exe):
        self.exe = str(Path(exe).resolve(strict=True))
        self.inbox = queue.Queue()
        self.seq = 0
        self.thread_id = None

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="automation-acp-")
        try:
            self.proc = subprocess.Popen(
                [
                    self.exe,
                    "acp",
                    "--include-default-customizations=false",
                    "--disable-telemetry",
                    "--sandbox",
                ],
                cwd=self.tmp.name,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.worker = threading.Thread(target=self._read, daemon=True)
            self.worker.start()
            info = self.call(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "automation-kernel", "version": "0.1"},
                },
            )
            if (
                info["protocolVersion"] != 1
                or not info["agentCapabilities"]["promptCapabilities"].get("embeddedContext")
                or "antigravity" not in info["agentInfo"]["name"].lower()
            ):
                raise AcpError("需要支持嵌入式上下文的反重力 ACP v1")
            self.version = info["agentInfo"]["version"]
            session = self.call("session/new", {"cwd": self.tmp.name, "mcpServers": []})
            self.thread_id = session["sessionId"]
            self.model = (session.get("models") or {}).get("currentModelId")
            if not self.thread_id:
                raise AcpError("没有得到会话编号")
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        if hasattr(self, "proc"):
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.worker.join(timeout=2)
            self.proc.stdout.close()
        self.tmp.cleanup()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.inbox.put(json.loads(line))
        finally:
            self.inbox.put(None)

    def send(self, data):
        self.proc.stdin.write(
            (json.dumps({"jsonrpc": "2.0", **data}, ensure_ascii=False) + "\n").encode()
        )
        self.proc.stdin.flush()

    def call(self, method, params, started=None):
        self.seq += 1
        self.send({"id": self.seq, "method": method, "params": params})
        if started:
            started(self.request_id())
        end = time.monotonic() + (180 if method == "session/prompt" else 75)
        parts = []
        while True:
            try:
                msg = self.inbox.get(timeout=max(0, end - time.monotonic()))
            except queue.Empty:
                raise AcpError(f"{method} 等待超时", "timeout") from None
            if msg is None:
                raise AcpError("反重力 ACP 通道关闭")
            if "method" in msg:
                if "id" in msg:
                    if msg["method"] == "session/request_permission":
                        self.send(
                            {"id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}}
                        )
                    else:
                        self.send(
                            {
                                "id": msg["id"],
                                "error": {"code": -32601, "message": "No client tools"},
                            }
                        )
                    raise AcpError("只读接手拒绝额外请求")
                if msg["method"] != "session/update":
                    continue
                p = msg["params"]
                if p.get("sessionId") != self.thread_id:
                    continue
                u = p["update"]
                if u.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                    raise AcpError("本轮不允许工具调用")
                if (
                    u.get("sessionUpdate") == "agent_message_chunk"
                    and u["content"]["type"] == "text"
                ):
                    parts.append(u["content"]["text"])
                continue
            if msg.get("id") != self.seq:
                continue
            if "error" in msg:
                err = msg["error"]
                category = classify(json.dumps(err, ensure_ascii=False))
                message = re.sub(
                    r"https?://\S+|\b\S+@\S+|\b[\w=-]{36,}", "[hidden]", str(err.get("message"))
                )
                raise AcpError(
                    f"{method} RPC {err.get('code')} ({category}) {message[:230]}", category
                )
            response = msg["result"]
            if method != "session/prompt":
                return response
            if response.get("stopReason") != "end_turn":
                raise AcpError(f"未完成的反重力轮次 {response.get('stopReason')}")
            return parse_answer("".join(parts))

    def request_id(self):
        # ACP correlates the final response by JSON-RPC id within the session.
        return f"{self.thread_id}/rpc-{self.seq}"

    def bind(self):
        return dict(
            thread=self.thread_id,
            server_pid=self.proc.pid,
            model=self.model,
            transport="acp-stdio",
            adapter=self.name,
            version=self.version,
        )

    def quota(self):
        from .antigravity_quota import read_usage

        if not (self.model or "").startswith("gemini-"):
            return None
        return read_usage(self.exe)["remaining"]

    def read_memory(self, view):
        body = {
            "type": "resource",
            "resource": {
                "uri": "automation://memory/checkpoint.json",
                "mimeType": "application/json",
                "text": json.dumps(view, ensure_ascii=False),
            },
        }
        return self.call(
            "session/prompt",
            {"sessionId": self.thread_id, "prompt": [{"type": "text", "text": QUESTION}, body]},
        )

    def execute(self, request, started):
        text = (
            "刚才核对的任务已被操作者显式恢复。只处理本次指定范围。不要调用任何工具。\n"
            + request["prompt"]
            + "\n输出的 JSON 必须满足以下 Schema\n"
            + json.dumps(request["schema"], ensure_ascii=False)
        )
        answer = self.call(
            "session/prompt",
            {"sessionId": self.thread_id, "prompt": [{"type": "text", "text": text}]},
            started,
        )
        return answer, {
            "turn": self.request_id(),
            "status": "completed",
            "observed": ["session/update:agent_message_chunk", "session/prompt:end_turn"],
        }
