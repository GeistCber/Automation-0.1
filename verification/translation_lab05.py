"""Short-lived installation and synthetic mailbox. No host evidence, vote or manuscript write."""

from contextlib import closing
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from unittest.mock import patch

from kernel03.graph import digest, encode, load, require
from verification.compare_release05 import copy_checkout


ROOT = Path(__file__).resolve().parents[1]
NAME = "project-translation"
VERSION = "1.0.0"
EXPECTED = "14e55c7e96d31b5f4c3f84bf9dd3256dd994165eca4ab4f109219536887d7738"
SOURCE = ROOT / "packages" / NAME


def exclusive(path, raw):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("xb") as handle:
        handle.write(raw)


def ordinary(path, directory=False):
    """Check each component before opening it. No resolving links to inspect their targets."""
    require(path.is_absolute() and ".." not in path.parts, "只允许明确的隔离路径")
    for p in (*reversed(path.parents), path):
        info = p.lstat()
        require(
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and (
                stat.S_ISDIR(info.st_mode)
                if directory or p != path
                else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            ),
            "副本路径含链接或类型不符",
        )
    require(str(path.resolve(strict=True)) == str(path), "禁止别名")
    return path


class Lab:
    def __init__(self, root):
        self.root = ordinary(root, directory=True)
        self.code = root / "code"
        self.home = root / "work"
        self.home.mkdir()
        copy_checkout(self.code)
        source = SOURCE / VERSION
        args = ["--source", str(source)]
        self.pin = self.rules("inspect", *args)["digest"]
        require(self.pin == EXPECTED, "源码包与验证基线不一致")
        installed = self.rules("install", *args, "--expected", EXPECTED)
        require(installed["default"] is None, "安装时自动选择了默认版本")
        selected = self.rules(
            "select", "--business", NAME, "--version", VERSION, "--expected", EXPECTED
        )
        require(selected["default"] == VERSION and selected["digest"] == EXPECTED, "选择失败")

    def _process(self, program, args, payload, *, expected_exit=0):
        keep = {"WINDIR", "SYSTEMROOT", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env.update(TMP=str(self.root), TEMP=str(self.root))
        code = "import sys;sys.path.insert(0,sys.argv.pop(1));" + program
        p = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", code, self.code, *args],
            cwd=self.home,
            env=env,
            input=encode(payload).encode(),
            capture_output=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        require(
            p.returncode == expected_exit,
            f"验证进程退出码 {p.returncode}，预期 {expected_exit}。"
            + p.stderr.decode("utf-8", errors="replace")[-1400:],
        )
        if expected_exit:
            require(not p.stdout and not p.stderr, "异常退出前已产生回包或错误")
            return None
        return json.loads(p.stdout)

    def rules(self, *args):
        return self._process(
            "import runpy;runpy.run_module('automation',run_name='__main__')",
            ["rules", *args],
            None,
        )

    def run(self, stage, **args):
        return self._process(
            "from verification.translation_lab05 import worker;worker()",
            [],
            dict(stage=stage, **args),
        )

    def definition(self, task):
        raw = encode(task).encode()
        exclusive(self.home / "batch.json", raw)
        plan = load(SOURCE / "definition.json")
        batch = f"{task['section']}.P{task['first']}-{task['last']}"
        plan["scope"] = [dict(batch=batch, sha256=digest(task))]
        return plan


def _guard(home, *, synthetic_review=False, shared_install=False):
    # safe_home normally resolves fixed, excluded locations just to compare their names.
    # Do not even stat them. Only our real, link-free cwd can ever reach its allow path.
    from jobs import review03

    # Only the reuse lab has sibling projects in a shared temporary installation.
    # Allow each worker its own databases and a read-only catalog, never its peers.
    install = home.parent
    if shared_install:
        install = home.parent.parent
        require(
            home.parent.name in ("estuary", "city", "letter")
            and ordinary(home.parent, directory=True).parent == ROOT.parent
            and install.name.startswith("project05-")
            and ROOT == install / "code",
            "复用演练须使用同一临时安装中的独立项目",
        )

    class Excluded:
        def __init__(self, path):
            self.path = path

        def resolve(self):
            return self.path

    def private_path(value):
        if Path(value) == home:
            return ordinary(home, directory=True)
        # A deny-list entry supports lexical comparison only. No .absolute() for callers.
        require(type(value) is str and value in review03.safe_home.__code__.co_consts, "越界")
        return Excluded(Path(value))

    def audit(event, args):
        if event == "subprocess.Popen" and synthetic_review:
            from hashlib import sha256

            script = ROOT / "extensions/actions04/human.review/run.py"
            program = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(script)]
            expected = subprocess.list2cmdline(program) if os.name == "nt" else program
            require(
                ROOT == install / "code"
                and install.name.startswith("project05-")
                and args[0] in (None, sys.executable)
                and args[1] == expected
                and Path(args[2]).parent == home.parent
                and sha256(ordinary(script).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                == "d321f96688023a4247559b8caa78e0131743a3783c32db6a2c79a8556fcc2b7e",
                "模拟决定仅能调用临时安装中已核对的复核动作",
            )
            return
        if event in ("socket.connect", "subprocess.Popen", "os.system", "os.startfile"):
            raise PermissionError("只允许离线验证")
        if event == "sqlite3.connect":
            from urllib.parse import urlsplit
            from urllib.request import url2pathname

            target = str(args[0])
            catalog = ROOT / "extensions/.local05/catalog.sqlite3"
            if shared_install and target == catalog.as_uri() + "?mode=ro":
                return
            if target.startswith("file:"):
                uri = urlsplit(target)
                require(not uri.netloc, "拒绝网络数据库")
                target = url2pathname(uri.path)
            db = Path(os.path.abspath(target))
            require(db.is_relative_to(home.parent), "非临时数据库")

    sys.addaudithook(audit)
    return patch.object(review03, "Path", private_path)


def _definition(packet):
    from pull05 import plan

    definition = plan.check(packet["plan"])
    require(
        definition["business"] == NAME
        and definition["allowed_hosts"] == ["codex"]
        and definition["events"] == ["manual"]
        and "native" not in definition
        and definition["flow"] is None,
        "只允许独立的离线收件计划",
    )
    return definition


def _schedule(home, definition, adapter):
    from pull05 import plan, relay
    from pull05.exercise import FIRST

    parts = adapter.reading(home, definition["scope"])
    for name, raw in parts.items():
        exclusive(home / "reading" / (name + ".txt"), raw)
    plan.install(home, definition)
    plan.bind(home, "codex", FIRST, home)
    return relay.schedule(home, "offline", definition["name"], "codex", FIRST, "manual")


def _deliver(home, event, pin):
    from pull05 import relay, scheduler
    from pull05.exercise import FIRST

    with scheduler.Scheduler(home) as queue:
        queue.presence(FIRST, "online", ttl=300)
        payload = queue.get(event)["payload"]
        require(payload["package05"] == pin, "入队未锁定版本")
    scheduler.run_once(home, event=event)
    result = relay.deliver(home, event, None)
    require(result["delivery"]["status"] == "mailbox", "离线收件箱未收到")
    return dict(event=event, plan=payload["plan"], pin=pin, flow=payload["flow_hash"])


def _open(home, packet):
    from jobs.registry import adapter_for
    from pull05 import packages, plan

    definition = _definition(packet)
    adapter = adapter_for(NAME)
    pin = packages.bind(adapter, plan.rules_for(definition))
    require(pin["digest"] == EXPECTED, "装载的版本不符")
    event = _schedule(home, definition, adapter)
    return _deliver(home, event, pin)


def _operation(home, packet):
    from jobs.registry import adapter_for
    from pull05 import mcp, scheduler
    from pull05.broker import Broker
    from pull05.exercise import FIRST, receive

    stage = packet["stage"]
    if stage == "reference":
        adapter = adapter_for(NAME)
        return adapter.reference(home.parent / "reference", packet["approved"])
    if stage == "open":
        return _open(home, packet)
    event = packet["event"]
    with closing(Broker(home, event)) as b:
        b.ensure_package()
        if stage == "receive":
            token, confirm = receive(b)
            reply = confirm()
            view = b.seed["fixed"]["handoff"]["view"]
            source = json.loads(reply["work"].rsplit("\n", 1)[1])
            require(source == b.seed["fixed"]["source"], "确认清单有变")
            require(reply["prior_open_questions"] == source["issues"], "交接疑点丢失")
            b.audit()
            return dict(
                token=token,
                ack=b.meta()["ack"],
                instruction=reply["instruction"],
                source=source,
                work=digest(reply["work"]),
                view=digest(view),
                request_bytes=len(encode([view, reply]).encode()),
                **({"skill": reply["skill"]} if "skill" in reply else {}),
            )
        if stage == "row":
            return b.adapter.receipt(home, b.seed["fixed"]["source"])
        if stage == "submit":
            args = dict(event=event, token=packet["token"], answer=packet["answer"])
            return mcp.call(lambda n, a: b.handle(n, a, "codex", FIRST), "submit", args)
        require(stage == "readback", "未知验证动作")
        b.audit()
        status = b.status()
        with scheduler.Scheduler(home) as q:
            row = q.get(event)
            require(not row["decision"] and not row["child"], "发生意外结案或后继")
        forbidden = {
            "native_receipt_verified",
            "window_checked",
            "decision",
            "merged",
            "skill_loaded",
        }
        require(
            status["phase"] == "submitted"
            and status["events"].count("stored") == 1
            and not forbidden.intersection(status["events"]),
            "不得越过收存边界",
        )
        answer = b.meta()["answer"]
        b.validate(answer)
        # Pure negative check only. Never submit a desktop observation to Broker.verify.
        try:
            b.adapter.proof(b.seed["fixed"]["source"], answer)
        except ValueError as exc:
            require("离线收件无原窗凭据" in str(exc), "原窗证明意外失败")
        else:
            raise ValueError("离线结果错误获得原窗证明")
        return dict(
            offline_proof_rejected=True,
            queue=row["state"],
            phase=status["phase"],
            candidate=b.meta()["candidate"],
            events=status["events"],
        )


def worker():
    from automation.plugins import registered

    home = ordinary(Path.cwd(), directory=True)
    require(
        home.name == "work"
        and home.parent.name.startswith("project05-")
        and ROOT == home.parent / "code",
        "只能从独立临时安装运行",
    )
    packet = json.load(sys.stdin)
    with _guard(home), registered():
        try:
            result = _operation(home, packet)
        except ValueError as exc:
            result = dict(rejected=str(exc))
    print(encode(result))
