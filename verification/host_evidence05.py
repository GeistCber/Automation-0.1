"""Read only detached P6 evidence. Neither the manifest nor this check grants permission.

manifest.json pins a campaign, plan and five ordered sets of redacted observations.
Each observation refers to an external original by its proof digest; only an independent
reviewer can verify the original, source attribution, clock and actual consent.
"""

import argparse
from io import BytesIO
from pathlib import Path
import re
from zipfile import ZIP_STORED, ZipFile

from jobs.edition.preview_files import Evidence, parse
from kernel03.graph import digest, encode

HOSTS = ("codex", "antigravity")
RUNS = (*HOSTS, "handoff")
CHANNELS = ("operator", "scheduler", "host", "runtime", "reader")
UNIQUE = {
    "grant",
    "event",
    "turn",
    "attempt",
    "claim",
    "receipt",
    "load",
    "signal",
    "permit",
    "seal",
    "archive",
    "manifest",
    "close",
}


class _Gap(ValueError):
    """Only emit static field descriptions. Never echo material or private path names."""


def _require(condition, message):
    if not condition:
        raise _Gap(message)


def _pin(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) and len(set(value)) > 1


def _map(obj, names):
    return type(obj) is dict and set(obj) == set(names)


def _plan(p):
    _require(
        _map(p, "scope release baseline batches targets actors handoff routes skill".split())
        and all(_pin(p[k]) for k in ("scope", "release", "baseline"))
        and _map(p["routes"], RUNS)
        and all(_pin(v) for v in p["routes"].values())
        and len(set(p["routes"].values())) == len(RUNS)
        and _map(p["targets"], HOSTS)
        and _map(p["actors"], ("approver", "writer", "compiler"))
        and all(_pin(v) for v in p["actors"].values()),
        "范围、版本、底稿、两端绑定或操作角色缺失",
    )
    for target in p["targets"].values():
        _require(
            _map(target, ("account", "thread", "workspace", "model"))
            and all(_pin(v) for v in target.values()),
            "账号、原会话、工作区或模型缺证",
        )
    _require(len({t["thread"] for t in p["targets"].values()}) == 2, "不得跨端复用会话")
    batches, route, skill = p["batches"], p["handoff"], p["skill"]
    _require(
        type(batches) is list
        and 2 <= len(batches) <= 32
        and all(_pin(v) for v in batches)
        and len(set(batches)) == len(batches)
        and type(route) is list
        and len(route) == len(batches)
        and set(route) == set(HOSTS),
        "须给出同一连续范围和逐批指定的换端计划",
    )
    if skill is not None:
        _require(
            _map(skill, ("source", "version", "content")) and all(_pin(v) for v in skill.values()),
            "Skill 来源、版本或内容未冻结",
        )


