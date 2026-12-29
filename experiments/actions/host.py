"""A worker adapter outside kernel03. Only run locally reviewed, explicitly enabled code."""

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from kernel03.graph import encode, load, require, valid

TYPES = {
    "bool": lambda x: type(x) is bool,
    "int": lambda x: type(x) is int,
    "str": lambda x: type(x) is str,
    "list[int]": lambda x: type(x) is list and all(type(i) is int for i in x),
}


def inspect_package(root, name):
    require(
        isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", name),
        "动作名需要命名空间",
    )
    folder = Path(root).resolve() / name
    manifest, script = folder / "manifest.json", folder / "run.py"
    for path in (manifest, script):
        require(
            path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
            "缺少独立的动作文件 " + name,
        )
    m = load(manifest)
    require(
        type(m) is dict
        and set(m) == {"api", "id", "version", "effect", "inputs", "outputs", "event"},
        "不支持的清单格式",
    )
    require(
        m["id"] == name
        and type(m["api"]) is int
        and m["api"] == 1
        and m["effect"] == "pure"
        and type(m["version"]) is str
        and re.fullmatch(r"\d+\.\d+\.\d+", m["version"])
        and valid(m["event"]),
        "动作身份、版本或类型有误",
    )
    require(
        type(m["inputs"]) is dict and type(m["outputs"]) is dict and m["outputs"],
        "输入或输出约定有误",
    )
    for path, fields in m["inputs"].items():
        require(
            all(valid(p) for p in path.split("."))
            and type(fields) is list
            and fields
            and all(valid(f) for f in fields)
            and len(set(fields)) == len(fields),
            "输入投影有误",
        )
    require(
        all(valid(key) and type(t) is str and t in TYPES for key, t in m["outputs"].items()),
        "不支持的输出字段",
    )
    return {"manifest": m, "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}


def project(manifest, facts):
    """Only expose the declared columns, never the database, job seed or host object."""
    out = {}
    for path, fields in manifest["inputs"].items():
        rows = facts
        for part in path.split("."):
            require(isinstance(rows, dict) and part in rows, "输入不存在 " + path)
            rows = rows[part]
        require(
            type(rows) is list
            and all(
                type(row) is dict
                and all(k in row and type(row[k]) in (int, str, bool) for k in fields)
                for row in rows
            ),
            "需要含约定字段的行列表",
        )
        out[path] = [{k: r[k] for k in fields} for r in rows]
    return out


def invoke(script, manifest, inputs, token):
    request = {"api": 1, "token": token, "inputs": inputs}
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ}
    with tempfile.TemporaryDirectory() as cwd:
        p = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(script)],
            input=encode(request),
            capture_output=True,
            encoding="utf-8",
            timeout=10,
            cwd=cwd,
            env=env,
        )
    require(p.returncode == 0 and len(p.stdout) < 65536, "动作失败或响应过大")

    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "返回内容有重复字段")
        return dict(pairs)

    reply = json.loads(p.stdout, object_pairs_hook=unique)
    require(
        type(reply) is dict and set(reply) == {"token", "result"} and reply["token"] == token,
        "响应与本次动作不匹配",
    )
    result = reply["result"]
    types = manifest["outputs"]
    require(
        type(result) is dict
        and set(result) == set(types)
        and all(TYPES[t](result[k]) for k, t in types.items()),
        "输出越界或类型错误",
    )
    return result


class ActionHost:
    def __init__(self, root, enabled, native):
        self.root = Path(root).resolve()
        self.enabled = frozenset(enabled)
        self.native = native

    def bind(self, base):
        contract = copy.deepcopy(base["contract"])
        actions = contract["actions"]
        reserved = set(contract["final_requires"])
        for spec in actions.values():
            reserved.update(spec["writes"])
        packages = {}
        for name in sorted(self.enabled):
            require(name not in actions, "不能替换内置动作")
            package = inspect_package(self.root, name)
            m = package["manifest"]
            require(not reserved.intersection(m["outputs"]), "输出字段与既有证据冲突")
            reserved.update(m["outputs"])
            actions[name] = {
                "event": m["event"],
                "writes": list(m["outputs"]),
                "needs": sorted({p.split(".")[0] for p in m["inputs"]}),
            }
            packages[name] = package
        return {
            "contract": contract,
            "base": base,
            "packages": packages,
            "last_stop": base.get("last_stop"),
        }

    def resolve(self, name, seed):
        require(name in self.enabled, "动作未启用 " + name)
        package = seed["packages"][name]
        require(package == inspect_package(self.root, name), "动作版本、清单或实现变化 " + name)
        return package["manifest"]

    def worker(self, name, seed, facts, token):
        if name in seed["base"]["contract"]["actions"]:
            return self.native(name, seed["base"], facts, token)
        manifest = self.resolve(name, seed)
        return invoke(self.root / name / "run.py", manifest, project(manifest, facts), token)

    def step(self, runtime):
        s = runtime.state()
        pending = s["pending"]
        if s["mode"] == "running" and pending["status"] == "ready":
            seed = runtime.inputs(s)
            name = pending["action"]
            if name in seed["packages"]:
                project(self.resolve(name, seed), s["facts"])
        return runtime.step(self.worker)
