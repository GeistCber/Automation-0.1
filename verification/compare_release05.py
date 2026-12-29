"""Compare the exact 04 archive with a private copy of the current checkout, offline."""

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


BASELINE = "d03180bef1f617a4eef10b93340684dc838b10d4f113349899dac72bf0af1582"
ROOT = Path(__file__).resolve().parents[1]


def exercise(lab, mode):
    # Imported only in the child. All fixture code and production imports come
    # from this child's installation. The checked-out script records observations.
    from jobs.edition import adapter
    from kernel03.graph import digest, load
    from pull05 import bridge, scheduler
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
        t.first = mode
        t.home, t.client = lab / "work", lab / "client"
        t.codex = lab / "codex.jsonl"
        t.ag = lab / spec.AG / ".system_generated" / "logs" / "transcript.jsonl"
        checkpoint = t.client / "config" / "translation" / "checkpoint.json"
        stack.enter_context(patch.object(adapter, "CHECKPOINT", checkpoint))
        stack.enter_context(patch.object(bridge, "_codex", return_value=t.codex))
        stack.enter_context(patch.object(bridge, "_sidecar", return_value=t.ag))
        stack.enter_context(patch.object(bridge.hook, "registered_stop", return_value=True))
        t.signal = stack.enter_context(patch.object(bridge, "signal", return_value="pending"))
        stack.enter_context(patch.object(adapter, "uid", side_effect=["6" * 32, "7" * 32]))
        _, t.rows, t.pairs, _ = spec.material()
        t.history = adapter._history(t.home, t.pairs)
        t.definition = load(spec.SAMPLES / "edition-plan.json")
        with scheduler.Scheduler(t.home) as queue:
            t.assertEqual(queue.get(t.first)["state"], "pending")
            t.assertFalse(queue.box.attempts(t.first))
            for thread in (spec.sim.TARGET, spec.AG):
                queue.presence(thread, "online", ttl=300)
        t.assertEqual(t.schedule(), t.first)
        stack.enter_context(
            patch("pull05.events.uuid4", side_effect=[UUID(int=n) for n in range(900, 1500)])
        )
        child, parent = t.first_batch(interrupt=True)
        t.second_batch(child, parent, interrupt=True)
    return trace


def run(root, lab, mode):
    code = (
        "import sys,runpy,json,pathlib;sys.path.insert(0,str(pathlib.Path.cwd()));"
        "worker=runpy.run_path(sys.argv[1])['exercise'];"
        "print(json.dumps(worker(pathlib.Path(sys.argv[2]),sys.argv[3])))"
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
            ],
            cwd=root,
            env={k: v for k, v in os.environ.items() if k.upper() in keep},
            timeout=180,
        )
    )


def compare(archive):
    data = archive.read_bytes()
    if sha256(data).hexdigest() != BASELINE:
        raise ValueError("不是已核对的 04 号归档，未运行")
    with TemporaryDirectory() as tmp:
        parent = Path(tmp).resolve()
        old, new = parent / "original", parent / "current"
        with ZipFile(io.BytesIO(data)) as package:
            package.extractall(old)
        for name in (
            "actions04",
            "adapters",
            "automation",
            "extensions",
            "jobs",
            "kernel",
            "kernel03",
            "pull05",
            "config",
            "verification",
        ):
            shutil.copytree(
                ROOT / name, new / name, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3*")
            )
        for script in ROOT.glob("*.py"):
            shutil.copyfile(script, new / script.name)
        expected = None
        for label, start, finish in (
            ("control", old, old),
            ("upgrade", old, new),
            ("fresh", new, new),
        ):
            lab = parent / label
            event = run(start, lab, "prepare")
            trace = run(finish, lab, event)
            if expected is None:
                expected = trace
            if trace != expected:
                changed = [a[0] for a, b in zip(expected, trace) if a != b]
                raise ValueError(f"{label} 差异 {changed}，记录数 {len(trace)} / {len(expected)}")
        return {
            "records": len(expected),
            "work": [x[1:] for x in expected if x[0] == "work"],
            "matched": True,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(compare(parser.parse_args().archive)))