class _Audit:
    def __init__(self, campaign, plan, channels):
        self.plan = plan
        self.campaign = campaign
        self.channels = {k: iter(v) for k, v in channels.items()}
        self.used = set()
        self.native = True
        self.count = 0

    def begin(self, run, n, host):
        self.bound = dict(
            campaign=self.campaign,
            plan=digest(self.plan),
            run=run,
            step=n,
            host=host,
            identity=digest(self.plan["targets"][host]),
        )
        self.prior = digest(self.bound)

    def take(self, source, kind, fresh=(), **facts):
        row = next(self.channels[source], None)
        message = f"{source}/{kind} 缺证、错配或重放"
        _require(_map(row, ("origin", "proof", "prior", "binding", "kind", "facts")), message)
        self.native &= row["origin"] == "native"
        proof = row["proof"]
        _require(
            _pin(proof)
            and proof not in self.used
            and row["kind"] == kind
            and row["prior"] == self.prior
            and row["binding"] == digest(self.bound)
            and _map(row["facts"], [*facts, *fresh]),
            message,
        )
        self.used.add(proof)
        values = row["facts"]
        _require(encode({k: values[k] for k in facts}) == encode(facts), message)
        for key in fresh:
            value = values[key]
            _require(_pin(value), message)
            if key in UNIQUE:
                _require(value not in self.used, message)
                self.used.add(value)
        self.prior = digest(row)
        self.count += 1
        return values

    def _batch(self, run, n, host, state, previous):
        """The receiver acknowledges the exact stop, next item and approved edition."""
        self.begin(run, n, host)
        p, take = self.plan, self.take
        # 1.7.0 creates a new manual event in each batch. A business continuation
        # is authorised against the previous seal, never a scheduler child.
        auth = take(
            "operator",
            "authorize",
            ["grant"],
            scope=p["scope"],
            release=p["release"],
            route=p["routes"][run],
            pending=state["pending"],
            prior_seal=previous["seal"] if previous else None,
        )
        self.bound.update(auth)
        switching = previous and previous["host"] != host
        if switching:
            take("operator", "switch", to=host, **previous)
            take("runtime", "relinquish", revoked=True, **previous)
        event = take(
            "scheduler",
            "notify",
            ["event", "attempt"],
            trigger="manual",
            parent=None,
            target=p["targets"][host],
        )
        self.bound.update(event=event["event"], attempt=event["attempt"])
        skill = p["skill"]
        permit = None
        if skill is not None:
            permit = take("operator", "allow_skill", ["permit"], skill=skill)["permit"]
        turn = take("host", "existing_session", ["turn"], target=p["targets"][host])
        self.bound.update(turn=turn["turn"])
        claim = take("runtime", "claim", ["claim"], grants=1)["claim"]
        self.bound.update(claim=claim)
        if switching:
            take("runtime", "old_claim_rejected", **previous)
        take("host", "handover", **state)
        take("runtime", "confirm", **state)
        take("host", "loaded", ["load"], batch=state["pending"], skill=skill, permit=permit)
        value = take("host", "submit", ["candidate"])["candidate"]
        take("runtime", "stored", candidate=value, count=1)
        take("reader", "verified", candidate=value, batch=state["pending"])
        subjects = dict(candidate=value, base=state["approved"])
        roles = p["actors"]
        take("operator", "approve", actor=roles["approver"], **subjects)
        grant = take("operator", "allow_merge", ["permit"], actor=roles["writer"], **subjects)
        merged = take("runtime", "merged", ["receipt", "edition"], count=1, **grant)
        _require(merged["edition"] != subjects["base"], "合入版本未推进")
        result = dict(
            stop=state["pending"],
            pending=p["batches"][n] if n < len(p["batches"]) else None,
            approved=merged["edition"],
        )
        receipt = merged["receipt"]
        request = take(
            "operator", "allow_delivery", ["permit"], actor=roles["compiler"], receipt=receipt
        )
        take("reader", "delivered", ["products"], **request, **result)
        closed = take("runtime", "closed", ["seal"], receipt=receipt, child=None, successors=0)
        return result, dict(
            host=host, event=event["event"], claim=claim, receipt=receipt, seal=closed["seal"]
        )

    def _controls(self, host):
        """Separate control trial in an existing session. No control is actually sent."""
        self.begin("controls", 0, host)
        take = self.take
        target = self.plan["targets"][host]
        self.bound.update(take("operator", "control_scope", ["grant"], target=target))
        parent = None
        for trigger in ("manual", "result", "timer", "external"):
            row = take(
                "scheduler",
                "trigger",
                ["event", "attempt"],
                trigger=trigger,
                parent=parent if trigger == "result" else None,
                target=target,
            )
            take("runtime", "observed", **row)
            parent = row["event"]
        # Control trials have their own order. A successful trigger proves no claim.
        active_order = take("scheduler", "control_order", ["event", "attempt"], target=target)
        self.bound.update(event=active_order["event"], attempt=active_order["attempt"])
        turn = take("host", "active", ["turn"], target=target)["turn"]
        old = take("runtime", "claimed", ["claim"], turn=turn)["claim"]
        fix = take("operator", "correct", ["instruction"], turn=turn)["instruction"]
        take("runtime", "corrected", instruction=fix, claim=old, old_submission_valid=False)
        signal = take("host", "stop", ["signal"], turn=turn)["signal"]
        take("runtime", "revoked", signal=signal, claim=old, turn=turn)
        permit = take("operator", "takeover", ["permit"], revoked=old)["permit"]
        take("runtime", "taken_over", permit=permit, active_claims=0)
        grant = take("operator", "resume", ["grant"], target=target)["grant"]
        new = take("host", "resumed", ["turn"], grant=grant, instruction=fix)["turn"]
        active = take("runtime", "reclaimed", ["claim"], turn=new, grant=grant)["claim"]
        take("runtime", "late_rejected", turn=turn, claim=old)
        take("runtime", "reopened", turn=new, claim=active, redispatched=0, merges=0)
        for cause in ("busy", "offline", "wrong_target", "disconnected", "exit", "unknown"):
            trial = take("scheduler", "blocked", ["event"], cause=cause, target=target)
            effect = "reconcile" if cause in ("exit", "unknown") else "not_sent"
            take("runtime", "safe_stop", event=trial["event"], effect=effect, redispatched=0)

    def walk(self):
        for run in RUNS:
            steps = self.plan["batches"]
            state = dict(stop=None, pending=steps[0], approved=self.plan["baseline"])
            previous = None
            route = self.plan["handoff"] if run == "handoff" else [run] * len(steps)
            for n, host in enumerate(route, 1):
                state, previous = self._batch(run, n, host, state, previous)
            take = self.take
            take(
                "reader",
                "archived",
                ["archive", "manifest", "close"],
                route=self.plan["routes"][run],
                seal=previous["seal"],
                receipt=previous["receipt"],
                **state,
            )
        for host in HOSTS:
            self._controls(host)
        end = object()
        _require(all(next(rows, end) is end for rows in self.channels.values()), "存在额外凭证")


