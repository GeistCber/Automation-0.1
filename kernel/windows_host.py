"""Observe the actual Windows processes at each operation. No process is stopped."""

import csv
import io
import os
from pathlib import Path
import subprocess


def system_command(exe, *args):
    return subprocess.run(
        [str(Path(os.environ["SystemRoot"]) / "System32" / exe), *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=25,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def census():
    run = system_command("tasklist.exe", "/FO", "CSV", "/NH")
    if run.returncode:
        raise RuntimeError("process_census_unavailable")
    rows = csv.reader(io.StringIO(run.stdout.decode("mbcs", errors="replace")))
    running = {int(r[1]): r[0].casefold() for r in rows if len(r) >= 2 and r[1].isdigit()}
    if os.getpid() not in running:
        raise RuntimeError("incomplete_process_census")
    relevant = {
        str(pid): name
        for pid, name in running.items()
        if name in ("codex.exe", "chatgpt.exe", "codexdesktop.exe") or name.startswith("codex-")
    }
    counts = {name: list(relevant.values()).count(name) for name in sorted(set(relevant.values()))}
    return {
        "parent_pid": os.getppid(),
        "parent": running.get(os.getppid()),
        "codex": counts,
        "absent": not relevant,
    }


def disable_task(name):
    if not name.startswith("Automation02-") or not name.replace("-", "").isalnum():
        raise ValueError("unexpected_task_name")
    return system_command("schtasks.exe", "/Change", "/TN", "\\" + name, "/DISABLE").returncode == 0
