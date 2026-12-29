"""Stdio MCP facade. The host binds the handler to one session outside the protocol."""

import json
import sys
from copy import deepcopy

from adapters.intake import ANSWER_SCHEMA
from jobs.registry import JOBS
from jobs.schema import TEXT, obj


VERSIONS = ("2025-11-25", "2025-06-18")


def _tools(jobs):
    """Offer registered contracts in order. The bound job still validates every candidate."""
    tools = {
        "status": ("查看事件状态，不领取任务。", obj({"event": TEXT})),
        "claim": ("领取指定事件并读取交接记忆。", obj({"event": TEXT})),
    }
    lease = {"event": TEXT, "token": TEXT}
    descriptions, progress = [], []
    for job in jobs.values():
        if job.progress:
            description, fields = job.progress
            if lease.keys() & fields.keys():
                raise ValueError("业务进度不可覆盖领取字段")
            schema = obj({**lease, **fields})
            if schema not in progress:
                descriptions.append(description)
                progress.append(schema)
    if progress:
        tools["progress"] = (
            "\n".join(descriptions),
            progress[0] if len(progress) == 1 else {"anyOf": progress},
        )
    tools["stop"] = ("收到原窗明确停止指令时撤销本次领取，不提交候选。", obj(lease))
    tools["confirm"] = (
        "复述交接记忆，通过核对后取得工作单。",
        obj({**lease, "ack": ANSWER_SCHEMA}),
    )
    answers = [job.submit for job in jobs.values()]
    tools["submit"] = (
        "提交符合当前业务的候选，等待本地验收。",
        obj({**lease, "answer": {"anyOf": answers}}),
    )
    return tools


TOOLS = _tools(JOBS)


def _matches(value, schema):
    """The bound adapter performs the final business-specific validation."""
    if "anyOf" in schema:
        return any(_matches(value, option) for option in schema["anyOf"])
    kind = schema["type"]
    if kind == "object":
        fields = schema["properties"]
        return (
            type(value) is dict
            and value.keys() == fields.keys()
            and all(_matches(value[k], spec) for k, spec in fields.items())
        )
    if kind == "array":
        return type(value) is list and all(_matches(item, schema["items"]) for item in value)
    if kind == "integer":
        return type(value) is int
    return (
        kind == "string"
        and type(value) is str
        and len(value) >= schema.get("minLength", 0)
        and ("enum" not in schema or value in schema["enum"])
    )


def call(handler, name, arguments):
    """One-shot CLI entry. The same input contract applies without a stdio session."""
    if type(name) is not str or name not in TOOLS or not _matches(arguments, TOOLS[name][1]):
        raise ValueError("工具名称或参数不符合约定")
    result = handler(name, arguments)
    if type(result) is not dict:
        raise TypeError("工具必须返回对象")
    return result


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def dispatch(handler, msg):
    """Handle a single RPC. Notifications never dispatch tools or return a response."""
    if type(msg) is not dict or msg.get("jsonrpc") != "2.0" or type(msg.get("method")) is not str:
        return _error(None, -32600, "Invalid Request")
    if "id" not in msg:
        return None
    rid, method, params = msg["id"], msg["method"], msg.get("params", {})
    if type(rid) not in (int, str):
        return _error(None, -32600, "Invalid Request")
    if type(params) is not dict:
        return _error(rid, -32602, "Invalid params")
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "automation-pull", "version": "0.5.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {"name": name, "description": desc, "inputSchema": deepcopy(schema)}
                for name, (desc, schema) in TOOLS.items()
            ]
        }
    elif method == "tools/call":
        name = params.get("name")
        if (
            type(name) is not str
            or name not in TOOLS
            or set(params) - {"name", "arguments", "_meta"}
        ):
            return _error(rid, -32602, "Invalid tool or parameters")
        try:
            data = call(handler, name, params.get("arguments"))
            text = json.dumps(data, ensure_ascii=False, allow_nan=False)
            result = {"content": [{"type": "text", "text": text}], "structuredContent": data}
        except Exception:
            # Local errors can contain a path, credential or raw prompt.
            result = {
                "isError": True,
                "content": [
                    {"type": "text", "text": "调用未确认。请核对参数和事件状态，勿重复派发。"}
                ],
            }
    else:
        return _error(rid, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("重复字段")
    return record


def serve(handler):
    """One stdio session. Read JSON Lines until EOF. There is no background poller."""
    initialized = ready = False
    for line in getattr(sys.stdin, "buffer", sys.stdin):
        try:
            msg = json.loads(line, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            reply = _error(None, -32700, "Parse error")
        else:
            valid = type(msg) is dict and msg.get("jsonrpc") == "2.0"
            method = msg.get("method") if valid else None
            if method == "notifications/initialized" and "id" not in msg:
                ready = initialized
                continue
            if (
                method in ("tools/list", "tools/call")
                and not ready
                and type(msg.get("id")) in (str, int)
            ):
                reply = _error(msg["id"], -32600, "Initialize first")
            else:
                reply = dispatch(handler, msg)
                if method == "initialize" and reply and "result" in reply:
                    initialized, ready = True, False
        if reply is not None:
            print(json.dumps(reply, ensure_ascii=True, allow_nan=False), flush=True)