def _read(e, name, pin):
    raw = e.read(name, pin, limit=4 << 20)
    doc = parse(raw)
    _require(raw == encode(doc).encode(), "须使用规范 UTF-8 JSON")
    return doc


def _schedule(evidence, folder, seal, step, release):
    """Extract the actual accepted event, not a parent inferred from batch order."""
    path = evidence.path(folder + "/scheduler05.sqlite3")
    with Evidence(path.parent).database(path.name) as db:
        row = db.execute(
            "SELECT trigger, payload, attempt, state, request, child "
            "FROM wake_events JOIN decisions USING(event) WHERE event=?",
            (seal["event"],),
        ).fetchone()
        _require(row is not None, "调度决定缺失")
        trigger, payload, attempt, state, request, child = row
        successors = db.execute("SELECT count(child) FROM decisions").fetchone()[0]
    envelope, decision = parse(payload), parse(request)
    _require(
        trigger == "manual"
        and envelope["parent"] is None
        and child is None
        and successors == 0
        and envelope["target"] == envelope["data"]["thread"] == step["thread"]
        and envelope["data"]["host"] == step["host"]
        and envelope["data"]["package05"]["digest"] == release
        and state == "delivered"
        and decision["outcome"] == "accepted"
        and decision["attempt"] == attempt
        and decision["evidence"] == seal["receipt"],
        "原调度、指定会话、批准或零后继不符",
    )
    return dict(
        notify=dict(
            trigger=trigger,
            parent=envelope["parent"],
            event=digest(seal["event"]),
            attempt=digest(attempt),
        ),
        closed=dict(child=child, successors=successors, receipt=digest(seal["receipt"])),
    )


def _archive(evidence, close, pin, required):
    """Check every archived byte against its ordinary source, without extraction."""
    raw = evidence.read("final/archive.zip", close["archive"])
    with ZipFile(BytesIO(raw)) as archive:
        _require(
            all(
                info.compress_type == ZIP_STORED and info.file_size <= len(raw)
                for info in archive.infolist()
            ),
            "归档格式不符",
        )
        listing = parse(archive.read("manifest.json"))
        _require(
            archive.namelist() == sorted([*listing, "manifest.json"])
            and required <= listing.keys()
            and digest(listing) == close["manifest"]
            and listing["route.json"] == pin,
            "归档路线、成品、批次或清单缺失",
        )
        for path, expected in listing.items():
            _require(archive.read(path) == evidence.read(path, expected), "归档与原件不符")


