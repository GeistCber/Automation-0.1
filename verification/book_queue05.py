"""Replay one file-based §84–104 batch to candidate storage only, never a host or vote."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from automation import catalog, plugins
from kernel03.graph import digest, encode, require
from pull05 import mcp, plan, relay, scheduler
from pull05.broker import Broker
from pull05.dispatch import issue
from pull05.exercise import FIRST, receive
from verification.compare_release05 import copy_checkout


SAMPLE = Path(__file__).resolve().parent / "release_samples/book-replay"
VERSION = "1.0.0"
EXPECTED = "af7f33b075d087cc4e017b2e18ba0d03fad28c7bac16775cd17d995773f930c0"
PLAN = "664960d3d0ae86cd81f58e899921430d82485592b6c2514735953f22d671bf72"
BOOK = "哲学著作首版中译"
OUTPUT = "history-candidate.json"


def _schedule(home):
    return relay.schedule(home, "historical-replay", "book-replay", "codex", FIRST, "external")


def _initialize(home):
    catalog.install(SAMPLE / VERSION, EXPECTED)
    plugins.validate("book-replay", VERSION, EXPECTED)
    catalog.select("book-replay", VERSION, EXPECTED)
    with plugins.registered():
        definition = plan.read_definition(SAMPLE / "plan.json")
        require(
            digest(definition) == PLAN and not definition.get("native"), "只允许已核对的离线计划"
        )
        plan.install(home, definition)
        plan.bind(home, "codex", FIRST, home)
        event = _schedule(home)
        with scheduler.Scheduler(home) as q:
            q.presence(FIRST, "online", ttl=300)
        scheduler.run_once(home, event=event)
        result = relay.deliver(home, event, None)
        require(result["delivery"]["status"] == "mailbox", "未送至本机收件箱")
        return event


def _claim(b, resume):
    require(not (b.home / OUTPUT).exists(), "确认前不得提供历史成果")
    if resume:
        status = b.status()
        require(status["phase"] == "paused" and not status["lease_active"], "重启未保留暂停")
        require(
            issue(b.home, status["event"], local_outbox=True)["delivery"] == "suppressed",
            "暂停时重派",
        )
        b.control("resume")
        delivery = issue(b.home, status["event"], local_outbox=True)["delivery"]
        require(delivery["status"] == "mailbox", "恢复后未重新发给离线客户端")
    key, confirm = receive(b)
    reply = confirm()
    view = b.seed["fixed"]["handoff"]["view"]
    source = json.loads(reply["work"].split("\n", 1)[1])
    require(source == b.seed["fixed"]["source"], "确认材料与交接不符")
    require(
        reply["prior_open_questions"] == [dict(file="D054", line=12, note="编号待核")],
        "D054 第 12 行未决事项未带入",
    )
    if not resume:
        b.control("pause")
    b.audit()
    return dict(
        event=b.status()["event"],
        key=key,
        prior_open_questions=reply["prior_open_questions"],
        source=source,
        work=digest(reply["work"]),
        view=digest(view),
        request_bytes=len(encode([view, reply]).encode()),
    )


def _submit(b, packet):
    def send(token, answer):
        return mcp.call(
            lambda n, a: b.handle(n, a, "codex", FIRST),
            "submit",
            dict(event=packet["event"], token=token, answer=answer),
        )

    answer = packet["answer"]
    try:
        send(packet["old"], answer)
    except ValueError as exc:
        require("令牌失效" in str(exc), "旧许可未因暂停失效")
    else:
        raise ValueError("旧许可仍能提交")
    changed = dict(answer, rows=[dict(answer["rows"][0], sha256="0" * 64)])
    for expected, invalid in (("历史候选与附件不符", True), ("stored", False), ("冲突结果", True)):
        try:
            response = send(packet["token"], changed if invalid else answer)
        except ValueError as exc:
            require(invalid and expected in str(exc), "异常类型不符")
        else:
            require(not invalid and response["status"] == expected, "收存状态不符")
    b.audit()
    return dict(
        candidate=b.meta()["candidate"],
        stale_rejected=True,
        changed_attachment_rejected=True,
        conflict_rejected=True,
    )


def _readback(b, packet):
    event = packet["event"]
    require(_schedule(b.home) == event, "重复排队生成新事件")
    m = b.meta()
    answer = m["answer"]
    duplicate = mcp.call(
        lambda n, a: b.handle(n, a, "codex", FIRST),
        "submit",
        dict(event=event, token=packet["token"], answer=packet["answer"]),
    )
    require(duplicate == dict(status="duplicate", candidate=digest(answer)), "重复提交被重新执行")
    b.audit()
    status = b.status()
    with scheduler.Scheduler(b.home) as q:
        row = q.get(event)
    require(
        row["state"] == "delivered" and not row["decision"] and not row["child"], "调度状态不符"
    )
    require(
        status["phase"] == "submitted"
        and status["events"].count("stored") == 1
        and status["claims"] == 2
        and answer == packet["answer"],
        "候选或领取次数不符",
    )
    return dict(
        event=event,
        attempt=row["attempt"],
        plan=row["payload"]["plan"],
        queue=row["state"],
        package=EXPECTED,
        limits=b.seed["definition05"]["limits"],
        candidate=m["candidate"],
        receipt=answer,
        claims=status["claims"],
        generation=status["generation"],
        phase=status["phase"],
        events=status["events"],
        stored=status["events"].count("stored"),
        duplicate=duplicate["status"],
    )


def _step():
    packet = json.load(sys.stdin)
    home = Path.cwd().resolve()
    require(
        home.name == "work"
        and home.parent.name.startswith("history05-")
        and home.parent / "code" == Path(__file__).resolve().parents[1],
        "仅允许独立临时检出",
    )
    stage = packet["stage"]
    event = _initialize(home) if stage == "start" else packet["event"]
    with plugins.registered(), closing(Broker(home, event)) as b:
        if stage in ("start", "resume"):
            result = _claim(b, stage == "resume")
        elif stage == "submit":
            result = _submit(b, packet)
        else:
            require(stage == "readback", "不支持的实验步骤")
            result = _readback(b, packet)
    print(encode(result))


def _worker(checkout, home, stage, **packet):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"WINDIR", "SYSTEMROOT", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC"}
    }
    code = (
        "import sys;sys.path.insert(0,sys.argv[1]);"
        "from verification.book_queue05 import _step;_step()"
    )
    response = subprocess.run(
        [sys.executable, "-B", "-I", "-S", "-X", "utf8", "-c", code, str(checkout)],
        cwd=home,
        env=env,
        input=encode(dict(stage=stage, **packet)).encode(),
        stdout=subprocess.PIPE,
        timeout=90,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return json.loads(response.stdout)


def replay(inputs: dict[str, bytes], paragraphs: list[str]) -> tuple[list[str], dict]:
    """Inputs are trusted by name only. The original files are opaque and never executed."""
    manifest, fingerprint = catalog.inspect(SAMPLE / VERSION)
    require(fingerprint == EXPECTED, "离线样例扩展已变化")
    spec = (SAMPLE / VERSION / "files.json").read_bytes().replace(b"\r\n", b"\n")
    require(
        sha256(spec).hexdigest()
        == manifest["code"][f"extensions/book-replay/{VERSION}/files.json"],
        "样例文件名清单有变化",
    )
    names = json.loads(spec)
    require(
        set(inputs) == set(names)
        and len(inputs) == 8
        and all(type(v) is bytes and v for v in inputs.values()),
        "只允许八份指定文件",
    )
    total = sum(len(blob) for blob in inputs.values())
    require(total <= 2 * 1024 * 1024, "输入附件超限")
    require(
        type(paragraphs) is list
        and len(paragraphs) == 21
        and all(type(p) is str and p.strip() for p in paragraphs),
        "历史批次不完整",
    )
    # Check both a literal quotation and its JSON string before creating any
    # worker directory. The output itself remains outside until confirmation.
    for paragraph in paragraphs:
        fragments = (paragraph.encode(), encode(paragraph).encode())
        require(
            all(piece not in data for data in inputs.values() for piece in fragments),
            "发现输入含历史成果整段原文",
        )
    with tempfile.TemporaryDirectory(prefix="history05-") as temp:
        root = Path(temp).resolve()
        checkout, home = root / "code", root / "work"
        copy_checkout(checkout)
        target = checkout / "verification/release_samples/book-replay"
        shutil.copytree(SAMPLE / VERSION, target / VERSION)
        shutil.copyfile(SAMPLE / "plan.json", target / "plan.json")
        for name in names:
            path = home / BOOK / name
            require(
                path.resolve().is_relative_to(home / BOOK)
                and not Path(name).anchor
                and ".." not in Path(name).parts,
                "不允许越界文件路径",
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(inputs[name])

        first = _worker(checkout, home, "start")
        second = _worker(checkout, home, "resume", event=first["event"])
        require(
            all(first[k] == second[k] for k in ("event", "source", "work", "view")),
            "恢复后交接变动",
        )
        source = second["source"]
        files = {n: dict(bytes=len(x), sha256=sha256(x).hexdigest()) for n, x in inputs.items()}
        require(
            source["files"] == files and source["bytes"] == total <= source["input_limit"],
            "文件交接遗漏",
        )

        # Only now supply the historical answer to the isolated workspace.
        raw = encode(paragraphs).encode()
        require(
            len(raw) <= source["output_limit"] and source["output"] == OUTPUT,
            "成果附件超限或路径变化",
        )
        with (home / OUTPUT).open("xb") as f:
            f.write(raw)
        row = dict(
            file=OUTPUT,
            bytes=len(raw),
            sha256=sha256(raw).hexdigest(),
            segments=[sha256(p.encode()).hexdigest() for p in paragraphs],
        )
        answer = dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=[row])
        delivery = dict(event=second["event"], token=second["key"], answer=answer)
        stored = _worker(checkout, home, "submit", old=first["key"], **delivery)
        proof = _worker(checkout, home, "readback", **delivery)
        actual = (home / OUTPUT).read_bytes()
        require(
            stored["candidate"] == proof["candidate"] == digest(answer) and actual == raw,
            "历史成果回读失败",
        )
        require(
            all((home / BOOK / name).read_bytes() == inputs[name] for name in names),
            "历史输入被改写",
        )
        proof.update(
            **stored,
            mode="offline_historical_replay",
            pause_persisted=True,
            whole_paragraph_overlap=0,
            native=False,
            approved=False,
            merged=False,
            view_digest=second["view"],
            work_digest=second["work"],
            source=source,
            input_bytes=total,
            prior_open_questions=second["prior_open_questions"],
            request_bytes=first["request_bytes"],
            resumed_request_bytes=second["request_bytes"],
            response_bytes=len(encode(answer).encode()),
            attachment_bytes=len(actual),
            raw_text_bytes=sum(len(p.encode()) for p in paragraphs),
        )
        return json.loads(actual), proof
