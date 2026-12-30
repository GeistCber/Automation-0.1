"""Cross-process version checks. One private install, independent workspaces, no hosts."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from kernel03.graph import digest, encode, load, require
from verification import project_translation05 as samples
from verification import translation_lab05 as lab


NEXT = "1.0.1"
NAMES = ("pending", "active", "new", "back")
ADD = "本批校记另列需复查的页码。"
EDIT = "只对当前工作单逐项核对脚注编号，保留未决疑点。"


def _command(home, packet):
    from automation import rules
    from jobs.registry import adapter_for
    from pull05 import mcp, relay, scheduler
    from pull05.broker import Broker, dbpath
    from pull05.exercise import FIRST

    op = packet["stage"]
    if op == "queue":
        definition = lab._definition(packet)
        # The event itself must retain its version. Do not pre-bind or pass a pin to schedule.
        event = lab._schedule(home, definition, adapter_for(lab.NAME))
        with scheduler.Scheduler(home) as q:
            row = q.get(event)
        require(row["state"] == "pending" and not dbpath(home, event).exists(), "建单时机不符")
        p = row["payload"]
        return dict(event=event, pin=p["package05"], plan=p["plan"], flow=p["flow_hash"])

    event = packet["event"]
    if op == "skill-permit":
        return rules.main(
            ["skill-permit", "--home", str(home), "--event", event, "--business", lab.NAME]
        )
    if op == "admission":
        with scheduler.Scheduler(home) as q:
            row = q.get(event)
            return dict(queue=row["state"], hold=row["hold"], order=dbpath(home, event).exists())
    if op == "resume-queue":
        with scheduler.Scheduler(home) as q:
            return q.resume(q.get(event)["scope"], "已复核隔离用例的授权")
    if op == "offline-verify":
        with closing(Broker(home, event)) as b:
            require(not b.seed["definition05"].get("native"), "禁止原窗核验")
            require("skill" in b.rt.state()["facts"]["request"], "缺少模拟 Skill")
            return b.verify(FIRST, "synthetic")
    if op == "deliver":
        return lab._deliver(home, event, packet["pin"])
    if op == "retry":
        with scheduler.Scheduler(home) as q:
            p = q.get(event)["payload"]
        key = "other" if packet["fresh"] else "offline"
        return relay.schedule(home, key, p["name"], "codex", FIRST, "manual")
    if op == "state":
        with scheduler.Scheduler(home) as q:
            row = q.get(event)
        if not dbpath(home, event).exists():
            return dict(queue=row["state"], order=None)
        with closing(Broker(home, event)) as b:
            b.ensure_package()
            b.audit()
            status = b.status()
            pin = row["payload"]["package05"]
            require(b.seed["package05"] == pin, "队列和运行库的版本不一致")
            return dict(
                queue=row["state"],
                order=status["phase"],
                claims=status["claims"],
                events=status["events"],
                loaded=b.adapter.flow_path.relative_to(lab.ROOT).as_posix(),
            )
    if op == "correct":
        with closing(Broker(home, event)) as b:
            return b.control("correct", text=EDIT)["phase"]
    if op == "bound":
        info = rules.main(["bound", "--home", str(home), "--event", event])
        version = info["binding"]["version"]
        require(
            Path(info["path"]) == lab.ROOT / "extensions" / lab.NAME / version,
            "登记位置不符",
        )
        return dict(
            pin=info["binding"],
            request=info["request"],
            generation=info["generation"],
            **({"skill": info["skill"]} if "skill" in info else {}),
        )
    if op == "confirm":
        with closing(Broker(home, event)) as b:
            args = dict(event=event, token=packet["token"], ack=packet["ack"])
            result = mcp.call(lambda n, a: b.handle(n, a, "codex", FIRST), "confirm", args)
            b.audit()
            require(result["prior_open_questions"] == b.seed["issues"], "重开丢失交接疑点")
            return result
    require(op in ("receive", "row", "submit", "readback"), "禁止执行其他动作")
    return lab._operation(home, packet)


def worker():
    from automation.plugins import registered

    home = lab.ordinary(Path.cwd(), directory=True)
    require(
        home.name in NAMES
        and home.parent.name.startswith("project05-")
        and lab.ROOT == home.parent / "code",
        "只接受本次版本验证的隔离副本",
    )
    packet = json.load(sys.stdin)
    with lab._guard(home), registered():
        try:
            result = _command(home, packet)
        except ValueError as exc:
            result = dict(rejected=str(exc))
    print(encode(result))


class Order(lab.Lab):
    """Reuse Lab's subprocess transport and the same registry for every version."""

    def __init__(self, install, name):
        require(name in NAMES, "工作区未登记")
        self.root = install.root
        self.code = install.code
        self.home = self.root / name
        self.home.mkdir()

    def run(self, stage, **args):
        return self._process(
            "from verification.translation_versions05 import worker;worker()",
            [],
            dict(stage=stage, **args),
        )

    def action(self, stage, **args):
        return self.run(stage, event=self.queued["event"], **args)

    def queue(self, plan, release):
        self.queued = self.run("queue", plan=plan)
        self.version = release["version"]
        self.prompt = release["prompt"]
        require(
            self.queued["pin"]["digest"] == digest(release)
            and self.queued["pin"]["version"] == self.version
            and self.queued["plan"] == digest(plan),
            "队列绑定不符",
        )

    def receive(self, private):
        opened = self.action("deliver", pin=self.queued["pin"])
        require(opened == self.queued, "投递改变了版本、计划或流程")
        reply = samples._checked_receipt(self, opened) if private else self.action("receive")
        self.grant = reply
        self.source = reply["source"]
        work = self.prompt + "\n" + encode(self.source)
        require(
            reply["work"] == digest(work) and not reply["instruction"],
            "首次下发与指定版本不同",
        )
        self.bound = self.action("bound")
        require(
            self.bound["pin"] == self.queued["pin"]
            and self.bound["request"] == digest(dict(prompt=work)),
            "入队、建单或实际下发的版本不同",
        )

    def reconfirm(self, correction=False):
        r = self.action("confirm", token=self.grant["token"], ack=self.grant["ack"])
        source = self.source
        if correction:
            edit = r["correction"]
            require(
                r["instruction"] == EDIT
                and edit["revision"] == 1
                and edit["attempt"] != source["attempt"]
                and r["submit_token"] != self.grant["token"],
                "纠正未重新签发",
            )
            source = dict(source, attempt=edit["attempt"])
        else:
            require(not r["instruction"] and "correction" not in r, "其他工作单受到纠正")
        require(
            r["work"] == self.prompt + "\n" + encode(source) and self.action("bound") == self.bound,
            "重开后版本或授权漂移",
        )
        return r

    def answer(self, raw):
        lab.exclusive(self.home / "candidate.json", raw)
        row = self.action("row")
        require(row["sha256"] == sha256(raw).hexdigest(), "附件摘要不符")
        return dict(attempt=self.source["attempt"], batch=self.source["batch"]["id"], rows=[row])

    def submit(self, answer, token=None):
        return self.action("submit", token=token or self.grant["token"], answer=answer)

    def evidence(self):
        common = {k: v for k, v in self.source.items() if k != "attempt"}
        state = self.action("state")
        require(
            state["claims"] == 1
            and state["loaded"] == f"extensions/{lab.NAME}/{self.version}/workflow.json",
            "重复领取或装载路径不符",
        )
        return dict(
            **state,
            version=self.version,
            package=self.queued["pin"]["digest"],
            event=self.queued["event"],
            prompt_sha256=sha256(self.prompt.encode()).hexdigest(),
            work=self.grant["work"],
            stable_work=digest(self.prompt + "\n" + encode(common)),
            material=digest(common),
            view=self.grant["view"],
            generation=self.bound["generation"],
        )


