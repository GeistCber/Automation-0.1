"""Run independent CLI processes on a dedicated project copy. No model or scheduled task."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from jobs.review03 import archive, safe_home
from kernel03.graph import digest, require
from kernel03.runtime import Runtime

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "automation03.py"
FLOWS = ROOT / "extensions" / "lifecycle"
NAMES = ["v1-base", "v2-insert", "v3-ocr", "v4-verdict"]
PATHS = [
    ["source", "quotes", "sequence", "done"],
    ["source", "quotes", "screen", "sequence", "done"],
    ["source", "quotes", "screen", "trace", "done"],
    ["source", "quotes", "screen", "done"],
]


def run(home, prefix):
    home = safe_home(home)
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", prefix), "名称不合法")
    files = [home / x for x in ("checkpoint-02.sqlite3", "evidence-02.sqlite3")]
    original = archive(files[0])
    code = [CLI, ROOT / "jobs" / "review03.py", *sorted((ROOT / "kernel03").glob("*.py"))]

    def fingerprint(paths):
        return [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]

    initial = fingerprint(files + code)

    def dbfile(suffix: str) -> Path:
        return home / f"automation03-{prefix}-{suffix}.sqlite3"

    require(
        not any(dbfile(x).exists() for x in ("1", "2", "3", "4", "switch")),
        "已有实测记录，请换 --prefix",
    )

    def invoke(suffix, command, *extra, reject=False):
        args = [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(CLI),
            command,
            "--home",
            str(home),
            "--name",
            prefix + "-" + suffix,
            *map(str, extra),
        ]
        p = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=45)
        if reject:
            require(p.returncode == 2, "预期操作被拒绝")
            return p.stderr.strip()
        require(p.returncode == 0, p.stderr.strip())
        return json.loads(p.stdout)

    def init(suffix, version):
        flow = FLOWS / (NAMES[version - 1] + ".json")
        s = invoke(suffix, "init", "--flow", flow)
        require(
            s["mode"] == "paused"
            and s["parent"]["receipts"] == 2
            and s["parent"]["events"] == 26
            and s["batch"] == "resp-4/D054/L11-12",
            "导入断点错误",
        )
        return invoke(suffix, "resume")

    def finish(suffix, s):
        for _ in range(8):
            if s["mode"] == "closed":
                break
            s = invoke(suffix, "step")
        require(s["mode"] == "closed", "未能到达终点")
        checked = invoke(suffix, "audit")
        require(checked["audit"]["proof"]["matched_quotes"] == 4, "引文不匹配")
        require(invoke(suffix, "step") == s, "已完成任务被重新领取")
        with closing(Runtime(dbfile(suffix), readonly=True)) as db:
            require(db.inputs(db.state())["legacy"] == original, "旧状态、事件或回执改变")
            history = db.history()
        active = [e for e in history if e["kind"] in ("initialized", "transition", "migrated")]
        commands = [e["detail"]["action"] for e in history if e["kind"] == "issued"]
        require(
            commands.count("read_report") == 1 and commands.count("check_quotes") == 1,
            "重复载入或重复核对",
        )
        proof = checked["audit"]
        require(proof["issued"] == proof["received"] == len(commands), "命令未闭合")
        path = [e["state"]["stage"] for e in active]
        return {
            "name": suffix,
            "path": path,
            "commands": commands,
            "events": proof["events"],
            "origin": proof["origin"]["hash"],
            "proof": digest(proof["proof"]),
            "locations": proof["locations"],
            "receipt": s["receipt"]["id"],
        }

    cases = []
    for i, expected in enumerate(PATHS, 1):
        case = finish(str(i), init(str(i), i))
        require(case["path"] == expected, "扩展路径不符")
        cases.append(case)
        print("v" + str(i), " -> ".join(case["path"]), case["events"], "events", flush=True)
    name = "switch"
    init(name, 1)
    invoke(name, "step")
    invoke(name, "step")
    s = invoke(name, "pause")
    require(s["stage"] == "sequence" and s["version"] == 1, "没有停在即将被删除的阶段")
    saved = invoke(name, "results")["facts"]
    old_history = invoke(name, "history")
    new_flow = FLOWS / (NAMES[2] + ".json")
    args = ["--flow", new_flow, "--to", "screen", "--rev", s["revision"]]
    before = fingerprint([dbfile(name)])
    proposal = invoke(name, "migrate", *args)
    require(proposal["preserved"] == digest(saved), "预览数据不符")
    denied = invoke(name, "migrate", *args, "--apply", "invalid", reject=True)
    require(
        "预览" in denied and fingerprint([dbfile(name)]) == before, "只读预览或无效确认写入了记忆"
    )
    mid = invoke(name, "migrate", *args, "--apply", proposal["confirmation"])
    require(
        mid["mode"] == "paused"
        and mid["stage"] == "screen"
        and mid["version"] == 3
        and mid["instance"] == s["instance"]
        and mid["last_stop"] == s["last_stop"]
        and mid["pending"]["token"] != s["pending"]["token"],
        "迁移范围错误",
    )
    require(invoke(name, "step") == mid, "迁移后未经恢复就执行")
    require(
        invoke(name, "results")["facts"] == saved and invoke(name, "history")[:-1] == old_history,
        "候选或原事件发生变化",
    )
    result = finish(name, invoke(name, "resume"))
    require(
        result["path"] == ["source", "quotes", "sequence", "screen", "trace", "done"]
        and "check_order" not in result["commands"],
        "被移除的阶段仍然执行",
    )
    cases.append(result)
    require(
        len({x["proof"] for x in cases}) == len({x["origin"] for x in cases}) == 1
        and len({x["receipt"] for x in cases}) == len(cases),
        "输入或实例隔离不一致",
    )
    require(fingerprint(files + code) == initial, "历史库或程序在对照过程中改变")
    print("v1 -> v3", json.dumps(result, ensure_ascii=False))
    print(
        "retained",
        len(old_history),
        "events, facts",
        digest(saved),
        "same instance",
        mid["instance"],
    )
    print("PASS: 5 independent stores, unchanged legacy records, no model requests")
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--prefix", required=True)
    args = parser.parse_args()
    run(args.home, args.prefix)
