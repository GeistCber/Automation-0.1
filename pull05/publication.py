"""Publish only a closed, audited work order. Never repair an old database by overwriting it."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from kernel03.graph import require
from kernel03.runtime import Runtime


class IncompleteOrder(ValueError):
    def __init__(self):
        super().__init__("工作单库不完整，保留原件等待对账，禁止覆盖或重复领取")


def inspect_order(runtime, event):
    """Check the delivery ledger before attaching (or creating) any other database."""
    try:
        row = runtime.db.execute("SELECT body FROM binding WHERE one=1").fetchone()
        ready = runtime.db.execute("SELECT kind FROM delivery ORDER BY seq LIMIT 1").fetchone()
        if not row or ready != ("ready",):
            raise IncompleteOrder()
        meta = json.loads(row[0])
        require(meta["event"] == event, "错库")
        state = runtime.state()
        seed = runtime.inputs(state)
        return meta, state, seed
    except (KeyError, TypeError, json.JSONDecodeError, sqlite3.DatabaseError) as exc:
        if getattr(exc, "sqlite_errorcode", None) in (5, 6):  # SQLITE_BUSY, SQLITE_LOCKED
            raise
        raise IncompleteOrder() from exc


def _publish(source, target):
    if os.name == "nt":
        source.rename(target)  # Windows rename refuses an existing destination.
    else:
        # POSIX rename can replace an existing order. A same-volume link cannot.
        os.link(source, target)
        source.unlink()


@contextmanager
def build(path, event, check_existing):
    """Keep preparation and crash debris outside the native05-*.sqlite3 namespace."""
    with TemporaryDirectory(dir=path.parent, prefix=".build05-") as tmp:
        stage = Path(tmp) / "order.sqlite3"
        with closing(Runtime(stage, create=True)) as db:
            yield db
        with closing(Runtime(stage, readonly=True)) as check:
            check.audit()
            m, state, _ = inspect_order(check, event)
            require(
                m["phase"] == "ready"
                and not m["lease"]
                and not m["claims"]
                and m["revision"] == state["rev"]
                and state["pending"]["status"] == "ready"
                and check.db.execute("SELECT count(*) FROM delivery").fetchone() == (1,),
                "新工作单未完成初始化",
            )
        require(
            not any(
                path.with_name(path.name + suffix).exists()
                for suffix in ("-wal", "-shm", "-journal")
            )
            or path.exists(),
            "存在孤立数据库旁文件，请先对账",
        )
        try:
            _publish(stage, path)
        except FileExistsError:
            check_existing()