def _release(install, original):
    # Generate only test input. The existing CLI creates and verifies the entire new package.
    prompt = install.root / "prompt.txt"
    target = install.root / "draft"
    lab.exclusive(prompt, (original["prompt"] + ADD).encode())
    base = ("--business", lab.NAME, "--from-version", lab.VERSION)
    args = ("--prompt-file", str(prompt), "--dest", str(target))
    draft = install.rules("draft", *base, "--version", NEXT, *args)
    diff = install.rules("diff", *base, "--source", str(target))
    paths = {k.replace(f"/{lab.VERSION}/", f"/{NEXT}/"): h for k, h in original["code"].items()}
    proposed = dict(original, prompt=original["prompt"] + ADD, version=NEXT, code=paths)
    require(
        draft["manifest"] == proposed
        and diff["prompt_changed"]
        and diff["previous"] == lab.EXPECTED
        and diff["proposed"] == draft["digest"] == digest(proposed),
        "草稿包含未授权的差异",
    )
    args = ("install", "--source", str(target), "--expected", digest(proposed))
    require(install.rules(*args)["default"] == lab.VERSION, "安装改变了默认版")
    # Unreferenced versions can be removed, then reinstalled with the same approved hash.
    removed = _manage(install, "remove", proposed)
    require(
        removed["status"] == "removed"
        and not (install.code / "extensions" / lab.NAME / NEXT).exists(),
        "未引用版本未移除",
    )
    require(install.rules(*args)["default"] == lab.VERSION, "重装改变了默认版")
    return proposed


