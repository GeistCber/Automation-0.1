"""Durable wake scheduling around Inbox. No host, network or model is started here."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from typing import NamedTuple

from pull05.events import Inbox, _seconds


def _check(*strings):
    if not all(isinstance(s, str) and s.strip() for s in strings):
        raise ValueError("标识、目标和证据须为非空字符串")


def _clock(now):
    return time.time() if now is None else _seconds(now)


def _body(data):
    if not isinstance(data, dict):
        raise ValueError("载荷须为 JSON 对象")
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _public_payload(payload):
    # The relay owns the top-level work envelope and execution pin. Nested business
    # fields are opaque to the scheduler and must retain their original meaning.
    if isinstance(payload, dict) and (payload.get("kind") == "pull" or "package05" in payload):
        raise ValueError("kind=pull 和 package05 是保留字段，须通过 relay 绑定工作单")


class HostPresence(NamedTuple):
    """A snapshot. Check the deadline again at each handoff, even after closing the database."""

    state: str
    expires: float


def _read_presence(db, target, *, attached=False) -> HostPresence | None:
    sql = (
        "SELECT state,expires FROM schedule.presence WHERE target=?"
        if attached
        else "SELECT state,expires FROM presence WHERE target=?"
    )
    row = db.execute(sql, (target,)).fetchone()
    return HostPresence(*row) if row is not None else None


def is_online(host: HostPresence | None) -> bool:
    return host is not None and host.state == "online" and host.expires > time.time()


def attached_online(db: sqlite3.Connection, target: str) -> bool:
    """Check the attached schedule on the caller's transaction without reopening it."""
    return is_online(_read_presence(db, target, attached=True))


