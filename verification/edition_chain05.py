"""Local control only. Two synthetic clients, no model, desktop, network or publication."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

from kernel03.graph import load, require
from pull05 import bridge, plan, relay, scheduler, mcp
from pull05.broker import Broker
from pull05.exercise import receive, SAMPLES
from verification import test_native_proof05 as sim
from verification.compare_d05405 import compare, AT, AUX, BLAEU, BOOK

AG = "44444444-4444-4444-8444-444444444444"


def replay_answer(request):
    """Use the existing auxiliary reading only as a control. Never use the reference chapters."""
    msg = json.loads(request["work"].splitlines()[-1])
    lines = {r["line"]: r["chinese"] for r in msg["pairs"]}
    rows = []
    for material in msg["rows"]:
        n = material["paragraph"]
        text = re.sub("〔PA[0-9]+〕", "", "".join(lines[x] for x in material["lines"]))
        rows.append(
            dict(
                paragraph=n,
                translation=text,
                latin=material["latin"][1:19],
                note="辅助行对照样本，未进行独立翻译或语义验收。",
                issue="编号待核" if n == 87 else "",
            )
        )
    return {"batch": msg["batch"], "attempt": msg["attempt"], "rows": rows}


def append(path, *rows):
    with path.open("ab") as f:
        for row in rows:
            f.write(sim.line(row))


def exercise(home, reference):
    result = {"mode": "临时库和合成会话，仅检验流程。未独立翻译，人工决定为模拟。", "phases": []}
    with TemporaryDirectory(prefix="edition-sim-") as tmp:
        root = Path(tmp).resolve()
        h = root / "work"
        ref = root / "reference"
        h.mkdir()

        def copy(src, dst):
            require(
                src.is_file() and src.resolve() == src and src.stat().st_nlink == 1, "仅限副本材料"
            )
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)

        for rel in (AT, AUX, BLAEU, BOOK / "book.json", BOOK / "book-合并台账.json"):
            copy(reference / rel, ref / rel)
        for rel in (AT, AUX, BOOK / "book.json"):
            copy(home / "哲学著作首版中译" / rel, h / "哲学著作首版中译" / rel)
        for name in ("checkpoint-02.sqlite3", "prior-04.sqlite3"):
            copy(home / name, h / name)
        d = load(SAMPLES / "edition-plan.json")
        plan.install(h, d)
        for who, thread in (("codex", sim.TARGET), ("antigravity", AG)):
            plan.bind(h, who, thread, h)
        e = relay.schedule(h, "synthetic", d["name"], "codex", sim.TARGET, "external")
        require(scheduler.run_once(h)[0]["status"] == "offline", "离线时不应发出")
        raw = []
        previous = last = None
        for idx, (who, thread) in enumerate((("codex", sim.TARGET), ("antigravity", AG))):
            with scheduler.Scheduler(h) as q:
                q.presence(thread, "online")
            if not idx:
                file = root / "codex.jsonl"
                append(
                    file,
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": thread,
                            "originator": "Codex Desktop",
                            "model_provider": "openai",
                        },
                    },
                )
                with patch.object(bridge, "_codex", return_value=file):
                    job = bridge.pump(h, who, thread, source=sim.SOURCE)
                require(job["event"] == e, "通知错单")
                append(file, sim.START, sim.message(job["message"]))
            else:
                file = root / AG / ".system_generated" / "logs" / "transcript.jsonl"
                file.parent.mkdir(parents=True)
                append(file, sim.ag_final(9, "测试历史"))
                with (
                    patch.object(bridge, "_sidecar", return_value=file),
                    patch.object(bridge.hook, "registered_stop", return_value=True),
                    patch.object(bridge, "signal", return_value="pending") as emit,
                ):
                    job = bridge.pump(h, who, thread)
                    emit.assert_called_once_with(h, "native/" + e + "/1")
                    prompt = bridge.consume(h, thread, "native/" + e + "/1")
                append(file, sim.ag_message(prompt=prompt), sim.ag_call())
            require(bridge.pump(h, who, thread)["status"] == "pending_or_unmatched", "不能重复发送")
            with closing(Broker(h, e)) as b:
                token, confirm = receive(b)
                reply = confirm()
                if idx:
                    require(
                        previous is not None
                        and last is not None
                        and reply["predecessor"]["receipt"] == previous
                        and reply["predecessor"]["last_paragraph"] == last,
                        "前序成果缺失",
                    )
                answer = replay_answer(reply)
                raw += answer["rows"]
                if idx:
                    # Synthetic page boundary for transaction coverage.
                    # Never count this as a translation result.
                    row = answer["rows"][-1]
                    row["translation"] = row["translation"].replace(
                        "辨别真假", '辨别<m pdf="278" print="248"/>真假'
                    )
                    require('pdf="278"' in row["translation"], "辅助文本边界有变")
                saved = mcp.call(
                    lambda name, args: b.handle(name, args, who, thread),
                    "submit",
                    {"event": e, "token": token, "answer": answer},
                )
                require(b.meta()["claims"] == 1, "重复领取")
                require(
                    bridge.reconcile(h, e)["status"] == "pending_or_unmatched",
                    "原窗未结束，禁止提前验收",
                )
            candidate = saved["candidate"]
            if idx:
                append(
                    file,
                    sim.step(12, "GENERIC", content=sim.receipt(candidate), exit_code=0),
                    sim.ag_final(),
                )
            else:
                append(file, sim.execution(sim.receipt(candidate)), sim.DONE)
            require(bridge.reconcile(h, e)["status"] == "review", "模拟原窗验证失败")
            with closing(Broker(h, e)) as b:
                require(b.meta()["comparison"], "对照摘要缺失")
                b.decide(b.rt.state()["entry"], "approve")
            record = bridge.close_batch(h, e, candidate)
            again = bridge.close_batch(h, e, candidate)
            require(
                record["status"] == "merged"
                and again["status"] == "duplicate"
                and record["next"] == again["next"],
                "重复合入或后继变化",
            )
            with closing(Broker(h, e)) as b:
                result["phases"].append(
                    {
                        "batch": record["batch"],
                        "trigger": "result" if idx else "external",
                        "merge": record["status"],
                        "replay": again["status"],
                        "state": record["state"],
                        "cursor": b.sql.execute(
                            "SELECT last,next FROM stops.copy_cursor"
                        ).fetchone(),
                    }
                )
                require(
                    b.sql.execute("SELECT count(*) FROM stops.copy_paragraphs").fetchone()[0]
                    == 2 * (idx + 1),
                    "副本段数不符",
                )
            previous = record["receipt"]
            last = answer["rows"][-1]["translation"]
            e = record["next"]
        require(e is None, "不应自动越过已授权的四段")
        raw[-1]["translation"] = raw[-1]["translation"].replace('<m pdf="278" print="248"/>', "")
        control = compare(ref, raw)
        result["auxiliary_control"] = {
            "description": "辅助稿原段拼接与正式稿的字面比对，已移除 PA 页标，未插入 AT 页标",
            "body_exact": control["summary"]["body_exact"],
            "page_markers_equal": control["summary"]["marker_order"],
            "issues87": {
                k: v
                for k, v in control["rows"][-1]["issue"].items()
                if k in ("ocr_unclear", "blaeu_number_5", "formal_correction", "candidate_number_5")
            },
            "paragraphs": [
                [r["paragraph"], r["footnote_counts"], r["terms"]] for r in control["rows"]
            ],
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(exercise(args.home.absolute(), args.reference.absolute()), ensure_ascii=False))
