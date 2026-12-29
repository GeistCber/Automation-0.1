"""Compare a verified archive with a private copy of this checkout, offline."""

import argparse
from contextlib import ExitStack, closing, nullcontext
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID
from zipfile import ZipFile


BASELINES = {
    "d03180bef1f617a4eef10b93340684dc838b10d4f113349899dac72bf0af1582": "04",
    "6927fd52551a09c2073761344b8d5746043d645508c3d7a3fec1fb8c8397054d": "05",
    "c34f7bce46a38a2043629e62e42b3be07563aa1f46b98b42bfc5f1a181e79a29": "06",
    "3a1ce271ba4eac3c4b65ec2e4ec1b9ec40a7f4a36093f9c6e29cae60f3339c2b": "07",
}
ROOT = Path(__file__).resolve().parents[1]


def exercise(lab, mode, event):
    # Imported only in the child. All fixture code and production imports come
    # from this child's installation. The checked-out script records observations.
    from jobs.edition import adapter
    from kernel03.graph import digest, load
    from pull05 import bridge, ownership, scheduler
    from pull05.broker import Broker
    from verification import test_edition_restart05 as spec

    trace = []
    original = spec.write_history
    base = lab.parent / "control" / "work"

    def history(home, pairs):
        if home == base:
            return original(home, pairs)
        for name in ("prior-04.sqlite3", "checkpoint-02.sqlite3"):
            shutil.copyfile(base / name, home / name)
        return adapter._history(home, pairs)

    class Flow(spec.EditionRestartTests):
        def deliver(self, event, generation=1):
            super().deliver(event, generation)
            with closing(Broker(self.home, event)) as broker:
                m = broker.meta()
                text = bridge.packet(broker, m)
                self.assertEqual(digest(text), m["native_link"]["prompt_hash"])
                text = text.replace(self.home.as_posix(), "<copy>")
                trace.append(["notice", digest(text.replace(Path.cwd().as_posix(), "<install>"))])

        def agent(self, name, *, legacy=False, error=None, **args):
            reply = super().agent(name, legacy=legacy, error=error, **args)
            if not error:
                trace.append([name, digest({k: v for k, v in reply.items() if k != "token"})])
                if name == "confirm":
                    work = reply["work"].encode()
                    trace.append(["work", len(work), sha256(work).hexdigest()])
            return reply

        def check_copy(self, answer, candidate, receipt):
            super().check_copy(answer, candidate, receipt)
            with closing(Broker(self.home, self.event)) as b:
                facts = b.rt.state()["facts"]
                for key in ("proof", "reviewed_hash", "decision"):
                    trace.append([key, digest(facts[key])])
                trace.append(["comparison", b.meta()["comparison"]])
                trace.append(["merged", candidate, receipt])
                for table in ("copy_cursor", "copy_paragraphs"):
                    rows = b.sql.execute(
                        "SELECT * FROM stops." + table + " ORDER BY 1,2"
                    ).fetchall()
                    trace.append([table, digest(rows)])

    t = Flow()
    with ExitStack() as stack:
        stack.callback(t.doCleanups)
        if mode == "prepare":
            lab.mkdir()
            stack.enter_context(
                patch.object(spec, "TemporaryDirectory", return_value=nullcontext(lab))
            )
            stack.enter_context(patch.object(spec, "write_history", history))
            stack.enter_context(
                patch("pull05.events.uuid4", side_effect=[UUID(int=n) for n in range(11, 90)])
            )
            t.setUp()
            return t.schedule()
        t.first = event
        t.home, t.client = lab / "work", lab / "client"
        t.codex = lab / "codex.jsonl"
        t.ag = lab / spec.AG / ".system_generated" / "logs" / "transcript.jsonl"
        checkpoint = t.client / "config" / "translation" / "checkpoint.json"
        stack.enter_context(patch.object(adapter, "CHECKPOINT", checkpoint))
        stack.enter_context(patch.object(bridge, "_codex", return_value=t.codex))
        stack.enter_context(patch.object(bridge, "_sidecar", return_value=t.ag))
        stack.enter_context(patch.object(bridge.hook, "registered_stop", return_value=True))
        t.signal = stack.enter_context(patch.object(bridge, "signal", return_value="pending"))
        continuing = mode == "second"
        ids = ["7" * 32] if continuing else ["6" * 32, "7" * 32]
        stack.enter_context(patch.object(adapter, "uid", side_effect=ids))
        _, t.rows, t.pairs, _ = spec.material()
        t.history = adapter._history(t.home, t.pairs)
        t.definition = load(spec.SAMPLES / "edition-plan.json")
        with scheduler.Scheduler(t.home) as queue:
            root = queue.get(t.first)
            pending = root["child"] if continuing else t.first
            t.assertEqual(queue.get(pending)["state"], "pending")
            t.assertFalse(queue.box.attempts(pending))
            for thread in (spec.sim.TARGET, spec.AG):
                queue.presence(thread, "online", ttl=300)
        if not continuing:
            t.assertEqual(t.schedule(), t.first)
        start = 1500 if continuing else 900
        stack.enter_context(
            patch(
                "pull05.events.uuid4", side_effect=[UUID(int=n) for n in range(start, start + 600)]
            )
        )
        if continuing:
            # No old process, candidate or handoff survives in memory. Rebuild only
            # the test expectation. The application resolves its own queued work.
            child = pending
            with closing(Broker(t.home, t.first)) as b:
                b.audit()
                saved = ownership.result(b)
                t.assertEqual(root["decision"]["outcome"], "accepted")
                t.assertEqual(root["decision"]["evidence"], saved["receipt"])
                answer = saved["answer"]
                parent = {
                    "event": t.first,
                    "host": "codex",
                    "batch": answer["batch"],
                    "candidate": digest(answer),
                    "receipt": saved["receipt"],
                    "last_paragraph": answer["rows"][-1]["translation"],
                }
        else:
            child, parent = t.first_batch(interrupt=True)
        if mode != "first":
            t.second_batch(child, parent, interrupt=True)
    return trace