def route_facts(root: Path, pin: str):
    """Read a quiescent 1.7.0 copy. This projection cannot attest host or user identity."""
    e = Evidence(root)
    route = _read(e, "route.json", pin)
    charter = _read(e, "charter.json", route["charter"])
    project = _read(e, "project.json", charter["project"])
    close = e.document("final/close.json")
    proof = _read(e, "final/evidence.json", close["evidence"])
    steps = route["steps"]
    _require(
        _pin(pin)
        and type(route["version"]) is int
        and route["version"] == 1
        and route["owner"] == charter["roles"]["owner"]
        and proof["release"] == project["release"]
        and proof["project"] == charter["project"]
        and proof["charter"] == route["charter"]
        and close["project_complete"] is True
        and close["next"] is None
        and len(steps) == len(proof["batches"]) > 0
        and (steps[0]["host"], steps[0]["thread"]) == (project["host"], project["thread"]),
        "路线、范围、版本或结案不符",
    )
    required = {
        "route.json",
        "project.json",
        "charter.json",
        "final/evidence.json",
        "final/book.docx",
        "final/book.pdf",
        "final/book.epub",
        "final/chapters.tsv",
        "final/approval.json",
        "final/handover.json",
        "final/compile.json",
    }
    batches = []
    transfer = None
    through = 0
    for n, (step, item) in enumerate(zip(steps, proof["batches"], strict=True), 1):
        folder = f"batch-{n:04d}"
        path = folder + "/batch.json"
        required.add(path)
        seal = e.document(folder + ".accepted.json")
        batch = _read(e, path, seal["batch"])
        recorded = dict(item["seal"])
        boundary = recorded.pop("boundary", None)
        if boundary is not None:
            e.read(folder + ".boundary.json", boundary)
        _require(
            recorded == seal
            and step["host"] in HOSTS
            and batch["destination"] == step
            and batch["batch"] == step["batch"]
            and batch["sequence"] == seal["sequence"] == n
            and batch["volume"] == seal["volume"] == charter["project"]
            and batch["route"] == pin
            and batch["charter"] == route["charter"]
            and batch["transfer"] == transfer
            and (not transfer or batch["previous"] == transfer["receipt"]),
            "批次、前批封存或指定路线不符",
        )
        schedule = _schedule(e, folder, seal, step, project["release"])
        batches.append(
            dict(
                **schedule,
                batch=digest(step["batch"]),
                host=step["host"],
                seal=digest(seal),
                prior_seal=batches[-1]["seal"] if batches else None,
            )
        )
        through += len(batch["selection"])
        transfer = dict(
            batch=step["batch"],
            host=step["host"],
            through=through,
            event=seal["event"],
            receipt=seal["receipt"],
            products=seal["products"],
            book=seal["book"],
        )
    _require(
        close["last_receipt"] == transfer["receipt"]
        and close["through"] == through == project["through"]
        and len({b["notify"]["event"] for b in batches}) == len(steps),
        "末次回执、原文范围或事件唯一性不符",
    )
    _archive(e, close, pin, required)
    e.verify()
    return dict(
        route=pin,
        batches=batches,
        archive=close["archive"],
        manifest=close["manifest"],
        close=digest(close),
        real_verified=False,
    )


def _check(root, pin):
    _require(_pin(pin), "须从副本之外核对清单摘要")
    evidence = Evidence(root)
    m = _read(evidence, "manifest.json", pin)
    _require(
        _map(m, ("schema", "campaign", "origin", "plan", "files"))
        and m["schema"] == "p6-host-evidence/1"
        and _pin(m["campaign"])
        and _map(m["files"], CHANNELS)
        and all(_pin(h) for h in m["files"].values()),
        "清单、核验批号或五方材料摘要不全",
    )
    _plan(m["plan"])
    expected = {"manifest.json", *(k + ".json" for k in CHANNELS)}
    channels = {}
    for channel in CHANNELS:
        data = _read(evidence, channel + ".json", m["files"][channel])
        _require(
            _map(data, ("source", "campaign", "records"))
            and data["source"] == channel
            and data["campaign"] == m["campaign"]
            and type(data["records"]) is list,
            "来源或核验批号不符",
        )
        channels[channel] = data["records"]
    audit = _Audit(m["campaign"], m["plan"], channels)
    audit.walk()
    _require({p.name for p in evidence.root.iterdir()} == expected, "副本含额外材料")
    evidence.verify()
    _require(audit.native and m["origin"] == "native", "模拟、历史、混用或自述不能作为实测")
    return audit.count


def inspect(root: Path, pin: str):
    result = dict(status="gap", real_verified=False, authorized=False, gaps=[])
    try:
        result["records"] = _check(root, pin)
    except _Gap as exc:
        result["gaps"].append(str(exc))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        result["gaps"].append("副本、摘要、冻结范围或凭证结构不符")
    else:
        result["status"] = "independent_review_required"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--pin", required=True)
    args = parser.parse_args(argv)
    result = inspect(args.root, args.pin)
    print(encode(result))
    return 2 if result["gaps"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
