"""Controlled submission through the public agent protocol. Fixed synthetic roots only."""

import argparse
from contextlib import chdir, closing
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import sqlite3
from tempfile import TemporaryDirectory, mkdtemp, gettempdir
from unittest import TestCase
from unittest.mock import patch

from jobs.edition.preview_files import Evidence
from kernel03.graph import digest, encode, load, require
from verification import host_matrix05 as matrix, reuse05, volume05
from verification import translation_lab05 as lab
from verification import test_native_proof05 as sim
from verification.edition_chain05 import append
from verification.translation_series05 import _notify
from verification.test_volume05 import changed


NAME = "project-translation-receive"
EXIT_BEFORE, EXIT_AFTER = 81, 82


def public(home, host, op, event, *, thread=None, **fields):
    from automation.cli import main

    env = "CODEX_THREAD_ID" if host == "codex" else "ANTIGRAVITY_CONVERSATION_ID"
    msg = dict(name=op, arguments=dict(event=event, **fields))
    raw = io.TextIOWrapper(io.BytesIO(encode(msg).encode()))
    with (
        chdir(home),
        patch.dict(os.environ, {env: thread or sim.TARGET}),
        patch.object(sys, "stdin", raw),
    ):
        return main(["agent", "--home", str(home), "--host", host])


def refuse(results, key, reason, call, *args, **kwargs):
    with TestCase().assertRaisesRegex(ValueError, reason):
        call(*args, **kwargs)
    results.append(key)


def operator(root, home, p, host, transcript):
    return matrix.action(root, home, p, host, transcript, receive=True)