def _manage(install, action, release):
    args = ("--business", lab.NAME, "--version", release["version"])
    return install.rules(action, *args, "--expected", digest(release))


def _protected(install, release):
    try:
        _manage(install, "remove", release)
    except ValueError as exc:
        require("已被工作单引用" in str(exc), "未能证实版本受引用保护")
        return str(exc).strip()
    raise ValueError("错误移除了在用版本")


def _correct(order, raw, revised):
    old = order.answer(raw)
    require(order.action("correct") == "claimed", "纠正后未退回确认")
    early = order.submit(old)["rejected"]
    require("提交令牌失效" in early, "纠正后仍能使用旧许可")
    confirm = order.reconfirm(correction=True)
    new_token = confirm["submit_token"]
    relabeled = dict(old, attempt=confirm["correction"]["attempt"])
    late = order.submit(relabeled)["rejected"]
    stale = order.submit(old, new_token)["rejected"]
    replay = order.submit(relabeled, new_token)["rejected"]
    require(
        "令牌失效" in late and "提交令牌失效" in stale and "旧稿不可换号" in replay,
        "旧许可、旧批次标识或旧稿保护失效",
    )
    # Never label an existing translation as a response to a new instruction.
    if revised:
        (order.home / "candidate.json").rename(order.home / "retired.json")
        fresh = dict(order.answer(revised), attempt=relabeled["attempt"])
        require(order.submit(fresh, new_token)["status"] == "stored", "新稿无法提交")
        require(order.action("readback")["offline_proof_rejected"], "离线稿不应获得原窗证明")
    return dict(
        revision=confirm["correction"]["revision"],
        instruction_hash=digest(EDIT),
        changed_attempt=True,
        changed_submit_token=True,
        old_before_confirm=early,
        old_after_confirm=late,
        old_attempt=stale,
        old_rows_new_attempt=replay,
        corrected_submission="synthetic" if revised else "awaiting_new_candidate",
    )


