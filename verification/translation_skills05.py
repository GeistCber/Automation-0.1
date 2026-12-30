"""Exercise one pinned skill in disposable installs. No real skill, host or account."""

import argparse
from contextlib import closing
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from kernel03.graph import digest, encode, load, require
from verification import project_translation05 as samples
from verification import translation_lab05 as lab
from verification import translation_versions05 as versions


CONTENT = "离线占位内容。  \r\n第二行。\r\n".encode()
SHA = sha256(CONTENT).hexdigest()
ASSET = "skills/candidate/fixture/2.3.4/SKILL.md"


def original():
    return load(lab.SOURCE / lab.VERSION / "manifest.json")


def release(install, version="1.1.0", *, selected=True):
    """Make a real candidate package with synthetic data, then inspect, install and select."""
    build = import_module("packages.project-translation.skill_draft")
    folder = install.root / version
    options = {}
    if selected:
        file = install.root / "fixture" / version / "SKILL.md"
        lab.exclusive(file, CONTENT)
        options = dict(source=file, skill_id="fixture", skill_version="2.3.4", expected=SHA)
    pin = build.create(version, folder, **options)
    info = install.rules("inspect", "--source", str(folder))
    candidate = info["manifest"]
    require(
        info["digest"] == pin == digest(candidate)
        and candidate["skills"] == ({ASSET: SHA} if selected else {})
        and candidate["prompt"] == original()["prompt"]
        and (folder / "workflow.json").read_bytes()
        == (lab.SOURCE / lab.VERSION / "workflow.json").read_bytes(),
        "扩展草稿差异超出预期",
    )
    install.rules("install", "--source", str(folder), "--expected", pin)
    require(versions._manage(install, "select", candidate)["default"] == version, "选择失败")
    return candidate


def permission(order):
    preview = order.action("skill-permit")
    path = Path(preview["path"])
    event = order.queued["event"]
    require(
        path == order.code / "extensions" / ".local05" / f"skill-{event}.json"
        and not path.exists()
        and preview["grant"]["enabled"] is False
        and preview["grant"]["event"] == event
        and preview["grant"]["source"] == f"extensions/{lab.NAME}/{order.version}/{ASSET}"
        and preview["grant"]["package"] == order.queued["pin"]["digest"]
        and preview["grant"]["plan"] == order.queued["plan"]
        and preview["grant"]["sha256"] == SHA,
        "授权预览错误或擅自开启",
    )
    return path, preview["grant"]


def allow(order):
    path, grant = permission(order)
    lab.exclusive(path, encode(dict(grant, enabled=True)).encode())
    return path


def receive(order, private):
    """Check the actual wire data and the durable record independently of the prompt."""
    opened = order.action("deliver", pin=order.queued["pin"])
    require(opened == order.queued, "未能投递指定版本 " + opened.get("rejected", ""))
    result = samples._checked_receipt(order, opened) if private else order.action("receive")
    order.grant = result
    order.source = result["source"]
    order.bound = order.action("bound")
    skill = result["skill"]
    saved = order.bound["skill"]
    require(
        skill == dict(saved, text=CONTENT.decode())
        and saved["bytes"] == len(CONTENT)
        and saved["sha256"] == SHA
        and saved["source"] == f"extensions/{lab.NAME}/{order.version}/{ASSET}"
        and saved["stage"] == "candidate"
        and saved["action"] == "formal.translate"
        and saved["version"] == "2.3.4"
        and saved["package"] == order.queued["pin"]["digest"]
        and saved["event"] == order.queued["event"]
        and saved["load"] == "unverified"
        and saved["attempt"] == order.source["attempt"]
        and saved["work"] == result["work"] == digest(order.prompt + "\n" + encode(order.source)),
        "调度来源、阶段、字节或凭据不符",
    )
    return result


def exercise(root, prepare, *, private):
    """Switch with one pending and one confirmed order. No candidate is attributed to a skill."""
    install = lab.Lab(root)
    base = original()
    pending, active, new, plain = orders = [
        versions.Order(install, name) for name in versions.NAMES
    ]
    pending.queue(prepare(pending), base)
    active.queue(prepare(active), base)
    active.receive(private)
    selected = release(install)
    new.queue(prepare(new), selected)
    pending.receive(private)
    allow(new)
    unselected = release(install, "1.1.1", selected=False)
    plain.queue(prepare(plain), unselected)
    plain.receive(private)
    selected_reply = receive(new, private)
    versions._manage(install, "rollback", base)
    for order in orders:
        response = order.reconfirm()
        require(("skill" in response) == (order is new), "换版导致错误调度")
        if order is new:
            require(response["skill"] == selected_reply["skill"], "重开后调度变化")
    evidence = {o.home.name: o.evidence() for o in orders}
    for key in ("material", "stable_work", "view", "prompt_sha256", "order", "events"):
        require(len({encode(row[key]) for row in evidence.values()}) == 1, key + " 发生漂移")
    for key in ("flow", "plan"):
        require(len({o.queued[key] for o in orders}) == 1, key + " 发生漂移")
    require(
        pending.grant["request_bytes"]
        == active.grant["request_bytes"]
        == plain.grant["request_bytes"]
        < new.grant["request_bytes"],
        "可选依赖未按实际大小计量",
    )
    if private:
        baseline = evidence["pending"]
        require(
            baseline["material"]
            == "b1be96a440910eb5c623d53bc46b91aacfe30f38bc5bb7d9ee9f2c4c92e6ba37"
            and baseline["stable_work"]
            == "acce520def457af87d2e508c21f504c830fb6711ea75257cbf03c18a9ec4aa68"
            and pending.grant["request_bytes"] == 4740,
            "与调整前的独立副本基线不符",
        )
    return dict(
        mode="isolated_offline",
        versions=[o.version for o in orders],
        bytes=[o.grant["request_bytes"] for o in orders],
        skill=new.bound["skill"]["load"],
        stage=new.bound["skill"]["stage"],
        skill_sha256=SHA,
        material=evidence["new"]["material"],
        stable_work=evidence["new"]["stable_work"],
        flow=pending.queued["flow"],
        plan=pending.queued["plan"],
        events=evidence["new"]["events"],
        reading_bytes=new.source["reading_bytes"],
    )