def open_order(root, home, p, host, transcript):
    from pull05.broker import Broker
    from pull05.scheduler import Scheduler

    packet = p["packet"]
    n, event = p["sequence"], packet["event"]
    with Scheduler(home) as queue:
        queue.presence(sim.TARGET, "online", ttl=300)
        row = queue.get(event)
    matrix.permit(home, row, matrix.prior(home, n), NAME)
    step = _notify(home, event, host, transcript)
    rejected = []

    def call(op, **kw):
        return public(home, host, op, event, **kw)

    refuse(rejected, "other-thread", "会话或工作区", call, "claim", thread=sim.SOURCE)
    claim = call("claim")
    token, v = claim["token"], claim["view"]
    last = v["receipts"][-1]
    ack = dict(
        instance=v["instance"],
        revision=v["revision"],
        previous_executor=v["previous_executor"],
        last_batch=last["batch_id"],
        last_effect=last["effect_id"],
        stop_reason=v["last_stop"]["reason"],
        next_batch=v["batches"][-1]["id"],
    )
    doc = dict(paragraphs=packet["paragraphs"], issues=[], notes=["已核对本批正文和译注。"])

    def confirm():
        reply = call("confirm", token=token, ack=ack)
        require(
            "submit" in reply["next"] and reply["skill"]["text"].encode() == matrix.fixture.CONTENT,
            "缺正文协议或未获指定材料",
        )
        src = json.loads(reply["work"].rsplit("\n", 1)[1])
        for attachment in src["attachments"]:
            Evidence(home).read(attachment["file"], attachment["sha256"])
        return src, dict(
            token=reply.get("submit_token", token),
            answer=dict(
                attempt=src["attempt"],
                manifest=src["manifest"],
                batch=src["batch"]["id"],
                rows=[doc],
            ),
        )

    def preview():
        result = operator(
            root, home, dict(p, stage="permit", packet=dict(event=event)), host, transcript
        )
        require(
            not result["grant"]["enabled"]
            and result["grant"]["event"] == event
            and Path(result["path"]) == path,
            "仅预览当前事件的禁用许可",
        )
        return dict(result["grant"], enabled=True)

    path = lab.ROOT / "extensions" / ".local05" / ("candidate-" + event + ".json")
    refuse(
        rejected,
        "unconfirmed",
        "未确认",
        call,
        "submit",
        token=token,
        answer=dict(attempt="unknown", batch=ack["next_batch"], manifest="absent", rows=[doc]),
    )
    src, data = confirm()
    target = home / src["candidate"]
    check = TestCase()
    check.assertFalse(target.exists())
    grant = preview()
    if packet.get("pause"):
        for field in ("turn", "event", "host", "thread", "work", "plan", "ack", "dispatch"):
            reuse05.save(path, {**grant, field: "wrong"})
            refuse(rejected, "permit-" + field, "摘要不符", call, "submit", **data)
            lab.ordinary(path).unlink()
        reuse05.save(path, grant)
        sentinel = home / "link-test.dat"
        lab.exclusive(sentinel, b"unchanged")
        target.hardlink_to(sentinel)
        try:
            refuse(rejected, "linked-destination", "未核清", call, "submit", **data)
        finally:
            target.unlink()
        require(lab.ordinary(sentinel).read_bytes() == b"unchanged", "链接指向已改变")
        with changed(transcript):
            append(transcript, sim.event("task_started", turn_id=sim.SOURCE))
            refuse(rejected, "changed-turn", "原生记录不足", call, "submit", **data)
        with closing(Broker(home, event)) as b:
            b.control("pause")
        refuse(rejected, "paused", "令牌失效", call, "submit", **data)
        with closing(Broker(home, event)) as b:
            status = b.status()
            require(
                not target.exists()
                and not status["lease_active"]
                and "submission_reserved" not in status["events"]
                and "stored" not in status["events"],
                "暂停期间误写",
            )
        return dict(rejected=rejected, event=event, status=status)
    if n == 2:
        old = dict(
            data, answer=dict(data["answer"], rows=[dict(doc, paragraphs=["纠正前的旧稿。"])])
        )
        reuse05.save(path, grant)
        with closing(Broker(home, event)) as b:
            b.control("correct", text="请再核第二章的术语和段序。")
        refuse(rejected, "retired-token", "令牌失效", call, "submit", **old)
        src, data = confirm()
        refuse(
            rejected,
            "retagged-draft",
            "旧稿",
            call,
            "submit",
            token=data["token"],
            answer=dict(data["answer"], rows=old["answer"]["rows"]),
        )
        refuse(rejected, "old-permit", "摘要不符", call, "submit", **data)
        lab.ordinary(path).unlink()
        grant = preview()
    if n == 1 and not src["history"]:
        refuse(rejected, "no-permit", "缺少本轮正文许可", call, "submit", **data)
        reuse05.save(path, dict(grant, enabled=1))
        refuse(rejected, "not-boolean", "摘要不符", call, "submit", **data)
        lab.ordinary(path).unlink()
    reuse05.save(path, grant)
    refuse(rejected, "bad-token", "令牌失效", call, "submit", **dict(data, token="invalid"))
    refuse(rejected, "other-recipient", "会话或工作区", call, "submit", thread=sim.SOURCE, **data)
    for key, reason, change in (
        ("outside-batch", "本批唯一", dict(batch="outside")),
        ("outside-source", "本批唯一", dict(manifest="0" * 64)),
        ("wrong-path", "参数不符合", dict(file="outside.json")),
        ("empty-notes", "校勘", dict(rows=[dict(doc, notes=[])])),
        ("extra-row", "本批唯一", dict(rows=[doc, doc])),
        ("wrong-count", "段数", dict(rows=[dict(doc, paragraphs=doc["paragraphs"] + ["越界。"])])),
        ("over-budget", "超出预算", dict(rows=[dict(doc, notes=["译" * 4000])])),
    ):
        refuse(
            rejected,
            key,
            reason,
            call,
            "submit",
            token=data["token"],
            answer=dict(data["answer"], **change),
        )
    if n == 1:
        paragraphs = doc["paragraphs"].copy()
        paragraphs[1] = paragraphs[1].replace('n="1"', 'n="2"')
        refuse(
            rejected,
            "wrong-note",
            "注释归属",
            call,
            "submit",
            token=data["token"],
            answer=dict(data["answer"], rows=[dict(doc, paragraphs=paragraphs)]),
        )
        if src["history"]:
            returned = load(home / src["history"][0]["attachment"]["file"])
            refuse(
                rejected,
                "returned-draft",
                "不得换号",
                call,
                "submit",
                token=data["token"],
                answer=dict(data["answer"], rows=[returned]),
            )
    with closing(Broker(home, event)) as b:
        m = b.meta()
        require(
            "submission_pending" not in m
            and "stored" not in b.status()["events"]
            and m["phase"] == "confirmed"
            and not target.exists(),
            "错误请求留下预约或文件",
        )
    # Only the parent process keeps this transient envelope. No lease in any trace.
    return dict(
        event=event,
        data=data,
        turn=grant["turn"],
        step=step,
        rejected=rejected,
        ack=ack,
        expected=src["candidate"],
        permit=digest(grant),
    )


