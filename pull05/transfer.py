"""Portable business checkpoint, never a copy of a live broker's SQLite files."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from jobs.registry import safe_home
from kernel03.graph import digest, encode, load, require
from pull05 import broker, correction, ownership


FORMAT = "business-checkpoint-05/1"
CORRECTED_FORMAT = "business-checkpoint-05/2"
LIMIT = 262144
PHASES = {"paused", "submitted", "review", "closed"}
REASONS = {
    "manual_hold",
    "window_request",
    "native_interrupt",
    "reconcile_cancel",
    "material_budget",
}
SOURCES = {"codex.Interrupt", "codex.turn_aborted", "antigravity.Stop"}
HEX = re.compile("[a-f0-9]{64}")


def _text(value, limit):
    # Only instructions and translation notes may be free text. No paths,
    # structured identifiers, environment assignments or credential-like text.
    require(
        isinstance(value, str)
        and len(value) <= limit
        and re.fullmatch(
            r"[\u3400-\u9fff。、，：；！？（）【】《》「」“”‘’…—· \wÀ-ž.,!?&'()–-]*", value
        )
        and not re.search(
            r"(?i)token|secret|passw|bearer|api.?key|account|login|"
            r"账号|帐号|密码|口令|令牌|凭据|用户[名号]|密钥|"
            r"sk-|gh[pousr]_|[a-z0-9_-]{16,}|\d{7,}",
            value,
        ),
        "指令或核校说明不能安全携带，请先在来源核对",
    )
    return value


def _pack_answer(b, answer):
    """Quotes and SKU names are references into separately installed material."""
    src = b.seed["fixed"]["source"]
    if b.business == "inventory":
        return [row["delta"] for row in answer["rows"]]
    result = []
    for item, row in zip(src["rows"], answer["rows"], strict=True):
        refs = {k: [item[k].index(row[k]), len(row[k])] for k in ("latin", "chinese")}
        result.append({**refs, "verdict": row["verdict"], "note": _text(row["note"], 100)})
    return result


def _answer(b, records, binding):
    src = b.seed["fixed"]["source"]
    rows = []
    if b.business == "inventory":
        for item, delta in zip(src["items"], records, strict=True):
            require(type(delta) is int, "非法库存差异")
            rows.append({"sku": item["sku"], "delta": delta})
    else:
        for item, row in zip(src["rows"], records, strict=True):
            out = {"line": item["line"], "verdict": row["verdict"], "note": _text(row["note"], 100)}
            for k in ("latin", "chinese"):
                start, size = row[k]
                require(
                    type(start) is int and type(size) is int and start >= 0 and 5 <= size <= 45,
                    "引文位置无效",
                )
                out[k] = item[k][start : start + size]
            rows.append(out)
    attempt = binding.get("correction", src)["attempt"]
    answer = {"attempt": attempt, "batch": src["batch"]["id"], "rows": rows}
    b.validate(answer, binding)
    require(records == _pack_answer(b, answer), "材料引用不一致")
    return answer


def _basis(b):
    """Pin everything needed for replay without serializing any source-side seed."""
    seed = b.seed
    s = b.rt.state()
    return {
        "scope": b.scope,
        "flow": s["flow"],
        "request": digest(s["facts"]["request"]),
        "definition": digest(seed["definition05"]) if seed.get("definition05") else None,
        "basis": digest(
            {
                k: seed.get(k)
                for k in ("base", "issues", "fixed", "packages", "contract", "grants", "delivery05")
            }
        ),
    }


def _check_scope_ledger(b, m, s):
    """Do not split an unresolved scope or erase an approval when moving one event."""
    tables = {
        r[0] for r in b.sql.execute("SELECT name FROM stops.sqlite_master WHERE type='table'")
    }

    def rows(table, columns):
        if table not in tables:
            return []  # Pre-ownership archives have only holds.
        return b.sql.execute(
            "SELECT " + columns + " FROM stops." + table + " WHERE scope=? OR event=?",
            (b.scope, m["event"]),
        ).fetchall()

    identity = (b.scope, m["event"])
    paused = m["phase"] == "paused"
    retained = m["phase"] in ("submitted", "review") or (paused and m.get("held") == "submitted")
    approved = m["phase"] == "closed" and s["facts"].get("decision") == "approve"
    managed = bool(b.seed.get("definition05"))
    require(
        rows("holds", "scope,event,reason")
        == ([(*identity, m["stop"]["reason"])] if paused else []),
        "暂停范围或原因不一致",
    )
    require(not rows("results", "scope,event"), "本范围已有合入成果")
    require(
        rows("owners", "scope,event,generation")
        == ([(*identity, m["generation"])] if retained and managed else []),
        "在途范围、工作单或代次不符",
    )
    legacy = rows("legacy_work", "scope,event")
    require(
        not legacy or (retained and not managed and legacy == [identity]),
        "旧版工作单在途，不能单独迁移",
    )
    accepted = rows("accepted", "scope,event,candidate")
    require(
        accepted == ([(*identity, m["candidate"])] if approved and managed else []),
        "批准记录与原候选不一致",
    )


def _projection(b):
    before = b.meta()
    audit = b.audit()
    with b.sql:
        b.sql.execute("BEGIN IMMEDIATE")
        m, s = b.meta(), b.rt.state()
        require(before == m and audit["events"] == s["rev"], "导出期间实例变化")
        phase = m["phase"]
        require(phase in PHASES and "merged" not in m, "请先暂停或完成对账，已合入的实例禁止迁移")
        require(
            b.business in ("translation", "inventory") and not b.seed.get("predecessor"),
            "不支持该业务或带其他工作单的依赖链",
        )
        _check_scope_ledger(b, m, s)
        read_only = b.read_only(m)
        data = dict(
            format=FORMAT,
            event=m["event"],
            business=b.business,
            **_basis(b),
            attempt=b.seed["fixed"]["source"]["attempt"],
            generation=m["generation"],
            claims=m["claims"],
            revision=s["rev"],
            source_journal=audit["last_hash"],
            phase=phase,
            instruction=_text(m["instruction"], 180),
            read_only=read_only,
            progress=b.progress_history(m),
            ack=digest(m["ack"]) if "ack" in m else None,
            stop=None,
            rows=None,
            candidate=None,
            review_evidence=None,
            decision=None,
        )
        # A pre-upgrade order could be paused before its next confirm. The delivery
        # log stays behind, so bind that correction in the projection only.
        if (
            phase == "paused"
            and m["held"] in ("ready", "claimed", "confirmed")
            and "correction" not in m
            and b.sql.execute("SELECT 1 FROM delivery WHERE kind='correct' LIMIT 1").fetchone()
        ):
            correction.revise(m, s["facts"]["request"], m["instruction"])
        if "correction" in m:
            # The original attempt still pins the seed. Only the revised work uses the new one.
            correction.check(m, s["facts"]["request"])
            data.update(format=CORRECTED_FORMAT, correction=m["correction"])
            if m.get("retired"):
                data["prior_attempts"] = sorted(m["retired"])
        if m.get("obsolete_rows"):
            data["obsolete_rows"] = m["obsolete_rows"]
        if phase == "paused":
            stop = m["stop"]
            proof = stop["proof"]
            require(m["held"] != "claiming", "领取结果未知，先在来源对账")
            data["stop"] = dict(
                reason=stop["reason"],
                held=m["held"],
                source=proof.get("source") if proof.get("source") in SOURCES else None,
                evidence=digest(proof),
                pending=m["pending_before"],
            )
        if m.get("answer"):
            data.update(rows=_pack_answer(b, m["answer"]), candidate=m["candidate"])
        if phase in ("review", "closed"):
            facts = s["facts"]
            data["review_evidence"] = digest(
                {"evidence": facts["evidence"], "proof": facts["proof"]}
            )
            require(
                (phase == "closed" and s["mode"] == "closed")
                or (
                    phase == "review"
                    and s["mode"] == "running"
                    and s["pending"]
                    and b.seed["grants"].get(s["pending"].get("action")) == "decision"
                    and s["pending"]["status"] == "ready"
                ),
                "审批在途，先对账",
            )
            if phase == "closed":
                data["decision"] = {k: facts[k] for k in ("actor", "decision", "reviewed_hash")}
        _validate(data)
        # A secret must not slip into an allowed business field via an accidental alias.
        raw = encode(data)
        for secret in (
            m.get("thread"),
            m.get("turn"),
            m.get("lease"),
            m.get("submit_token"),
            s.get("entry"),
            m.get("watch", {}).get("turn"),
            m.get("watch", {}).get("desktop_source"),
        ):
            require(not secret or str(secret) not in raw, "业务数据混入本机标识")
        return data


def _validate(d):
    require(
        isinstance(d, dict)
        and set(d) - {"correction", "obsolete_rows", "prior_attempts"}
        == {
            "format",
            "event",
            "business",
            "scope",
            "flow",
            "request",
            "definition",
            "basis",
            "attempt",
            "generation",
            "claims",
            "revision",
            "source_journal",
            "phase",
            "instruction",
            "ack",
            "stop",
            "read_only",
            "rows",
            "candidate",
            "review_evidence",
            "decision",
            "progress",
        }
        and d["format"] == (CORRECTED_FORMAT if "correction" in d else FORMAT),
        "快照格式错误",
    )
    require(
        d["business"] in ("translation", "inventory")
        and d["phase"] in PHASES
        and re.fullmatch("[0-9a-f]{32}", d["event"])
        and re.fullmatch(r"(?:[0-9a-f]{32}|sample)", d["attempt"]),
        "业务标识无效",
    )
    for key in (
        "scope",
        "flow",
        "request",
        "basis",
        "source_journal",
        "definition",
        "ack",
        "candidate",
        "review_evidence",
    ):
        if key in ("definition", "ack", "candidate", "review_evidence") and d[key] is None:
            continue
        require(HEX.fullmatch(d[key]), "摘要无效")
    _text(d["instruction"], 180)
    if "correction" in d:
        c = d["correction"]
        require(
            type(c) is dict
            and set(c) == {"revision", "attempt", "work_hash", "instruction_hash"}
            and type(c["revision"]) is int
            and c["revision"] > 0
            and re.fullmatch("[0-9a-f]{32}", c["attempt"])
            and c["attempt"] != d["attempt"]
            and HEX.fullmatch(c["work_hash"])
            and c["instruction_hash"] == digest(d["instruction"]),
            "纠正记录与工作单不符",
        )
    if "prior_attempts" in d:
        ids = d["prior_attempts"]
        require(
            "correction" in d
            and type(ids) is list
            and all(
                isinstance(item, str) and re.fullmatch(r"(?:[0-9a-f]{32}|sample)", item)
                for item in ids
            )
            and d["attempt"] in ids
            and d["correction"]["attempt"] not in ids
            and ids == sorted(set(ids))
            and len(ids) <= d["correction"]["revision"],
            "历史尝试标识不符",
        )
    if "obsolete_rows" in d:
        rows = d["obsolete_rows"]
        require(
            "correction" in d
            and type(rows) is list
            and rows
            and all(type(item) is str and HEX.fullmatch(item) for item in rows),
            "旧稿摘要格式错误",
        )
    require(
        type(d["read_only"]) is bool and (not d["read_only"] or d["phase"] == "paused"),
        "停止实验仅允许迁移已暂停实例",
    )
    require(
        all(
            type(d[k]) is int and d[k] >= (0 if k == "claims" else 1)
            for k in ("revision", "generation", "claims")
        ),
        "版本或计数无效",
    )
    require(
        type(d["progress"]) is list
        and all(
            type(p) is dict
            and set(p) == {"generation", "line", "excerpts"}
            and type(p["generation"]) is int
            and 0 < p["generation"] <= d["generation"]
            and type(p["line"]) is int
            and 0 < p["line"] <= 100000
            and HEX.fullmatch(p["excerpts"])
            for p in d["progress"]
        ),
        "历史引文进度格式不符",
    )
    stop = d["stop"]
    require((stop is not None) == (d["phase"] == "paused"), "暂停状态不符")
    if stop is not None:
        require(
            set(stop) == {"reason", "held", "pending", "source", "evidence"}
            and stop["reason"] in REASONS
            and stop["held"] in ("ready", "claimed", "confirmed", "submitted")
            and stop["pending"] in ("ready", "issued")
            and HEX.fullmatch(stop["evidence"])
            and (stop["source"] is None or stop["source"] in SOURCES),
            "停止依据不完整",
        )
    result = not stop or stop["held"] == "submitted"
    require(
        result == (d["candidate"] is not None) == (d["rows"] is not None)
        and (not result or d["ack"] is not None)
        and (d["review_evidence"] is not None) == (d["phase"] in ("review", "closed"))
        and (d["decision"] is not None) == (d["phase"] == "closed"),
        "候选或审批状态不符",
    )
    if d["decision"] is not None:
        decision = d["decision"]
        require(
            set(decision) == {"decision", "actor", "reviewed_hash"}
            and decision["decision"] in ("approve", "reject")
            and decision["actor"] == "operator"
            and decision["reviewed_hash"] == d["candidate"],
            "审批与候选不符",
        )


def export_snapshot(home, event, file):
    """Export a whitelisted projection. Never overwrite another checkpoint."""
    with closing(broker.Broker(home, event)) as b:
        data = _projection(b)
    path = Path(file).absolute()
    content = encode(data).encode("utf-8")
    require(path.resolve() == path and len(content) <= LIMIT, "快照路径或大小不符")
    with path.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    return {"event": event, "phase": data["phase"], "digest": digest(data)}


def _evidence(b, m):
    t = m["transfer05"]
    return {
        "channel": "verified-transfer",
        "checkpoint": t["digest"],
        "source_journal": t["source_journal"],
        "source_review": t["review_evidence"],
        "candidate": m["candidate"],
        "handoff": m["ack"],
        "instruction": m["instruction"],
        **({"correction": m["correction"]} if "correction" in m else {}),
        "scope": b.scope,
    }


def check_review(b, m, s):
    """Verify portable evidence separately. Never present it as a new window observation."""
    t = m["transfer05"]
    facts = s["facts"]
    ev = _evidence(b, m)
    require(
        all(HEX.fullmatch(t[k]) for k in ("digest", "source_journal", "review_evidence"))
        and facts["answer"] == m["answer"]
        and facts["evidence"] == ev,
        "迁移验收证明错误",
    )


def _rebuild(b, d):
    basis = _basis(b)
    require(basis == {key: d[key] for key in basis}, "定义、范围、业务材料或动作包变化")
    require(d["claims"] <= b.rules["max_claims"], "已用领取次数不符合原授权")
    t = {
        "digest": digest(d),
        "revision": d["revision"],
        "source_journal": d["source_journal"],
        "read_only": d["read_only"],
        "progress": d["progress"],
        "review_evidence": d["review_evidence"],
        "unverified": bool(d["candidate"] and not d["review_evidence"]),
    }
    stop = d["stop"]
    if not stop or stop["pending"] == "issued":
        b.rt.claim(b.rt.state()["rev"])  # Fresh local receipt slot; never runs an executor.
    with b.transaction() as m:
        m.update(
            transfer05=t,
            claims=d["claims"],
            generation=d["generation"] + 1,
            revision=b.rt.state()["rev"],
            notify="imported",
            phase="ready",
        )
        if "correction" in d:
            m["correction"] = d["correction"]
            m["retired"] = dict.fromkeys(d.get("prior_attempts", [d["attempt"]]))
            if "obsolete_rows" in d:
                m["obsolete_rows"] = d["obsolete_rows"]
            correction.check(m, b.rt.state()["facts"]["request"])
        if d["ack"] is not None:
            ack = b.seed["fixed"]["handoff"]["expected"]
            require(digest(ack) == d["ack"], "交接基线已变")
            m["ack"] = ack
        if d["candidate"]:
            answer = _answer(b, d["rows"], m)
            require(digest(answer) == d["candidate"], "候选摘要不符")
            m.update(answer=answer, candidate=d["candidate"], phase="submitted")
            ownership.reserve(b, m)
        if stop:
            m["phase"] = stop["held"]
            proof = {"imported": stop["evidence"], "source": stop["source"]}
            b._hold(m, stop["reason"], proof)
        for item in t["progress"]:
            require(item["line"] in b.seed["base"]["batch"].get("lines", []), "历史引文越界")
            b.log("progress_imported", **item)
        b.log(
            "restored", checkpoint=t["digest"], revision=d["revision"], generation=m["generation"]
        )
    if d["review_evidence"]:
        m = b.meta()
        ev = _evidence(b, m)
        proof = b._proof(m, ev)
        s = b.rt.state()
        b.rt.observe(s["entry"], {"answer": m["answer"], "evidence": ev})
        s = b.rt.advance(s["entry"])
        require(
            b.seed["grants"].get((s["pending"] or {}).get("action")) == "local",
            "目标验收阶段不兼容",
        )
        s = b.rt.step(lambda *_: {"proof": proof})
        require(
            b.seed["grants"].get((s["pending"] or {}).get("action")) == "decision",
            "目标复核阶段不兼容",
        )
        if d["decision"]:
            s = b.rt.step(lambda *_: d["decision"])
            require(s["mode"] == "closed", "目标审批阶段不兼容")
        with b.transaction() as m:
            m.update(phase=d["phase"], revision=s["rev"])
            b.log("review_imported", candidate=m["candidate"], decision=d["decision"])
            if d["decision"]:
                ownership.release(b, m)
    b.audit()
    _check_scope_ledger(b, b.meta(), b.rt.state())
    require(b.meta()["phase"] == d["phase"] and b.blocked() == bool(stop), "恢复状态错误")


def _stage_material(home, stage, business):
    # Work only from the receiving operator's existing, authorized project copy.
    files = (
        ["inventory.json"]
        if business == "inventory"
        else ["哲学著作首版中译", "checkpoint-02.sqlite3", "prior-04.sqlite3"]
    )
    for name in files:
        src = home / name
        require(src.resolve() == src and not src.is_symlink(), "材料路径不独立")
        if src.is_dir():
            require(
                all(p.resolve() == p and not p.is_symlink() for p in src.rglob("*")),
                "材料含外部链接",
            )
            shutil.copytree(src, stage / name)
        elif src.is_file():
            require(src.stat().st_nlink == 1, "需要独立材料")
            shutil.copyfile(src, stage / name)


def restore_snapshot(home, file, expected, host, thread, *, definition=None):
    home = safe_home(home)
    file = Path(file).absolute()
    require(
        file.is_file()
        and file.resolve() == file
        and file.stat().st_nlink == 1
        and file.stat().st_size <= LIMIT,
        "快照文件不符",
    )
    try:
        d = load(file)
        require(expected and digest(d) == expected, "快照摘要与独立交接值不符")
        _validate(d)
    except (KeyError, TypeError, RecursionError) as error:
        raise ValueError("快照字段无效") from error
    options = {}
    if definition is not None:
        from pull05.plan import read_definition, graph_for, rules_for, active

        plan = read_definition(definition)
        require(
            digest(plan) == d["definition"] and plan["business"] == d["business"], "本机定义不匹配"
        )
        require(
            (home / "definitions05.sqlite3").is_file() and active(home, plan["name"]) == plan,
            "请先在目标副本安装匹配定义",
        )
        options.update(definition=plan, rules=rules_for(plan), flow=graph_for(plan))
    else:
        require(d["definition"] is None, "请指定本地已核对的自动化定义")
    event = d["event"]
    require(
        not any(home.glob("native05-*.sqlite3*"))
        and not any(home.glob("stops05.sqlite3*"))
        and not any(home.glob("inbox05.sqlite3*")),
        "仅允许恢复到尚无工作单的新副本",
    )
    with TemporaryDirectory(dir=home, prefix=".transfer05-") as tmp:
        stage = Path(tmp)
        _stage_material(home, stage, d["business"])
        broker.create(
            stage,
            host,
            thread,
            event=event,
            instruction=d["instruction"],
            business=d["business"],
            migrate_attempt=d["attempt"],
            **options,
        )
        with closing(broker.Broker(stage, event)) as b:
            _rebuild(b, d)
        # Publish the hold ledger first. The completed instance is visible last.
        # Hardlink installation is exclusive even on systems where rename replaces.
        for name in ("stops05.sqlite3", broker.dbpath(stage, event).name):
            os.link(stage / name, home / name)
            (stage / name).unlink()
    return {
        "event": event,
        "phase": d["phase"],
        "digest": expected,
        "unverified": bool(d["candidate"] and not d["review_evidence"]),
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    cmd = p.add_subparsers(dest="command", required=True)
    for name in ("export", "restore"):
        op = cmd.add_parser(name)
        op.add_argument("--home", required=True, type=Path)
        op.add_argument("--file", required=True, type=Path)
        if name == "export":
            op.add_argument("--event", required=True)
        else:
            op.add_argument("--digest", required=True)
            op.add_argument("--host", required=True)
            op.add_argument("--thread", required=True)
            op.add_argument("--definition", type=Path)
    a = p.parse_args(argv)
    if a.command == "export":
        return export_snapshot(a.home, a.event, a.file)
    return restore_snapshot(a.home, a.file, a.digest, a.host, a.thread, definition=a.definition)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
