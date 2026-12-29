"""One SQLite instance. All state changes append a snapshot in one short transaction."""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .graph import check_entry, decide, digest, encode, require, validate


def uid():
    return uuid.uuid4().hex


def enter(s, g, target, contract):
    node = check_entry(g, target, contract, s["facts"])
    s.update(stage=target, entry=uid(), flow=digest(g), version=g["version"])
    if node.get("final"):
        s.update(mode="closed", reason="finished", pending=None)
        s["receipt"] = {
            "id": uid(),
            "flow": s["flow"],
            "input": s["input"],
            "facts": digest(s["facts"]),
        }
    else:
        s["pending"] = {
            "token": s["entry"],
            "action": node.get("action"),
            "status": "ready" if "action" in node else "waiting",
        }


class Runtime:
    def __init__(self, path, *, readonly=False, create=False):
        path = Path(path).absolute()
        if create:
            require(not readonly, "创建需要可写的新实例")
            path.touch(exist_ok=False)
        require(
            path.is_file() and path.stat().st_nlink == 1 and path.resolve() == path,
            "需要独立的实例文件",
        )
        self.db = sqlite3.connect(
            path.as_uri() + ("?mode=ro" if readonly else "?mode=rw"),
            uri=True,
            isolation_level=None,
            timeout=5,
        )
        self.db.execute("PRAGMA synchronous=FULL")
        if create:
            self.db.executescript("""
            CREATE TABLE inputs(hash TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE flows(hash TEXT PRIMARY KEY, name TEXT, version INTEGER, body TEXT,
                               UNIQUE(name,version));
            CREATE TABLE journal(seq INTEGER PRIMARY KEY, tag TEXT UNIQUE, hash TEXT, body TEXT);
            """)

    def close(self):
        self.db.close()

    @contextmanager
    def edit(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield self.state()

    def _last(self):
        row = self.db.execute("SELECT hash,body FROM journal ORDER BY seq DESC LIMIT 1").fetchone()
        if not row:
            return None
        event = json.loads(row[1])
        require(row[0] == digest(event), "最新状态校验失败")
        return event

    def state(self):
        last = self._last()
        return last["state"] if last else None

    def _append(self, s, kind, detail, tag=None):
        last = self._last()
        require(s["rev"] == (last["state"]["rev"] if last else 0), "实例版本已变化")
        s["rev"] += 1
        event = {
            "kind": kind,
            "at": datetime.now(timezone.utc).isoformat(),
            "id": tag or uid(),
            "previous": digest(last) if last else None,
            "detail": detail,
            "state": s,
        }
        self.db.execute(
            "INSERT INTO journal VALUES(?,?,?,?)",
            (s["rev"], event["id"], digest(event), encode(event)),
        )
        return s

    def _get(self, table, key):
        row = self.db.execute("SELECT body FROM " + table + " WHERE hash=?", (key,)).fetchone()
        require(row is not None and digest(json.loads(row[0])) == key, "冻结快照丢失或损坏")
        return json.loads(row[0])

    def inputs(self, s):
        return self._get("inputs", s["input"])

    def graph(self, s):
        return self._get("flows", s["flow"])

    def initialize(self, seed, g):
        contract = seed["contract"]
        validate(g, contract)
        with self.edit() as current:
            require(not current, "实例已经初始化")
            s = {
                "instance": uid(),
                "rev": 0,
                "mode": "paused",
                "reason": "preview",
                "input": digest(seed),
                "contract": digest(contract),
                "facts": {},
                "last_stop": seed.get("last_stop"),
            }
            enter(s, g, g["start"], contract)
            self.db.execute("INSERT INTO inputs VALUES(?,?)", (s["input"], encode(seed)))
            self.db.execute(
                "INSERT INTO flows VALUES(?,?,?,?)", (s["flow"], g["id"], g["version"], encode(g))
            )
            return self._append(s, "initialized", {"definition": g["id"]})

    def control(self, op):
        with self.edit() as s:
            if op == "pause":
                require(s["mode"] == "running", "只有运行中的实例可以暂停")
                s.update(
                    mode="paused",
                    reason="manual_hold",
                    last_stop={"stage": s["stage"], "reason": "manual_hold", "rev": s["rev"] + 1},
                )
            else:
                require(op == "resume" and s["mode"] == "paused", "仅可恢复暂停实例")
                require(
                    s["pending"]["status"] not in ("issued", "uncertain"), "结果未明，先核对回执"
                )
                s.update(mode="running", reason="enabled")
            return self._append(s, op, {})

    def claim(self, expected):
        with self.edit() as s:
            require(s["rev"] == expected and s["mode"] == "running", "非运行状态或旧唤醒")
            p = s["pending"]
            require(p["status"] == "ready", "当前没有可派发的新动作")
            node = check_entry(self.graph(s), s["stage"], self.inputs(s)["contract"], s["facts"])
            require(node.get("action") == p["action"], "动作绑定不一致")
            p["status"] = "issued"
            return self._append(s, "issued", {"token": p["token"], "action": p["action"]})

    def uncertain(self, token, reason):
        with self.edit() as s:
            p = s["pending"]
            require(p and p["token"] == token and p["status"] == "issued", "尝试已变化")
            p["status"] = "uncertain"
            s.update(mode="paused", reason="outcome_unknown")
            return self._append(s, "uncertain", {"token": token, "reason": reason})

    def observe(self, token, result):
        """Trusted worker response. Persist before interpreting the next transition."""
        with self.edit() as s:
            tag = "result/" + token
            prior = self.db.execute("SELECT body FROM journal WHERE tag=?", (tag,)).fetchone()
            if prior:
                require(
                    json.loads(prior[0])["detail"]["result"] == digest(result), "同一命令的回执冲突"
                )
                return s
            p = s["pending"]
            require(
                p and p["token"] == token and p["status"] in ("issued", "uncertain"),
                "旧命令或重复派发",
            )
            spec = self.inputs(s)["contract"]["actions"][p["action"]]
            require(
                type(result) is dict and set(result) == set(spec["writes"]), "结果不符合动作约定"
            )
            p.update(status="received", payload=result, event=spec["event"])
            if s["reason"] == "outcome_unknown":
                s["reason"] = "result_recovered"
            return self._append(s, "received", {"token": token, "result": digest(result)}, tag)

    def advance(self, token, signal=None):
        with self.edit() as s:
            p = s["pending"]
            require(s["mode"] == "running" and p and p["token"] == token, "未恢复或阶段令牌已失效")
            if signal is not None:
                require(p["status"] == "waiting", "人工事件不能代替执行回执")
                event, payload = signal, {}
            else:
                require(p["status"] == "received", "缺少动作回执")
                event, payload = p["event"], p["payload"]
            g = self.graph(s)
            edge = decide(g, s["stage"], event, payload)
            s["facts"].update(payload)
            enter(s, g, edge["to"], self.inputs(s)["contract"])
            return self._append(
                s,
                "transition",
                {
                    "token": token,
                    "edge": edge["id"],
                    "event": event,
                    "from": edge["from"],
                    "to": edge["to"],
                },
            )

    def step(self, worker):
        s = self.state()
        if s["mode"] != "running" or s["pending"]["status"] in ("waiting", "issued", "uncertain"):
            return s
        token = s["entry"]
        if s["pending"]["status"] == "ready":
            self.claim(s["rev"])
            try:
                output = worker(s["pending"]["action"], self.inputs(s), s["facts"], token)
                s = self.observe(token, output)
            except Exception as error:
                self.uncertain(token, type(error).__name__)
                raise
        return self.advance(token) if s["mode"] == "running" else s

    def migrate(self, g, target, expected, *, apply=None):
        """Explicit map for exactly one active position. Never issues or resumes work."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            s = self.state()
            require(s["rev"] == expected and s["mode"] == "paused", "迁移需要暂停且版本相符")
            require(
                s["pending"]["status"] in ("ready", "waiting", "received"), "未结的命令必须先核对"
            )
            old, contract = self.graph(s), self.inputs(s)["contract"]
            validate(g, contract)
            require(g["id"] == old["id"] and g["version"] > old["version"], "需要同一流程的新版本")
            # A worker may already have replied when a previous definition failed to route it.
            # Move the recorded output, never re-issue the completed command.
            observed = s["pending"].get("payload", {})
            s["facts"].update(observed)
            node = check_entry(g, target, contract, s["facts"])
            require(not node.get("final"), "迁移不能直接生成完成回执")
            plan = {
                "from": s["stage"],
                "to": target,
                "old": s["flow"],
                "new": digest(g),
                "old_version": s["version"],
                "new_version": g["version"],
                "rev": s["rev"],
                "retired": s["entry"],
                "preserved": digest(s["facts"]),
                "input": s["input"],
                "received_fields": sorted(observed),
                "next_action": node.get("action"),
            }
            plan["confirmation"] = digest(plan)
            if not apply:
                return plan
            require(apply == plan["confirmation"], "与预览的定义、阶段或实例不符")
            self.db.execute(
                "INSERT INTO flows VALUES(?,?,?,?)", (digest(g), g["id"], g["version"], encode(g))
            )
            enter(s, g, target, contract)
            s["reason"] = "migrated_waiting_for_resume"
            return self._append(s, "migrated", plan)

    def history(self):
        return [
            json.loads(row[0]) for row in self.db.execute("SELECT body FROM journal ORDER BY seq")
        ]

    def audit(self):
        with self.db:
            self.db.execute("BEGIN")
            require(
                self.db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "SQLite 检查失败"
            )
            s = self.state()
            seed = self.inputs(s)
            previous, prior, issued, received, graphs = None, None, set(), set(), {}
            for seq, tag, key, body in self.db.execute(
                "SELECT seq,tag,hash,body FROM journal ORDER BY seq"
            ):
                e = json.loads(body)
                row, d = e["state"], e["detail"]
                require(
                    e["previous"] == previous
                    and digest(e) == key
                    and e["id"] == tag
                    and row["rev"] == seq == (prior["rev"] + 1 if prior else 1)
                    and row["input"] == s["input"]
                    and row["contract"] == digest(seed["contract"])
                    and row["instance"] == s["instance"],
                    "事件链或实例不一致",
                )
                if row["flow"] not in graphs:
                    graphs[row["flow"]] = validate(self.graph(row), seed["contract"])
                g = graphs[row["flow"]]
                require(
                    g["version"] == row["version"] and row["stage"] in g["states"], "阶段与定义不符"
                )
                if e["kind"] == "issued":
                    require(d["token"] not in issued, "重复派发")
                    issued.add(d["token"])
                if e["kind"] == "received":
                    require(
                        d["token"] in issued - received
                        and digest(row["pending"]["payload"]) == d["result"],
                        "回执无法核对",
                    )
                    received.add(d["token"])
                if e["kind"] == "migrated":
                    expected = {**prior["facts"], **prior["pending"].get("payload", {})}
                    require(
                        expected == row["facts"]
                        and prior["flow"] == d["old"]
                        and digest(expected) == d["preserved"]
                        and prior["entry"] == d["retired"]
                        and prior["mode"] == row["mode"] == "paused"
                        and row["flow"] == d["new"]
                        and row["stage"] == d["to"],
                        "迁移记忆不符",
                    )
                if e["kind"] == "transition":
                    payload = prior["pending"].get("payload", {})
                    edge = decide(g, prior["stage"], d["event"], payload)
                    require(
                        edge["id"] == d["edge"]
                        and edge["to"] == row["stage"]
                        and row["facts"] == {**prior["facts"], **payload},
                        "路径无法复核",
                    )
                previous, prior = key, row
            if s["mode"] == "closed":
                require(
                    s["receipt"]["facts"] == digest(s["facts"])
                    and check_entry(
                        graphs[s["flow"]], s["stage"], seed["contract"], s["facts"]
                    ).get("final"),
                    "最终回执或终点错误",
                )
            return {
                "events": s["rev"],
                "definitions": len(graphs),
                "issued": len(issued),
                "received": len(received),
                "last_hash": previous,
            }