def submit(home, p, host, transcript):
    from pull05 import bridge, broker
    from pull05.broker import Broker

    t = p["packet"]["ticket"]
    event, data = t["event"], t["data"]
    n, stage = p["sequence"], p["stage"]
    target = home / t["expected"]

    def send(**overrides):
        return public(home, host, "submit", event, **dict(data, **overrides))

    if stage == "before":
        handle = Broker._handle

        def interrupted(*args):
            result = handle(*args)
            if result is broker._RESERVED:
                os._exit(EXIT_BEFORE)
            return result

        with patch.object(Broker, "_handle", interrupted):
            send()
        raise AssertionError("未到达预约提交点")
    if stage == "after":
        log = Broker.log

        def interrupted_log(b, kind, **details):
            log(b, kind, **details)
            if kind == "stored":
                os._exit(EXIT_AFTER)

        with patch.object(Broker, "log", interrupted_log):
            send()
        raise AssertionError("未到达收存事务中断点")
    if stage == "pending":
        with closing(Broker(home, event)) as b:
            m = b.meta()
            require(
                m["phase"] == "confirmed"
                and m["submission_pending"]["wire"] == digest(data["answer"])
                and b.status()["submission_pending"] == m["submission_pending"]
                and b.status()["events"].count("submission_reserved") == 1
                and "stored" not in b.status()["events"],
                "未保留原预约",
            )
        conflict = dict(
            data["answer"], rows=[dict(data["answer"]["rows"][0], notes=["中断后替换校记"])]
        )
        with TestCase().assertRaisesRegex(ValueError, "原预约冲突"):
            send(answer=conflict)
        path = lab.ROOT / "extensions" / ".local05" / ("candidate-" + event + ".json")
        with changed(path):
            path.write_bytes(encode(dict(load(path), enabled=False)).encode())
            with TestCase().assertRaisesRegex(ValueError, "摘要不符"):
                send()
        return dict(
            pending=m["submission_pending"],
            file=volume05._stamp(target) if target.exists() else None,
            conflict="rejected",
            revoked="rejected",
            event=event,
        )
    require(stage == "deliver-body", "未知收件步骤")
    result = send()
    require(result["status"] == "stored", "原提交未收存")
    stamp = volume05._stamp(target)
    require(send() == dict(status="duplicate", candidate=result["candidate"]), "重复提交未识别")
    replacement = dict(data["answer"], rows=[dict(data["answer"]["rows"][0], notes=["另一稿"])])
    with TestCase().assertRaisesRegex(ValueError, "冲突结果"):
        send(answer=replacement)
    require(
        volume05._stamp(target) == stamp and stamp[0] == digest(data["answer"]["rows"][0]),
        "稿件被替换",
    )
    if host == "codex":
        with patch.object(sim, "TURN", t["turn"]):
            append(transcript, sim.execution(encode(result)), sim.event("task_complete"))
    else:
        step = t["step"]
        append(
            transcript,
            sim.step(step + 2, "GENERIC", content=encode(result), exit_code=0),
            sim.ag_final(step + 3),
        )
    with closing(Broker(home, event)) as b:
        m = b.meta()
        events = b.status()["events"]
        require(
            events.count("claimed")
            == events.count("submission_reserved")
            == events.count("stored")
            == 1
            and m["submission_receipt"]["grant"] == t["permit"]
            and m["answer"]["rows"][0]["file"] == target.name
            and m["candidate"] == digest(m["answer"]) == result["candidate"]
            and "submission_pending" not in m,
            "原稿内容或收件次数不符",
        )
        record = matrix.observe(
            b,
            n,
            "returned-load.json"
            if t["expected"] == "candidate-1.json" and n == 1
            else "simulated-load.json",
        )
    require(bridge.reconcile(home, event)["status"] == "review", "未进入独立审校")
    raw = lab.ordinary(transcript).read_bytes()
    return dict(
        event=event,
        host=host,
        thread=sim.TARGET,
        ack=m["ack"],
        attempt=m["schedule_attempt"],
        prefix=dict(size=len(raw), sha256=sha256(raw).hexdigest()),
        stored=m["submission_receipt"],
        answer=m["answer"],
        load=record,
        rejected=t["rejected"] + ["conflict"],
        replay="duplicate",
        stamp=stamp,
    )


