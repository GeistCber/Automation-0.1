"""Read only the fixed synthetic receipt fixtures, with no agent or package execution."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from types import SimpleNamespace
from zipfile import ZipFile

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode, require
from pull05 import messages, native_proof
from verification.host_matrix05 import TARGETS, ROUTES, inputs
from verification.host_evidence05 import route_facts
from verification.translation_skills05 import SHA


def order(folder, n, host, release, report, returned):
    event = report["event"]
    require(re.fullmatch("[0-9a-f]{32}", event), "未知事件")
    home = folder / f"batch-{n:04d}"
    e = Evidence(home)
    batch = e.document("batch.json")
    thread = TARGETS[host]
    log = (
        "synthetic.jsonl"
        if host == "codex"
        else thread + "/.system_generated/logs/transcript.jsonl"
    )
    with e.database(f"native05-{event}.sqlite3") as db:
        m = parse(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
        rows = db.execute("SELECT kind,detail FROM delivery ORDER BY seq").fetchall()
    link = m["native_link"]
    answer = m["answer"]
    (row,) = answer["rows"]
    name = "candidate-2.json" if n == 1 and not returned else "candidate-1.json"
    doc = e.document(name, row["sha256"])
    permit = Evidence(folder / "code/extensions/.local05").document(f"candidate-{event}.json")
    load = report["load"]
    e.read("returned-load.json" if returned else "simulated-load.json", load["record_sha256"])
    candidate = digest(answer)
    wire = dict(attempt=answer["attempt"], batch=batch["batch"], manifest=digest(batch), rows=[doc])
    expected = dict(
        wire=digest(wire),
        candidate=candidate,
        document=digest(doc),
        grant=digest(permit),
        attempt=answer["attempt"],
        turn=link["turn"],
    )
    require(
        m["event"] == event == permit["event"] == load["event"]
        and permit["enabled"] is True
        and permit["action"] == "receive_candidate"
        and permit["package"] == release == load["package"]
        and permit["workspace"] == digest(str(home))
        and permit["dispatch"] == link["attempt"] == report["attempt"] == m["schedule_attempt"]
        and permit["ack"] == digest(report["ack"]) == digest(m["ack"])
        and permit["work"] == load["work"]
        and permit["turn"] == m["turn"] == link["turn"] == load["turn"]
        and permit["generation"] == m["generation"] == link["generation"] == m["claims"] == 1
        and permit["batch"] == answer["batch"] == batch["batch"]
        and permit["manifest"] == digest(batch)
        and permit["attempt"] == answer["attempt"]
        and len(encode(wire).encode()) <= permit["limit"]
        and thread == m["thread"] == link["thread"] == permit["thread"] == report["thread"]
        and host == m["host"] == link["host"] == permit["host"] == report["host"]
        and link["path"] == str(e.path(log))
        and m["skill_receipt"] == load
        and load["sha256"] == SHA
        and m["phase"] == "closed"
        and "submission_pending" not in m
        and m["submission_receipt"] == report["stored"] == expected
        and answer == report["answer"]
        and m["candidate"] == candidate
        and row["file"] == name
        and row["bytes"] == len(encode(doc).encode())
        and row["segments"] == [sha256(p.encode()).hexdigest() for p in doc["paragraphs"]]
        and report["replay"] == "duplicate"
        and "conflict" in report["rejected"],
        "绑定、正文、加载或收存证据不符",
    )
    raw = e.read(log)
    prefix = report["prefix"]
    size = prefix["size"]
    require(
        0 < size <= len(raw)
        and sha256(raw[:size]).hexdigest() == prefix["sha256"]
        and (size < len(raw)) == returned,
        "退回或收存时的模拟记录前缀不符",
    )
    if not returned:
        prompt = messages.packet(SimpleNamespace(home=home), m)
        require(
            native_proof.observe(link, prompt, candidate) == link["turn"], "本批末次交稿非原轮次"
        )
    kinds = [k for k, _ in rows]
    chain = [
        "claimed",
        "submission_reserved",
        "stored",
        "native_receipt_verified",
        "skill_loaded",
        "verified",
        "formal_review",
        "decision",
        "merged",
        "formal_delivery",
    ]
    detail = {k: parse(d) for k, d in rows if k in chain}
    require(
        [k for k in kinds if k in chain] == (chain[:-2] if returned else chain)
        and kinds.count("confirmed") == 1 + (n == 2)
        and detail["submission_reserved"] == expected
        and detail["stored"]["candidate"] == candidate
        and detail["native_receipt_verified"] == dict(turn=link["turn"], candidate=candidate)
        and detail["skill_loaded"] == load
        and detail["formal_review"]["verdict"] == ("return" if returned else "pass")
        and detail["decision"]
        == dict(choice="reject" if returned else "approve", candidate=candidate)
        and bool(m.get("merged")) != returned,
        "收存、退修、决定或交付次数不符",
    )
    cuts = report["checkpoints"]
    if n == 2:
        require(
            [c["exit"] for c in cuts] == [81, 82]
            and cuts[0]["file"] is None
            and cuts[1]["file"] == report["stamp"]
            and report["stamp"][0] == digest(doc)
            and all(
                c["pending"] == expected
                and c["event"] == event
                and c["revoked"] == c["conflict"] == "rejected"
                for c in cuts
            )
            and m["correction"]["attempt"] == permit["attempt"]
            and {"old-permit", "retired-token", "retagged-draft"} <= set(report["rejected"]),
            "中断或纠正后原单未核清",
        )
    else:
        require(not cuts, "中断位置不符")
    if not returned:
        seal = Evidence(folder).document(home.name + ".accepted.json")
        with e.database("stops05.sqlite3") as db:
            require(
                seal["event"] == event
                and seal["receipt"] == m["merged"]
                and seal["candidate"] == candidate
                and db.execute("SELECT event,candidate,receipt FROM results").fetchall()
                == [(event, candidate, m["merged"])]
                and db.execute("SELECT count(*) FROM formal_editions").fetchone() == (1,),
                "批准合入或正式底稿不唯一",
            )
    e.verify()
    return digest(rows)


def compare(root):
    require(root.name.startswith("project05-"), "仅供合成演练")
    control = Evidence(root / "controls")
    stop = control.document("trace.json")
    require(
        stop["status"]["phase"] == "paused"
        and not stop["status"]["lease_active"]
        and {"linked-destination", "paused", "changed-turn"} <= set(stop["rejected"]),
        "暂停或链接拒绝缺证",
    )
    test = Evidence(root / "controls/project05-forward/batch-0001")
    require(
        re.fullmatch("[0-9a-f]{32}", stop["event"]) and test.read("link-test.dat") == b"unchanged",
        "拒绝样本错位",
    )
    with test.database("native05-" + stop["event"] + ".sqlite3") as db:
        m = parse(db.execute("SELECT body FROM binding WHERE one=1").fetchone()[0])
        require(
            m["phase"] == "paused"
            and not m["lease"]
            and not db.execute(
                "SELECT 1 FROM delivery WHERE kind IN ('submission_reserved','stored')"
            ).fetchone(),
            "暂停仍能写入",
        )
    routes = {}
    outputs = None
    seen = set()
    for label in ("forward", "reverse"):
        folder = root / ("project05-" + label)
        e = Evidence(folder)
        result = e.document("trace.json")
        submissions = e.document("submissions.json")
        records = submissions["entries"]
        scheme = result["scheme"]
        release = scheme["release"]
        project, charter, route = inputs(label, release)
        require(
            e.document("route.json") == route
            and e.document("project.json") == project
            and e.document("charter.json") == charter
            and scheme["route"] == digest(route)
            and scheme["real_verified"] is False
            and len(records) == 4
            and [x["case"] for x in result["rejected"]] == ["lost-reservation"],
            "合成路线、版本或退修证据不符",
        )
        facts = route_facts(folder, scheme["route"])
        proofs = []
        for n, report, returned in zip(
            (1, 1, 2, 3), records, (True, False, False, False), strict=True
        ):
            event = report["event"]
            batch = result["batches"][n - 1]
            require(
                event not in seen
                and event == (batch["history"][0] if returned else batch)["event"],
                "重复或错配事件",
            )
            seen.add(event)
            proofs.append(order(folder, n, ROUTES[label][n - 1], release, report, returned))
        with ZipFile(BytesIO(e.read("final/archive.zip", facts["archive"]))) as z:
            listing = parse(z.read("manifest.json"))
            require(
                {
                    "route.json",
                    "batch-0001/candidate-1.json",
                    "batch-0001/candidate-2.json",
                    "batch-0002/candidate-1.json",
                    "batch-0003/candidate-1.json",
                }
                <= listing.keys(),
                "缺少路线或收存附件",
            )
        actual = dict(
            release=release,
            files={k: listing["final/" + k] for k in ("book.docx", "book.pdf", "book.epub")},
        )
        if outputs is None:
            outputs = actual
        require(outputs == actual, "前后换端的包或成品不同")
        routes[label] = dict(
            trace=digest(result),
            submissions=digest(submissions),
            records=proofs,
            archive_items=len(listing),
            facts=facts,
        )
        e.verify()
    return dict(
        mode="synthetic-only",
        authorized=False,
        real_verified=False,
        control=digest(stop),
        outputs=outputs,
        routes=routes,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--pin", required=True)
    args = p.parse_args()
    proof = Evidence(args.root).document("trace.json", args.pin)
    require(compare(args.root) == proof, "回读与原记录不符")
    print(encode(dict(mode=proof["mode"], real_verified=False, trace=digest(proof))))