class Scheduler:
    """One isolated schedule. A delivery receipt does not release a business slot."""

    def __init__(self, home):
        home = Path(home).absolute()
        if home.resolve() != home or (home / "memory.sqlite3").exists():
            raise ValueError("请使用独立调度目录，不可指向链接或原实例")
        from jobs.registry import safe_home

        safe_home(next(p for p in (home, *home.parents) if p.exists()))
        home.mkdir(parents=True, exist_ok=True)
        path = home / "scheduler05.sqlite3"
        if (
            path.resolve() != path
            or path.is_symlink()
            or (path.exists() and path.stat().st_nlink != 1)
        ):
            raise ValueError("调度库不能链接到外部文件")
        self.home = home
        self.box = Inbox(path)
        self.db = self.box.db
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS presence(
                target TEXT PRIMARY KEY, state TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS slots(
                event TEXT PRIMARY KEY, target TEXT UNIQUE NOT NULL, scope TEXT UNIQUE NOT NULL,
                local INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS holds(
                scope TEXT PRIMARY KEY, reason TEXT NOT NULL, evidence TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS decisions(
                event TEXT PRIMARY KEY, request TEXT NOT NULL, child TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS queued_flows(
                event TEXT PRIMARY KEY, plan TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS control_history(
                scope TEXT NOT NULL, action TEXT NOT NULL,"""
            """ evidence TEXT NOT NULL, at REAL NOT NULL);
        """
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.box.close()

    def presence(self, target, state, *, ttl=60, now=None):
        """A silent host expires to offline. An expired attempt never expires to unsent."""
        _check(target)
        if state not in ("online", "offline", "busy") or not _seconds(ttl):
            raise ValueError("需提供 online、offline 或 busy 和正数有效期")
        expires = _seconds(_clock(now) + ttl)
        with self.box.atomic():
            self.db.execute(
                "INSERT OR REPLACE INTO presence VALUES(?,?,?)", (target, state, expires)
            )
        return dict(target=target, state=state, expires=expires)

    def read_presence(self, target: str) -> HostPresence | None:
        return _read_presence(self.db, target)

    def local_event(self, target: str) -> str | None:
        """Return the local slot, including held and already delivered work until release."""
        row = self.db.execute(
            "SELECT event FROM slots WHERE local=1 AND target=?", (target,)
        ).fetchone()
        return row[0] if row is not None else None

    def enqueue(self, key, trigger, *, target, scope, payload, due=None):
        _check(key, target, scope)
        if trigger not in ("timer", "manual", "external") or key.startswith("result/"):
            raise ValueError("结果事件只能由前序决定生成")
        _body(payload)
        return self.box.put(
            key, trigger, dict(target=target, scope=scope, data=payload, parent=None), due=due
        )

    def get(self, event):
        row = self.box.get(event)
        if row is None:
            raise ValueError("未登记事件")
        info = row.pop("payload")
        decision = self.db.execute(
            "SELECT request,child FROM decisions WHERE event=?", (event,)
        ).fetchone()
        return dict(
            row,
            target=info["target"],
            scope=info["scope"],
            payload=info["data"],
            parent=info["parent"],
            decision=json.loads(decision[0]) if decision else None,
            child=decision[1] if decision else None,
            hold=self._held(info["scope"]),
        )

    def _held(self, scope):
        row = self.db.execute("SELECT reason FROM holds WHERE scope=?", (scope,)).fetchone()
        return row[0] if row else None

    def hold(self, scope, reason, evidence):
        """Keep work and outstanding evidence. Pausing does not retract an earlier send."""
        _check(scope, evidence)
        if reason not in ("wait", "stop"):
            raise ValueError("暂停原因须为 wait 或 stop")
        with self.box.atomic():
            old = self._held(scope)
            if old != "stop" and old != reason:
                self.db.execute(
                    "INSERT OR REPLACE INTO holds VALUES(?,?,?)", (scope, reason, evidence)
                )
                self.db.execute(
                    "INSERT INTO control_history VALUES(?,?,?,?)",
                    (scope, reason, evidence, time.time()),
                )
            return dict(scope=scope, hold=self._held(scope))

    def resume(self, scope, evidence):
        _check(scope, evidence)
        with self.box.atomic():
            if not self.db.execute("DELETE FROM holds WHERE scope=?", (scope,)).rowcount:
                raise ValueError("该范围未在等待或停止")
            self.db.execute(
                "INSERT INTO control_history VALUES(?,?,?,?)",
                (scope, "resume", evidence, time.time()),
            )
        return dict(scope=scope, hold=None)

    def _handoff(self, p):
        if p.get("kind") != "pull" or ("routes" not in p and "stage" not in p):
            return None
        from pull05.plan import frozen_definition

        definition = frozen_definition(self.home, p)
        return definition if "host_handoff" in definition else None

    def route_ready(self, row, *, local):
        """Do not reserve an ambiguous handoff, even if its last heartbeat is fresh."""
        from pull05 import plan

        try:
            p = row["payload"]
            d = self._handoff(p)
            if not d:
                return True
            index = p["stage"]
            plan.check_session(d, p, index, row["target"])
            plan.routes(self.home, d)
            if index:
                prior = self.get(row["parent"])
                sender = self.box.get(row["parent"])["payload"]
                plan.check_sender(d, p, sender, prior["trigger"])
                plan.check_result(prior["decision"], p, prior["attempt"])
                if prior["child"] != row["event"] or prior["state"] != "delivered":
                    return False
            return (
                local
                and row["scope"] == d["name"]
                and row["trigger"] in d["events"]
                and (index == 0) == (row["parent"] is None)
                and (index == 0) == (row["trigger"] != "result")
            )
        except (KeyError, TypeError, ValueError, OSError):
            return False

    def _reserve(self, event, now, local):
        """Use one transaction for the due check, both exclusions and the attempt."""
        with self.box.atomic():
            m = self.get(event)
            if m["state"] != "pending" or m["due"] > now:
                return None
            target, scope = m["target"], m["scope"]
            result = dict(event=event, target=target)
            if m["hold"]:
                return dict(result, status="held")
            if self.db.execute(
                "SELECT 1 FROM slots WHERE target=? OR scope=?", (target, scope)
            ).fetchone():
                return dict(result, status="busy")
            host = self.read_presence(target)
            if not host or host.expires <= now or host.state == "offline":
                return dict(result, status="offline")
            if host.state == "busy":
                return dict(result, status="busy")
            if not self.route_ready(m, local=local):
                return dict(result, status="route_unavailable")
            attempt = self.box.take(event, now=now)["attempt"]
            self.db.execute("INSERT INTO slots VALUES(?,?,?,?)", (event, target, scope, local))
            return dict(result, attempt=attempt, status="uncertain")

    def mail(self, target):
        """An unacknowledged local notice is readable after restart with the same attempt ID."""
        _check(target)
        return [
            dict(row)
            for row in self.db.execute(
                """
            SELECT event,target,attempt FROM slots JOIN wake_events USING(event)
            WHERE target=? AND local=1 AND state='uncertain'
            AND NOT EXISTS(SELECT 1 FROM holds WHERE holds.scope=slots.scope)""",
                (target,),
            )
        ]

    def reconcile(self, event, attempt, outcome, evidence):
        with self.box.atomic():
            current = self.box.get(event)
            if (
                current
                and current["state"] == "uncertain"
                and current["attempt"] == attempt
                and self._handoff(current["payload"]["data"])
            ):
                from pull05.broker import dbpath
                from pull05.relay import _receipt

                # Keep the slot until this exact order and its local mailbox agree.
                if outcome == "not_sent" and dbpath(self.home, event).exists():
                    raise ValueError("已有换端工作单，不能退回待派，请按原尝试对账")
                if outcome == "delivered" and not _receipt(self.home, self.get(event)):
                    raise ValueError("缺少换端收件箱回执，不能确认投递")
            row = self.box.reconcile(event, attempt, outcome, evidence)
            if outcome == "not_sent" and current["attempt"] == attempt:
                self.db.execute("DELETE FROM slots WHERE event=?", (event,))
            return dict(event=event, state=row["state"], attempt=row["attempt"])

    def finish(
        self, event, attempt, outcome, evidence, *, next_target=None, payload=None, due=None
    ):
        original = self.get(event)["payload"]
        if original.get("kind") == "pull":
            raise ValueError("业务工作单只能通过 relay finish 核验批准回执或退回决定")
        _public_payload(payload)
        if payload is None and (next_target or outcome in ("wait", "rework")):
            _public_payload(original)
        return self._finish(
            event, attempt, outcome, evidence, next_target=next_target, payload=payload, due=due
        )

    def _finish(
        self, event, attempt, outcome, evidence, *, next_target=None, payload=None, due=None
    ):
        "Accept a trusted decision once. The decision and successor commit or roll back together."
        _check(event, attempt, evidence)
        if outcome not in ("accepted", "rework", "wait", "stop"):
            raise ValueError("无效的前序决定")
        if next_target is not None:
            _check(next_target)
        if payload is not None:
            _body(payload)
        if due is not None:
            due = _seconds(due)
        if outcome == "stop" and next_target is not None:
            raise ValueError("停止时不能追加下一步")
        if (
            outcome in ("accepted", "stop")
            and next_target is None
            and (payload is not None or due is not None)
        ):
            raise ValueError("无后续目标时不能提供载荷或时间")
        request = _body(
            dict(
                attempt=attempt,
                outcome=outcome,
                evidence=evidence,
                next_target=next_target,
                payload=payload,
                due=due,
            )
        )
        with self.box.atomic():
            prior = self.db.execute(
                "SELECT request,child FROM decisions WHERE event=?", (event,)
            ).fetchone()
            if prior:
                if prior[0] != request:
                    raise ValueError("决定已保存，拒绝冲突回写")
                if self._handoff(self.get(event)["payload"]):
                    self._check_successor(event, prior[1], next_target, payload)
                return prior[1]
            m = self.get(event)
            if m["state"] != "delivered" or m["attempt"] != attempt or m["hold"]:
                raise ValueError("未确认投递、尝试不匹配或业务已暂停")
            child = None
            if outcome in ("wait", "stop"):
                self.hold(m["scope"], outcome, evidence)
            if next_target or outcome in ("wait", "rework"):
                envelope = dict(
                    target=next_target or m["target"],
                    scope=m["scope"],
                    data=m["payload"] if payload is None else payload,
                    parent=event,
                )
                child = self.box.put("result/" + event, "result", envelope, due=due)
            self.db.execute("INSERT INTO decisions VALUES(?,?,?)", (event, request, child))
            self.db.execute("DELETE FROM slots WHERE event=?", (event,))
            return child

    def _check_successor(self, event, child, target, payload):
        """Check the actual row before acknowledging a lost close response."""
        if target is None and child is None:
            return
        row = self.box.get(child)
        if not (
            target
            and row
            and row["key"] == "result/" + event
            and row["trigger"] == "result"
            and _body(row["payload"])
            == _body(dict(target=target, scope=payload["name"], data=payload, parent=event))
        ):
            raise ValueError("已登记后继与换端决定不符，须对账")


def run_once(home, *, now=None, limit=32, deliver=None, target=None, event=None):
    """Default to a local mailbox. An injected transport must positively confirm its outcome."""
    if type(limit) is not int or limit < 1 or (deliver is not None and not callable(deliver)):
        raise ValueError("批量须为正整数，投递器须可调用")
    results = []
    with Scheduler(home) as scheduler:
        for row in scheduler.box.due(_clock(now)):
            if event is not None and row["event"] != event:
                continue
            if target is not None and row["payload"]["target"] != target:
                continue
            msg = scheduler._reserve(row["event"], _clock(now), deliver is None)
            if not msg:
                continue
            results.append(msg)
            if "attempt" not in msg:
                continue
            if deliver is not None:
                # No external IO under a database lock. Crashes and missing receipts stay uncertain.
                try:
                    reply = deliver({k: msg[k] for k in ("event", "target", "attempt")})
                except Exception:
                    reply = None
                if isinstance(reply, (tuple, list)) and len(reply) == 2:
                    outcome, evidence = reply
                    if (
                        outcome in ("not_sent", "delivered")
                        and isinstance(evidence, str)
                        and evidence.strip()
                    ):
                        scheduler.reconcile(msg["event"], msg["attempt"], outcome, evidence)
                        msg["status"] = outcome
            limit -= 1
            if not limit:
                break
    return results


def serve(home, *, poll=1, duration=None, limit=32):
    """Independent local service. Only this process checks the inbox, never the model."""
    if not _seconds(poll) or (duration is not None and not _seconds(duration)):
        raise ValueError("间隔和运行时长须为正数")
    end = None if duration is None else time.monotonic() + duration
    count = 0
    try:
        while True:
            count += sum("attempt" in msg for msg in run_once(home, limit=limit))
            wait = poll if end is None else min(poll, end - time.monotonic())
            if wait <= 0:
                break
            time.sleep(wait)
    except KeyboardInterrupt:
        pass
    return dict(local_attempts=count)


def demo():
    with tempfile.TemporaryDirectory() as home, Scheduler(home) as q:
        first = q.enqueue("bin:17", "external", target="scan", scope="17", payload={"units": 4})
        offline = run_once(home, now=1)[0]["status"]
        q.presence("scan", "online", now=2)
        run_once(home, now=2)
        attempt = q.mail("scan")[0]["attempt"]
        q.reconcile(first, attempt, "delivered", "本地盘点端已收件")
        child = q.finish(first, attempt, "wait", "等待人工复点", next_target="check")
        waiting = run_once(home, now=3)[0]["status"]
        q.resume("17", "允许复点")
        q.presence("check", "online", now=4)
        run_once(home, now=4)
        check = q.mail("check")[0]
        q.reconcile(child, check["attempt"], "delivered", "复点端已收件")
        q.finish(child, check["attempt"], "accepted", "盘点一致")
        return dict(
            mode="local",
            first=offline,
            waiting=waiting,
            successor=q.get(child)["trigger"],
            final=q.get(child)["decision"]["outcome"],
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "op",
        nargs="?",
        default="demo",
        choices=(
            "demo",
            "enqueue",
            "presence",
            "run",
            "serve",
            "mail",
            "list",
            "show",
            "reconcile",
            "finish",
            "hold",
            "resume",
        ),
    )
    parser.add_argument("--home", type=Path)
    for name in (
        "key",
        "target",
        "scope",
        "event",
        "attempt",
        "outcome",
        "evidence",
        "next-target",
    ):
        parser.add_argument("--" + name)
    parser.add_argument("--trigger", choices=("manual", "timer", "external"), default="external")
    parser.add_argument("--payload", type=json.loads)
    parser.add_argument("--due", type=float)
    parser.add_argument("--ttl", type=float, default=60)
    parser.add_argument("--state", choices=("online", "offline", "busy"))
    parser.add_argument("--reason", choices=("stop", "wait"), default="stop")
    parser.add_argument("--limit", type=int, default=32)
    parser.add_argument("--poll", type=float, default=1)
    parser.add_argument("--duration", type=float)
    args = parser.parse_args(argv)
    if args.op == "demo":
        return demo()
    if not args.home:
        raise ValueError("需要独立调度目录 --home")
    if args.op == "enqueue":
        _public_payload(args.payload)
    if args.op == "run":
        return run_once(args.home, limit=args.limit)
    if args.op == "serve":
        return serve(args.home, poll=args.poll, duration=args.duration, limit=args.limit)
    with Scheduler(args.home) as q:
        if args.op == "enqueue":
            return dict(
                event=q.enqueue(
                    args.key,
                    args.trigger,
                    target=args.target,
                    scope=args.scope,
                    payload={} if args.payload is None else args.payload,
                    due=args.due,
                )
            )
        if args.op == "presence":
            return q.presence(args.target, args.state, ttl=args.ttl)
        if args.op == "mail":
            return q.mail(args.target)
        if args.op == "show":
            return q.get(args.event)
        if args.op == "list":
            return [
                dict(row)
                for row in q.db.execute("""SELECT event,key,trigger,state,due,attempt
                        FROM wake_events ORDER BY due,rowid""")
            ]
        if args.op == "reconcile":
            return q.reconcile(args.event, args.attempt, args.outcome, args.evidence)
        if args.op == "finish":
            return dict(
                child=q.finish(
                    args.event,
                    args.attempt,
                    args.outcome,
                    args.evidence,
                    next_target=args.next_target,
                    payload=args.payload,
                    due=args.due,
                )
            )
        if args.op == "hold":
            return q.hold(args.scope, args.reason, args.evidence)
        if args.op == "resume":
            return q.resume(args.scope, args.evidence)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, ValueError) as error:
        print("未执行 · " + str(error), file=sys.stderr)
        raise SystemExit(2)