def action(root, home, p, host, transcript):
    if p["stage"] == "open":
        return open_order(root, home, p, host, transcript)
    if p["stage"] in ("before", "after", "pending", "deliver-body"):
        return submit(home, p, host, transcript)
    return operator(root, home, p, host, transcript)


class Trial(matrix.Trial):
    draft = "receive_draft"
    worker_code = "from verification.receive05 import matrix,action;matrix.worker(action)"

    def __init__(self, parent, label):
        self.records = []
        super().__init__(parent, label)

    def step(self, stage, n=1, **packet):
        if stage != "submit":
            return super().step(stage, n, **packet)
        t = self.step("open", n, **packet)
        checkpoints = []
        if n == 2:
            for cut, code in (("before", EXIT_BEFORE), ("after", EXIT_AFTER)):
                self.step(cut, n, ticket=t, exit_code=code)
                wait = self.step("next", n)
                require(wait["action"] == "reconcile" and wait["event"] == t["event"], "中断后换单")
                status = self.step("pending", n, ticket=t)
                require(bool(status["file"]) == (cut == "after"), "中断位置错误")
                checkpoints.append(dict(status, exit=code))
        report = self.step("deliver-body", n, ticket=t)
        if checkpoints:
            require(
                report["stamp"] == checkpoints[-1]["file"]
                and all(c["pending"] == report["stored"] for c in checkpoints),
                "中断后重写原件",
            )
        self.records.append(dict(report, checkpoints=checkpoints))
        return dict(
            bytes=report["answer"]["rows"][0]["bytes"], receipt=report["stored"]["candidate"]
        )

    def begin(self, n):
        return reuse05.Project.begin(self, n)


def exercise(root):
    require(
        root.name.startswith("project05-")
        and root.parent == Path(gettempdir())
        and not any(lab.ordinary(root, directory=True).iterdir()),
        "仅允许全新临时目录",
    )
    control = root / "controls"
    control.mkdir()
    paused = Trial(control, "forward")
    _, event = volume05.offer(paused, 1)
    stop = paused.step("open", event=event, paragraphs=paused.texts[:2], pause=True)
    reuse05.save(control / "trace.json", stop)
    print("paused", flush=True)
    for label in ("forward", "reverse"):
        trial = Trial(root, label)
        for n in range(1, 4):
            pending = trial.begin(n)
            trial.accept(pending)
            if n == 1:
                prior = pending["history"][0]["event"]
                file = trial.root / "batch-0001" / f"native05-{prior}.sqlite3"
                with changed(file):
                    with closing(sqlite3.connect(file)) as db:
                        with db:
                            count = db.execute(
                                "DELETE FROM delivery WHERE kind='submission_reserved'"
                            ).rowcount
                            require(count == 1, "原退修单缺少正文回执")
                    trial.reject("lost-reservation", "正文收存证据不符", "next")
            print(label, n, "accepted", flush=True)
        trial.finish()
        require(trial.step("next")["project_complete"], "不能重开结案")
        reuse05.save(trial.root / "submissions.json", dict(entries=trial.records))
        print(label, "closed", flush=True)


def run(folder):
    exercise(folder)
    from verification.receive_readback05 import compare

    proof = compare(folder)
    reuse05.save(folder / "trace.json", proof)
    print(encode(dict(mode=proof["mode"], real_verified=False, trace=digest(proof))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true")
    if parser.parse_args().keep:
        folder = Path(mkdtemp(prefix="project05-"))
        print(folder, flush=True)
        run(folder)
    else:
        with TemporaryDirectory(prefix="project05-") as temp:
            run(Path(temp))
