"""Serial, synthetic P6 notification receipts. No host, business order, vote or publication."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import gettempdir

from kernel03.graph import digest, encode, load, require
from pull05 import plan
from pull05.scheduler import Scheduler, run_once
from verification import translation_lab05 as lab

THREADS = {
    "codex": "11111111-1111-4111-8111-111111111111",
    "antigravity": "22222222-2222-4222-8222-222222222222",
}
EXIT = 76
SCOPE = "synthetic-notices"


def _save(path, data):
    lab.exclusive(path, encode(data).encode())


def _denied(reason, call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except ValueError as exc:
        require(reason in str(exc), f"阻断原因不符，预期 {reason}，实际 {exc}")
        return str(exc)
    raise ValueError("缺少阻断 " + reason)


def _enqueue(q, host, key, trigger, due):
    return q.enqueue(
        key,
        trigger,
        target=THREADS[host],
        scope=SCOPE,
        payload=dict(host=host, sample="synthetic", action="receipt-only"),
        due=due,
    )


def _tick(q, host, event, now, expected, deliver=None):
    target = plan.check_target(q.home, dict(host=host, thread=THREADS[host]))
    row = q.get(event)
    require(row["target"] == target and row["payload"]["host"] == host, "错目标")
    results = run_once(q.home, now=now, target=target, event=event, deliver=deliver)
    if expected is None:
        require(not results, "不应发起通知或重试")
        return None
    require(
        len(results) == 1
        and results[0]["event"] == event
        and results[0]["target"] == target
        and results[0]["status"] == expected,
        f"第 {now} 秒预期 {expected}，实际 {results}",
    )
    return results[0]


def _mail(q, host, event, now):
    msg = _tick(q, host, event, now, "uncertain")
    del msg["status"]
    require(q.mail(THREADS[host]) == [msg], "合成通知未出现在唯一指定邮箱")
    q.reconcile(event, msg["attempt"], "delivered", "synthetic mailbox " + digest(msg))
    require(not q.mail(THREADS[host]) and q.local_event(THREADS[host]) == event, "投递提前释放")
    return msg["attempt"]


def _before_exit(q, host):
    home, thread = q.home, THREADS[host]
    other = next(h for h in THREADS if h != host)
    target = dict(host=host, thread=thread)
    checks = {"unbound": _denied("尚未登记", plan.check_target, home, target)}
    plan.bind(home, host, thread, home)
    for key, wrong in (
        ("wrong_host", dict(target, host=other)),
        ("wrong_thread", dict(target, thread=THREADS[other])),
    ):
        checks[key] = _denied("会话或工作区不符", plan.check_target, home, wrong)
    checks["workspace"] = _denied("工作区须", plan.check_binding, home, host, thread, home.parent)
    manual = _enqueue(q, host, "first", "manual", 1)
    require(_enqueue(q, host, "first", "manual", 1) == manual, "重复入队")
    checks["conflict"] = _denied("幂等键", _enqueue, q, host, "first", "manual", 2)
    checks["forged_result"] = _denied("前序决定", _enqueue, q, host, "fake", "result", 1)
    _tick(q, host, manual, 1, "offline")
    preflight = [dict(now=1, presence=None, status="offline")]
    for now, state, when in ((2, "offline", 2), (3, "busy", 3), (4, "online", 5)):
        presence = q.presence(thread, state, now=now, ttl=1)
        msg = _tick(q, host, manual, when, "busy" if state == "busy" else "offline")
        preflight.append(dict(now=when, presence=presence, status=msg["status"]))
    q.presence(thread, "online", now=6)
    require(not run_once(home, target=THREADS[other], now=6), "错会话收到通知")
    q.hold(SCOPE, "wait", "synthetic pause")
    _tick(q, host, manual, 6, "held")
    require(not q.box.attempts(manual), "等待、离线、忙碌、过期或错目标消耗尝试")
    q.resume(SCOPE, "synthetic resume")
    attempt = _mail(q, host, manual, 7)
    args = (manual, attempt, "accepted", "synthetic receipt checked")
    child = q.finish(*args, next_target=thread, due=12)
    require(child and q.finish(*args, next_target=thread, due=12) == child, "结果事件重复")
    checks["late_decision"] = _denied("冲突回写", q.finish, manual, attempt, "stop", "late")
    _tick(q, host, child, 11, None)
    q.finish(child, _mail(q, host, child, 12), "accepted", "synthetic child receipt")

    timer = _enqueue(q, host, "clock", "timer", 20)
    _tick(q, host, timer, 19, None)
    refusal = ("not_sent", "synthetic adapter refused before send")
    first = _tick(q, host, timer, 20, "not_sent", lambda _: refusal)
    require(q.get(timer)["state"] == "pending", "明确未发送后状态错误")
    current = _mail(q, host, timer, 21)
    require(current != first["attempt"], "重试复用了旧尝试")
    checks["late_receipt"] = _denied(
        "不能覆盖", q.reconcile, timer, first["attempt"], "delivered", "late"
    )
    checks["old_attempt"] = _denied(
        "尝试不匹配", q.finish, timer, first["attempt"], "accepted", "late"
    )
    q.finish(timer, current, "accepted", "synthetic timer receipt")
    event = _enqueue(q, host, "interrupted", "external", 30)
    _save(home.parent / "preflight.json", dict(checks=checks, presence=preflight, event=event))

    def interrupt(msg):
        # The synthetic receiver commits, then the sender exits before acknowledgement.
        _save(home.parent / "receiver.json", msg)
        os._exit(EXIT)

    _tick(q, host, event, 30, "uncertain", interrupt)
    raise ValueError("未到达通知中断点")


def _recover(q, host):
    folder, thread = q.home.parent, THREADS[host]
    evidence = load(lab.ordinary(folder / "preflight.json"))
    event = evidence["event"]
    receipt = load(lab.ordinary(folder / "receiver.json"))
    row = q.get(event)
    attempt = row["attempt"]
    require(
        row["state"] == "uncertain"
        and receipt == dict(event=event, target=thread, attempt=attempt)
        and len(q.box.attempts(event)) == 1,
        "退出前的事件、尝试或合成接收证据不符",
    )
    require(_enqueue(q, host, "interrupted", "external", 30) == event, "退出导致重复事件")
    q.presence(thread, "online", now=100)
    _tick(q, host, event, 100, None)
    barrier = _denied("未确认投递", q.finish, event, attempt, "accepted", "premature")
    proof = "synthetic receiver " + digest(receipt)
    q.reconcile(event, attempt, "delivered", proof)
    q.reconcile(event, attempt, "delivered", proof)
    q.finish(event, attempt, "accepted", "synthetic reconciled receipt")
    _tick(q, host, event, 101, None)

    unknown = _enqueue(q, host, "unknown", "external", 102)
    observed = []
    msg = _tick(q, host, unknown, 102, "uncertain", observed.append)
    denied = _denied("明确结论", q.reconcile, unknown, msg["attempt"], "unknown", "no reply")
    q.presence(thread, "online", now=500)
    _tick(q, host, unknown, 500, None, observed.append)
    require(len(observed) == 1 and not q.mail(thread), "未知结果被重发或改投")
    return dict(
        preflight=evidence,
        interrupted=dict(state=row["state"], receipt=receipt, blocked=barrier),
        unresolved=dict(event=unknown, observed=observed[0], blocked=denied),
    )


def _worker(stage):
    home = lab.ordinary(Path.cwd(), directory=True)
    host = home.parent.name
    require(
        home.name == "work"
        and host in THREADS
        and home.parent == Path(gettempdir())
        and home.parents[1].name == "triggers"
        and home.parents[2].name.startswith("project05-")
        and stage in ("before", "recover"),
        "仅允许临时触发演练",
    )
    with lab._guard(home), Scheduler(home) as q:
        if stage == "before":
            _before_exit(q, host)
        result = _recover(q, host)
        rows = [q.get(r[0]) for r in q.db.execute("SELECT event FROM wake_events ORDER BY rowid")]
        for row in rows:
            row["attempts"] = q.box.attempts(row["event"])
        result.update(host=host, thread=THREADS[host], events=rows)
    _save(home.parent / "trace.json", result)


def _step(home, stage, expected):
    # Keep the irreversible audit hook and the forced exit in a private interpreter.
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    env.update(TMP=str(home.parent), TEMP=str(home.parent))
    program = (
        "import sys;sys.path.insert(0,sys.argv[1]);"
        "from verification.host_triggers05 import _worker;_worker(sys.argv[2])"
    )
    run = subprocess.run(
        [sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", program, lab.ROOT, stage],
        cwd=home,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    require(
        run.returncode == expected and not run.stdout and not run.stderr,
        f"触发演练 {stage} 退出 {run.returncode}，预期 {expected}。"
        + run.stderr.decode(errors="replace")[-1200:],
    )
    return run.returncode


def run(root: Path) -> dict:
    """Keep the two hosts' evidence separate. Notification acceptance is never a business vote."""
    require(
        root.is_absolute()
        and root.name == "triggers"
        and root.parent.name.startswith("project05-")
        and root.is_relative_to(Path(gettempdir()))
        and not any(lab.ordinary(root, directory=True).iterdir()),
        "须为临时 project05-*/triggers 空目录",
    )
    hosts = {}
    for host in THREADS:
        folder = root / host
        home = folder / "work"
        home.mkdir(parents=True)
        exits = [_step(home, "before", EXIT), _step(home, "recover", 0)]
        trace = load(lab.ordinary(folder / "trace.json"))
        rows = trace["events"]
        require(
            [r["trigger"] for r in rows] == ["manual", "result", "timer", "external", "external"]
            and rows[0]["child"] == rows[1]["event"]
            and rows[1]["parent"] == rows[0]["event"]
            and [len(r["attempts"]) for r in rows] == [1, 1, 2, 1, 1]
            and all(r["target"] == THREADS[host] for r in rows)
            and all(
                r["state"] == "delivered" and r["decision"]["outcome"] == "accepted"
                for r in rows[:-1]
            )
            and rows[-1]["state"] == "uncertain"
            and rows[-1]["decision"] is None
            and rows[-1]["attempts"][0]["outcome"] is None,
            "通知归属、触发、去重或未知结果停点不符",
        )
        files = [
            folder / "preflight.json",
            folder / "receiver.json",
            folder / "trace.json",
            home / "scheduler05.sqlite3",
            home / "definitions05.sqlite3",
        ]
        pins = {
            path.relative_to(root).as_posix(): sha256(lab.ordinary(path).read_bytes()).hexdigest()
            for path in files
        }
        hosts[host] = dict(**trace, exits=exits, files=pins)
    report = dict(mode="offline", layer="synthetic-notifications", hosts=hosts)
    _save(root / "trace.json", report)
    return report
