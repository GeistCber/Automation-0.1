"""The executor profile owns both the transport and its receipt validation."""

from contextlib import closing

from kernel.memory import Memory
from kernel.transfer import checkpoint
from kernel03.graph import digest, require


ACP_PACKAGES = {"codex.review": "antigravity.review", "text.verify": "antigravity.verify"}


def handoff_from_copy(home, base):
    with closing(Memory(home / "checkpoint-02.sqlite3", readonly=True)) as memory:
        view, expected = checkpoint(memory)
    old = base["legacy"]
    require(
        expected["next_batch"] == base["batch"]["id"]
        and expected["instance"] == old["state"]["instance_id"]
        and expected["revision"] == old["state"]["revision"]
        and expected["previous_executor"] == "codex-app-server"
        and expected["last_effect"] == old["receipts"][-1]["effect_id"],
        "交接基线不匹配",
    )
    return {"view": view, "expected": expected}


def check_ack(handoff, ack):
    require(
        type(ack) is dict and type(ack.get("revision")) is int and ack == handoff["expected"],
        "反重力未正确识别暂停点，禁止下发核校",
    )


def check_session(binding):
    require(
        binding["adapter"] == "antigravity-acp"
        and binding["transport"] == "acp-stdio"
        and binding["thread"]
        and binding["version"]
        and binding["server_pid"] > 0
        and binding["model"].startswith("gemini-"),
        "反重力会话绑定不符",
    )


def check_evidence(handoff, evidence):
    binding, receipt, transport = evidence["binding"], evidence["handoff"], evidence["transport"]
    check_session(binding)
    check_ack(handoff, receipt["ack"])
    prefix = binding["thread"] + "/rpc-"
    # In this new isolated session initialize and session/new are calls 1 and 2.
    require(
        receipt["view_digest"] == digest(handoff["view"])
        and receipt["request"] == prefix + "3"
        and transport["turn"] == prefix + "4"
        and transport["status"] == "completed"
        and transport["observed"]
        == ["session/update:agent_message_chunk", "session/prompt:end_turn"],
        "反重力交接与核校回执不符",
    )
