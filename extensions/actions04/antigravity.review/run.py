"""One explicitly requested ACP action, with a read-only check before the work order."""
import json
import os
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from adapters.antigravity_acp import Antigravity
from jobs.handoff04 import check_ack, check_evidence, check_session
from kernel03.graph import digest, require


def run(packet):
    require(type(packet) is dict and set(packet) == {"api","token","inputs"}
            and type(packet["api"]) is int and packet["api"] == 1
            and isinstance(packet["token"], str) and packet["token"].strip()
            and type(packet["inputs"]) is dict and set(packet["inputs"]) == {"request","handoff"},
            "反重力动作信封无效")
    request, memory = packet["inputs"]["request"], packet["inputs"]["handoff"]
    require(type(request) is dict and set(request) == {"prompt","schema"}
            and isinstance(request["prompt"], str) and request["prompt"].strip()
            and request["schema"].get("type") == "object"
            and set(memory) == {"view","expected"} and type(memory["view"]) is dict
            and type(memory["expected"]) is dict, "交接或工作单无效")
    exe = os.environ.get("AUTOMATION_AGY") or shutil.which("agy")
    require(exe and Path(exe).is_absolute() and Path(exe).is_file(), "需要本机反重力 CLI")
    with Antigravity(exe) as host:
        binding = host.bind()
        check_session(binding)
        remaining = host.quota()
        require(type(remaining) in (float,int) and 0 < remaining <= 100, "额度不足或未知")
        # Only the view goes into the first prompt. No work order, expected
        # answers, prior review prose, paths, or other session identifiers.
        ack = host.read_memory(memory["view"])
        check_ack(memory, ack)
        first = host.request_id()
        require(first == binding["thread"] + "/rpc-3", "交接会话不符")
        started = []
        answer, transport = host.execute(request, started.append)
        require(type(answer) is dict and started == [transport["turn"]]
                and host.request_id() == transport["turn"], "核校请求不匹配")
        evidence = {"binding":binding, "transport":transport, "handoff":{
            "ack":ack, "request":first, "view_digest":digest(memory["view"])}}
        check_evidence(memory, evidence)
        return {"token":packet["token"], "result":{"answer":answer, "evidence":evidence}}


if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
    except Exception:
        # Never echo raw RPC messages, credentials, local paths or prompts.
        sys.exit("反重力动作未确认，请先核对记录，勿重复派发")