def simulation():
    """Run a synthetic transcript through the evidence gate, never through a real endpoint."""
    from automation import plugins, rules
    from jobs.registry import adapter_for
    from pull05 import bridge, plan, relay, scheduler, skills
    from pull05.broker import Broker
    from pull05.exercise import receive as claim
    from verification import test_native_proof05 as sim
    from verification.edition_chain05 import append
    from verification.test_project_translation05 import proposal

    home = lab.ordinary(Path.cwd(), directory=True)
    require(
        home.name == "new"
        and home.parent.name.startswith("project05-")
        and home.parent / "code" == lab.ROOT,
        "只允许模拟安装",
    )
    transcript = home / "synthetic.jsonl"
    with (
        lab._guard(home),
        plugins.registered(),
        patch.object(bridge, "_codex", return_value=transcript),
    ):
        definition = dict(lab._definition(dict(plan=json.load(sys.stdin))), native=True)
        adapter = adapter_for(lab.NAME)
        for name, raw in adapter.reading(home, definition["scope"]).items():
            lab.exclusive(home / "reading" / (name + ".txt"), raw)
        plan.install(home, definition)
        plan.bind(home, "codex", sim.TARGET, home)
        event = relay.schedule(
            home, "simulation", definition["name"], "codex", sim.TARGET, "manual"
        )
        preview = rules.main(
            ["skill-permit", "--home", str(home), "--event", event, "--business", lab.NAME]
        )
        path = lab.ROOT / "extensions" / ".local05" / f"skill-{event}.json"
        require(Path(preview["path"]) == path, "模拟授权位置错误")
        lab.exclusive(path, encode(dict(preview["grant"], enabled=True)).encode())
        append(transcript, dict(type="session_meta", payload=dict(id=sim.TARGET)))
        with scheduler.Scheduler(home) as q:
            q.presence(sim.TARGET, "online")
        packet = bridge.pump(home, "codex", sim.TARGET, source=sim.SOURCE)
        append(transcript, sim.START, sim.message(packet["message"]))
        with closing(Broker(home, event)) as b:
            token, confirm = claim(b)
            reply = confirm()
            skill = reply["skill"]
            require(skill.pop("text").encode() == CONTENT, "收到的测试依赖字节改变")
            lab.exclusive(home / "candidate.json", encode(proposal()).encode())
            source = b.seed["fixed"]["source"]
            row = b.adapter.receipt(home, source)
            answer = dict(attempt=source["attempt"], batch=source["batch"]["id"], rows=[row])
            args = dict(event=event, token=token, answer=answer)
            result = b.handle("submit", args, "codex", sim.TARGET)
            append(transcript, sim.execution(encode(result)), sim.DONE)
            for reader in (None, lambda *_: skills.HostLoad(skill, b"stale")):
                try:
                    b.verify(sim.TARGET, sim.TURN, skill_observer=reader)
                except ValueError as exc:
                    require("未验证加载" in str(exc), "未到达加载核验")
                else:
                    raise ValueError("仅有候选回执或旧加载记录就进入复核")
                require(b.meta()["phase"] == "submitted", "核验失败改变状态")
            record = dict(skill, turn=sim.TURN, load="loaded")
            raw = encode(record).encode()

            def reader(host, thread, turn):
                require((host, thread, turn) == ("codex", sim.TARGET, sim.TURN), "观察目标不符")
                return skills.HostLoad(json.loads(raw), raw)

            state = b.verify(sim.TARGET, sim.TURN, skill_observer=reader)
            require(state["skill"]["record_sha256"] == sha256(raw).hexdigest(), "加载记录不符")
        with closing(Broker(home, event)) as reopened:
            reopened.audit()
            require(reopened.verify(sim.TARGET, sim.TURN) == state, "重开重复验收")
            print(encode(dict(simulated=True, phase=state["phase"], events=state["events"])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, required=True)
    sample = parser.parse_args().sample
    require(
        sample.name in ("antigravity-a", "antigravity-b")
        and sample.parent.name == "完整译校对照-05",
        "仅接受已核准的脱敏副本",
    )
    lab.ordinary(sample, directory=True)
    with TemporaryDirectory(prefix="project05-") as tmp:
        result = exercise(Path(tmp), lambda o: samples._stage(o, sample)[0], private=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
