"""Re-read a retained P6 simulation in place. No plug-in imports from the trial, no host calls."""

import argparse
from pathlib import Path
import re
from types import SimpleNamespace

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode, require
from pull05 import messages, native_proof
from verification.host_matrix05 import ROUTES, TARGETS, compare
from verification.translation_skills05 import SHA


def _mailbox(e, event, thread, attempt):
    # Local take() reserves a distinct ticket. Its raw state is not a scheduler verdict.
    with e.database("scheduler05.sqlite3") as db:
        events = db.execute("SELECT event,attempt,payload,state FROM wake_events").fetchall()
        require(
            len(events) == 1
            and events[0][:2] == (event, attempt)
            and events[0][3] == "delivered"
            and db.execute("SELECT event,attempt,outcome FROM wake_attempts").fetchall()
            == [(event, attempt, "delivered")]
            and not db.execute("SELECT 1 FROM slots").fetchone(),
            "调度尝试未核清",
        )
        payload = parse(events[0][2])["data"]
    with e.database("inbox05.sqlite3") as db:
        rows = db.execute(
            "SELECT event,key,trigger,payload,state,attempt FROM wake_events"
        ).fetchall()
        require(
            len(rows) == 1
            and rows[0][:3] == (event, "scheduled/" + event, "manual")
            and parse(rows[0][3]) == payload
            and payload["thread"] == thread
            and rows[0][4] == "uncertain"
            and rows[0][5]
            and rows[0][5] != attempt
            and db.execute("SELECT event,attempt,outcome FROM wake_attempts").fetchall()
            == [(event, rows[0][5], None)]
            and db.execute("SELECT thread,event FROM occupied").fetchall() == [(thread, event)],
            "本机收件占位、原调度或目标不符",
        )


def order(folder, host, row, release):
    """Only open the known synthetic transcript, never any path supplied by a work order."""
    event, n, mail = row["event"], row["sequence"], row["mail"]
    require(
        re.fullmatch("[a-f0-9]{32}", event) and type(n) is int and 1 <= n <= 3, "事件或序号不符"
    )
    home = folder / f"batch-{n:04d}"
    e = Evidence(home)
    thread = TARGETS[host]
    log = (
        "synthetic.jsonl"
        if host == "codex"
        else thread + "/.system_generated/logs/transcript.jsonl"
    )
    path = e.path(log)
    with e.database(f"native05-{event}.sqlite3") as db:
        binding = parse(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
        rows = db.execute("SELECT kind,detail FROM delivery ORDER BY seq").fetchall()
    link = binding["native_link"]
    candidate = row["seal"]["candidate"]
    require(
        link["path"] == str(path)
        and link["thread"] == binding["thread"] == thread
        and link["host"] == binding["host"] == host
        and link["attempt"] == mail["attempt"]
        and link["generation"] == binding["generation"] == binding["claims"] == 1
        and binding["event"] == event
        and binding["phase"] == "closed"
        and binding["candidate"] == digest(binding["answer"]) == candidate
        and binding["merged"] == row["seal"]["receipt"]
        and binding["ack"] == mail["ack"]
        and binding["skill_receipt"] == mail["load"]
        and row["vote"]["review"] == digest(binding["formal_review"])
        and binding["formal_review"]["verdict"] == "pass"
        and row["vote"]["candidate"] == candidate
        and row["vote"]["target"] == binding["comparison"],
        "原单、宿主、候选或审批不符",
    )
    prompt = messages.packet(SimpleNamespace(home=home), binding)
    require(
        native_proof.observe(link, prompt, candidate) == binding["turn"] == mail["load"]["turn"],
        "非原会话本轮",
    )
    kinds = [k for k, _ in rows]
    expected = [
        "notification",
        "native_outbox",
        "native_observed",
        "claimed",
        "confirmed",
        "stored",
        "native_receipt_verified",
        "skill_loaded",
        "verified",
        "formal_review",
        "decision",
        "merged",
        "formal_delivery",
    ]
    require([k for k in kinds if k in expected] == expected, "缺少或重复收件、审批、交付回执")
    details = {k: parse(raw) for k, raw in rows if k in expected}
    _mailbox(e, event, thread, mail["attempt"])
    require(
        details["notification"]
        == dict(status="mailbox", event=event, generation=1, attempt=mail["attempt"])
        and details["confirmed"]["ack"] == digest(mail["ack"])
        and details["skill_loaded"] == mail["load"]
        and details["decision"] == dict(choice="approve", candidate=candidate)
        and details["merged"] == dict(candidate=candidate, receipt=binding["merged"]),
        "工作单流水不符",
    )
    ready = Evidence(folder).document(home.name + ".ready.json")
    with e.database("definitions05.sqlite3") as db:
        require(
            db.execute("SELECT host,thread,workspace FROM routes").fetchall()
            == [(host, thread, str(home))]
            and db.execute("SELECT hash,body FROM plans").fetchall()
            == [(digest(ready), encode(ready))],
            "原绑定或单批定义不符",
        )
    permit = Evidence(folder / "code" / "extensions" / ".local05").document(f"skill-{event}.json")
    require(
        permit
        == dict(
            enabled=True,
            event=event,
            host=host,
            thread=thread,
            package=release,
            plan=digest(ready),
            source=mail["load"]["source"],
            sha256=SHA,
        )
        and digest(dict(permit, enabled=False)) == mail["permit"]
        and mail["load"]["event"] == event
        and mail["load"]["package"] == release
        and mail["load"]["sha256"] == SHA,
        "单次许可或加载来源不符",
    )
    with e.database("stops05.sqlite3") as db:
        require(
            db.execute("SELECT event,candidate,receipt FROM results").fetchall()
            == [(event, candidate, binding["merged"])]
            and db.execute("SELECT count(*) FROM formal_editions").fetchone() == (1,),
            "业务回执或合入次数不符",
        )
    if "exit_code" in mail:
        e.read("interrupted.json", digest({k: v for k, v in mail.items() if k != "load"}))
    e.verify()
    return digest(rows)


def verify(root, pin):
    require(
        root.name.startswith("project05-") and re.fullmatch("[0-9a-f]{64}", pin),
        "仅限指定的合成演练",
    )
    e = Evidence(root)
    trace = e.document("trace.json", pin)
    summary = compare(root)
    proofs = {}
    for label, hosts in ROUTES.items():
        folder = root / ("project05-" + label)
        case = e.document(folder.name + "/trace.json", summary["routes"][label]["trace"])
        proofs[label] = [
            order(folder, host, row, case["scheme"]["release"])
            for host, row in zip(hosts, case["batches"], strict=True)
        ]
    for key in ("triggers", "controls"):
        detail = e.document(key + "/trace.json", trace[key])
        if key == "triggers":
            for host in TARGETS:
                for path, checksum in detail["hosts"][host]["files"].items():
                    e.read(key + "/" + path, checksum)
        summary[key] = trace[key]
    require(encode(summary) == encode(trace), "汇总与分案不符")
    e.verify()
    return dict(mode="synthetic-only", real_verified=False, authorized=False, proofs=proofs)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", required=True, type=Path)
    cli.add_argument("--pin", required=True)
    print(encode(verify(**vars(cli.parse_args()))))