def exercise(root, prepare, candidate, *, private, revised=None):
    require(not private or revised is None, "不得替真实候选生成修订稿")
    install = lab.Lab(root)
    original = load(lab.SOURCE / lab.VERSION / "manifest.json")
    require(digest(original) == lab.EXPECTED, "原版已改变")
    pending, active, new, back = orders = [Order(install, name) for name in NAMES]
    pending.queue(prepare(pending), original)
    history_args = ("history", "--business", lab.NAME)
    history = install.rules(*history_args)
    require(
        history[-1]["action"] == "retained" and history[-1]["digest"] == lab.EXPECTED,
        "未建单时未保护版本",
    )
    active.queue(prepare(active), original)
    active.receive(private)
    before = dict(pending=pending.action("state"), active=active.action("state"))
    require(
        before["pending"] == dict(queue="pending", order=None)
        and before["active"]["order"] == "confirmed"
        and before["active"]["claims"] == 1,
        "切版时点不对",
    )

    proposed = _release(install, original)
    require(_manage(install, "select", proposed)["default"] == NEXT, "默认选择失败")
    refusals = {"after_select": _protected(install, original)}
    require(pending.action("retry", fresh=False) == pending.queued["event"], "旧事件重复派发")
    new.queue(prepare(new), proposed)
    new.receive(private)
    active.reconfirm()
    pending.receive(private)
    old_answer = active.answer(candidate)
    correction = _correct(pending, candidate, revised)
    new.reconfirm()

    disabled = install.rules("disable", "--business", lab.NAME)
    require(disabled["default"] is None, "未停用")
    refused = active.action("retry", fresh=True)
    require("业务已停用" in refused.get("rejected", ""), "停用后仍允许新根事件")
    refusals["disabled"] = _protected(install, proposed)
    active.reconfirm()
    new.reconfirm()
    stored = active.submit(old_answer)
    require(stored["status"] == "stored", "原在途单无法按原许可提交")

    require(_manage(install, "rollback", original)["default"] == lab.VERSION, "默认回退失败")
    refusals["after_rollback"] = _protected(install, proposed)
    back.queue(prepare(back), original)
    back.receive(private)
    new.reconfirm()
    if private:
        pending.reconfirm(correction=True)
    require(active.submit(old_answer)["status"] == "duplicate", "回退后重复收存")
    status = active.action("readback")
    require(status["candidate"] == digest(old_answer), "旧回执变化")
    record = install.rules("list")[lab.NAME]
    require(
        record["approved"] == {lab.VERSION: lab.EXPECTED, NEXT: digest(proposed)}
        and record["default"] == lab.VERSION,
        "注册版本变化",
    )
    evidence = {o.home.name: o.evidence() for o in orders}
    require(
        evidence["pending"]["order"] == ("submitted" if revised else "confirmed")
        and evidence["active"]["order"] == "submitted"
        and evidence["new"]["order"] == evidence["back"]["order"] == "confirmed",
        "最终工作单状态不符",
    )
    history = install.rules(*history_args)
    for field in ("material", "view"):
        require(len({r[field] for r in evidence.values()}) == 1, "材料或交接变化")
    require(
        len({o.queued["plan"] for o in orders}) == len({o.queued["flow"] for o in orders}) == 1
        and len({o.queued["pin"]["policy"] for o in orders}) == 1
        and len({evidence[n]["stable_work"] for n in ("pending", "active", "back")}) == 1
        and evidence["new"]["stable_work"] != evidence["active"]["stable_work"],
        "流程、权限或工作提示不符",
    )
    return dict(
        mode="isolated_offline",
        private_material=private,
        orders=evidence,
        history=history,
        initial_states=before,
        retained=[r["version"] for r in history if r["action"] == "retained"],
        removal_rejections=refusals,
        disabled_rejection=refused["rejected"],
        correction=correction,
        unchanged_submission=dict(
            **status, attachment=old_answer["rows"][0]["sha256"], replay="duplicate"
        ),
        input_bytes=active.source["input_bytes"],
        reading_bytes=active.source["reading_bytes"],
        paragraphs=len(old_answer["rows"][0]["segments"]),
        plan=active.queued["plan"],
        flow=active.queued["flow"],
        final_default=record["default"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, required=True)
    args = parser.parse_args()
    require(
        args.sample.name in ("antigravity-a", "antigravity-b")
        and args.sample.parent.name == "完整译校对照-05"
        and args.candidates.name == "comparison-05"
        and args.candidates.parent.name == "automation05-native-lab",
        "只接受已核对的实验副本",
    )
    for path in vars(args).values():
        lab.ordinary(path, directory=True)
    path = args.candidates / "codex-b/candidate.json"
    pin = samples.ORIGINALS["codex-b"]
    raw = samples._copy(path, pin)
    with TemporaryDirectory(prefix="project05-") as tmp:
        report = exercise(
            Path(tmp), lambda order: samples._stage(order, args.sample)[0], raw, private=True
        )
    samples._copy(path, pin)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