def run(root, lab, mode, event=""):
    code = (
        "import sys,runpy,json,pathlib;sys.path.insert(0,str(pathlib.Path.cwd()));"
        "worker=runpy.run_path(sys.argv[1])['exercise'];"
        "print(json.dumps(worker(pathlib.Path(sys.argv[2]),sys.argv[3],sys.argv[4])))"
    )
    keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "PATHEXT"}
    return json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-X",
                "utf8",
                "-c",
                code,
                Path(__file__).resolve(),
                lab,
                mode,
                event,
            ],
            cwd=root,
            env={k: v for k, v in os.environ.items() if k.upper() in keep},
            timeout=180,
        )
    )


def copy_checkout(new):
    # Only importable source directories and the offline fixture's packaged resources.
    # The private work databases and checkpoint are created by the test, never copied.
    files = {
        "main.py",
        "automation05.py",
        "config/__init__.py",
        "config/translation/automation.json",
        "config/translation/lifecycle.json",
        "extensions/native05.json",
        "extensions/business05/edition-flow.json",
        "extensions/business05/edition-plan.json",
        "extensions/actions04/human.review/run.py",
        "extensions/actions04/human.review/manifest.json",
        "extensions/book-translation/1.0.0/manifest.json",
    }
    for name in (
        "actions04",
        "adapters",
        "automation",
        "automation/releases",
        "jobs",
        "jobs/edition",
        "jobs/inventory",
        "kernel",
        "kernel03",
        "pull05",
        "verification",
    ):
        folder = ROOT / name
        if folder.resolve(strict=True) != folder:
            raise ValueError("源码目录不能使用链接")
        files.update(p.relative_to(ROOT).as_posix() for p in folder.glob("*.py"))
    for name in sorted(files):
        src = ROOT / name
        if src.resolve(strict=True) != src or not src.is_file() or src.stat().st_nlink != 1:
            raise ValueError("只允许复制项目内独立的源码和样例文件")
        (new / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, new / name)


def compare(archive):
    data = archive.read_bytes()
    baseline = BASELINES.get(sha256(data).hexdigest())
    if not baseline:
        raise ValueError("不是已核对的工程归档，未运行")
    with TemporaryDirectory() as tmp:
        parent = Path(tmp).resolve()
        old, new = parent / "original", parent / "current"
        with ZipFile(io.BytesIO(data)) as package:
            package.extractall(old)
        copy_checkout(new)
        expected = None
        scenarios = []
        for label, start, first, second in (
            ("control", old, old, old),
            ("upgrade", old, new, new),
            ("between_batches", old, old, new),
            ("fresh", new, new, new),
        ):
            lab = parent / label
            event = run(start, lab, "prepare")
            if first == second:
                trace = run(first, lab, "both", event)
            else:
                trace = run(first, lab, "first", event) + run(second, lab, "second", event)
            if expected is None:
                expected = trace
            if trace != expected:
                changed = [a[0] for a, b in zip(expected, trace) if a != b]
                raise ValueError(f"{label} 差异 {changed}，记录数 {len(trace)} / {len(expected)}")
            scenarios.append(label)
        return {
            "baseline": baseline,
            "scenarios": scenarios,
            "records": len(expected),
            "work": [x[1:] for x in expected if x[0] == "work"],
            "matched": True,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(compare(parser.parse_args().archive)))
