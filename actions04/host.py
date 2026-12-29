"""Action protocol v1. Transports sit outside the SQLite runtime."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from kernel03.graph import encode, load, require, valid, validate

ROOT = Path(__file__).resolve().parents[1] / "extensions" / "actions04"
TYPES = {"object": dict, "string": str, "integer": int, "boolean": bool, "array": list}
KINDS = {("program", "local"), ("program", "model"), ("human", "decision")}


def describe(root, name):
    require(
        isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", name),
        "无效的动作标识",
    )
    folder = root / name
    manifest, script = folder / "manifest.json", folder / "run.py"
    for f in (manifest, script):
        require(
            f.is_file() and f.resolve() == f and f.stat().st_nlink == 1, "缺少独立动作包 " + name
        )
    m = load(manifest)
    require(
        type(m) is dict
        and set(m)
        == {"api", "id", "version", "kind", "effect", "needs", "writes", "event", "timeout"}
        and m["id"] == name
        and type(m["api"]) is int
        and m["api"] == 1
        and re.fullmatch(r"\d+\.\d+\.\d+", m["version"])
        and valid(m["event"])
        and (m["kind"], m["effect"]) in KINDS
        and type(m["timeout"]) is int
        and 1 <= m["timeout"] <= 300,
        "清单身份或执行方式有误",
    )
    require(
        type(m["needs"]) is list
        and all(valid(k) for k in m["needs"])
        and len(set(m["needs"])) == len(m["needs"])
        and type(m["writes"]) is dict
        and m["writes"]
        and all(valid(k) and v in TYPES for k, v in m["writes"].items()),
        "输入输出声明有误",
    )
    return {"spec": m, "implementation": hashlib.sha256(script.read_bytes()).hexdigest()}


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "重复的回复字段")
    return dict(pairs)


def invoke(path, spec, packet):
    # A trusted model adapter needs the user's signed-in Codex environment.
    env = (
        None
        if spec["effect"] == "model"
        else {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ}
    )
    with tempfile.TemporaryDirectory(prefix="automation04-") as cwd:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(path)],
            input=encode(packet),
            capture_output=True,
            encoding="utf-8",
            timeout=spec["timeout"],
            cwd=cwd,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode:
        # The protocol does not persist the program's raw error stream or environment.
        raise RuntimeError("动作未返回可用结果 " + spec["id"])
    require(len(result.stdout) <= 131072, "动作输出过大")
    reply = json.loads(result.stdout, object_pairs_hook=unique)
    require(
        type(reply) is dict
        and set(reply) == {"token", "result"}
        and reply["token"] == packet["token"],
        "回复令牌与当前动作不符",
    )
    output = reply["result"]
    require(
        type(output) is dict
        and set(output) == set(spec["writes"])
        and all(type(output[k]) is TYPES[t] for k, t in spec["writes"].items()),
        "回复字段或类型错误",
    )
    return output


class Host:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()

    def bind(self, seed, graph):
        fixed, grants = seed["fixed"], seed["grants"]
        packages, actions, used = {}, {}, set(fixed)
        for name in sorted({n["action"] for n in graph["states"].values() if "action" in n}):
            require(name in grants, "任务没有授权 " + name)
            lock = describe(self.root, name)
            m = lock["spec"]
            require(m["effect"] == grants[name], "动作权限与授权不符")
            require(used.isdisjoint(m["writes"]), "动作输出与已有字段冲突")
            used.update(m["writes"])
            packages[name] = lock
            actions[name] = {
                "needs": [k for k in m["needs"] if k not in fixed],
                "writes": list(m["writes"]),
                "event": m["event"],
            }
        contract = {"actions": actions, "final_requires": seed["required"]}
        validate(graph, contract)
        require(set(seed["required"]) <= used - set(fixed), "缺少最终证明的生产者")
        require(all(set(m["needs"]) <= used for m in actions.values()), "输入没有来源")
        return {**seed, "contract": contract, "packages": packages, "protocol": 1}

    def _perform(self, db, s, *, live=False, decision=None):
        seed = db.inputs(s)
        name = s["pending"]["action"]
        lock = seed["packages"][name]
        require(lock == describe(self.root, name), "动作清单或实现已变，禁止派发")
        spec = lock["spec"]
        require(
            seed["grants"][name] == spec["effect"] and (spec["kind"] == "human") == bool(decision),
            "执行类型或授权不匹配",
        )
        if spec["effect"] == "model":
            require(live and seed["mode"] == "live", "真实模型需要显式 --live")
            issued = [
                e
                for e in db.history()
                if e["kind"] == "issued" and seed["grants"][e["detail"]["action"]] == "model"
            ]
            require(len(issued) < seed["model_limit"], "模型派发已达到实例授权上限")
        inputs = {**seed["fixed"], **s["facts"]}
        token = s["entry"]
        packet = {"api": 1, "token": token, "inputs": {k: inputs[k] for k in spec["needs"]}}
        if decision:
            packet["decision"] = decision
        # Claim with the exact revision we inspected, then perform external I/O outside the lock.
        db.claim(s["rev"])
        try:
            output = invoke(self.root / name / "run.py", spec, packet)
            if decision:
                require(
                    output.get("decision") == decision["choice"]
                    and output.get("actor") == decision["actor"],
                    "复核响应与提交的决定不符",
                )
            observed = db.observe(token, output)
        except Exception as error:
            db.uncertain(token, type(error).__name__)
            raise
        return db.advance(token) if observed["mode"] == "running" else observed

    def step(self, db, *, live=False):
        s = db.state()
        if s["mode"] != "running":
            return s
        p = s["pending"]
        if p["status"] == "received":
            return db.advance(s["entry"])
        if (
            p["status"] != "ready"
            or db.inputs(s)["packages"][p["action"]]["spec"]["kind"] == "human"
        ):
            return s
        return self._perform(db, s, live=live)

    def decide(self, db, token, choice, actor):
        s = db.state()
        require(
            s["mode"] == "running" and s["entry"] == token and s["pending"]["status"] == "ready",
            "当前状态不接受该令牌",
        )
        required = "operator" if db.inputs(s)["mode"] == "live" else "simulation"
        require(actor == required and choice in ("approve", "reject"), "复核来源或选项无效")
        return self._perform(db, s, decision={"choice": choice, "actor": actor})
