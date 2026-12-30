"""Optional release entry. The original adapter and workflow remain pinned in the bundle."""

from pathlib import Path
import re

from jobs.registry import Job
from jobs.schema import TEXT, obj
from kernel03.graph import decide, digest, load, require
from pull05.skills import SkillUnavailable


def _selection(manifest):
    assets = manifest["skills"]
    if not assets:
        return None
    require(len(assets) == 1, "本流程只允许为单个译校阶段指定一份 Skill")
    path, checksum = next(iter(assets.items()))
    match = re.fullmatch(
        r"skills/candidate/([a-z][a-z0-9_-]*)/([0-9]+\.[0-9]+\.[0-9]+)/SKILL\.md", path
    )
    require(match, "Skill 须指向包内 candidate 阶段的确切标识和版本")
    return dict(
        stage="candidate",
        action="formal.translate",
        id=match[1],
        version=match[2],
        source=f"extensions/{manifest['id']}/{manifest['version']}/{path}",
        sha256=checksum,
        bytes=(Path(__file__).parent / path).stat().st_size,
        package=digest(manifest),
    )


def _stage(flow, selection):
    states = flow["states"]
    stage, action = selection["stage"], selection["action"]
    require(
        states[flow["start"]].get("action") == "formal.prepare"
        and [k for k, v in states.items() if v.get("action") == action] == [stage]
        and decide(flow, flow["start"], "prepared", {})["to"] == stage,
        "Skill 阶段与实际译校动作不符",
    )


def bundled_job(local):
    class Project(local("adapter.py").Project):
        def use_package(self, manifest):
            self.prompt = manifest["prompt"]
            self.selection = _selection(manifest)
            if self.selection:
                _stage(load(Path(__file__).parent / manifest["flow"]), self.selection)
                self.confirm_status = (
                    super().confirm_status
                    + "本阶段仅按 skill 指定的来源、版本和摘要加载 skill.text。"
                    "不可搜索同名项、执行脚本或扩权。加载凭据由宿主独立提供。"
                )

        def bind(self, seed, flow):
            bound = super().bind(seed, flow)
            if self.selection:
                try:
                    _stage(flow, self.selection)
                except ValueError as exc:
                    raise SkillUnavailable("冻结流程不允许在指定阶段调度 Skill") from exc
            return bound

        def request(self, seed):
            request = super().request(seed)
            if self.selection:
                require(seed["package05"]["digest"] == self.selection["package"], "Skill 包不符")
                request["skill"] = self.selection
            return request

    modules = [local(name + ".py") for name in ("sources", "materials", "candidate", "delivery")]

    def factory(*_):
        return Project(*modules)

    row = obj(
        dict(
            file=TEXT,
            bytes={"type": "integer"},
            sha256=TEXT,
            segments={"type": "array", "items": TEXT},
        )
    )
    return Job(factory, obj(dict(attempt=TEXT, batch=TEXT, rows={"type": "array", "items": row})))
