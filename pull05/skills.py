"""Pinned, opt-in stage inputs. Never resolve a skill by name or execute an asset."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
import re
import stat

from kernel03.graph import digest, encode, load, require
from pull05 import packages


class SkillUnavailable(packages.Unavailable):
    """The order must wait for an explicit local grant or the exact approved input."""


@dataclass(frozen=True)
class HostLoad:
    """Host adapter's parsed fields and original loader record, never a model response."""

    fields: dict
    record: bytes


def permit(event, target, pin, plan, source, checksum):
    """Return the operator's per-event filename and a disabled grant for review."""
    require(isinstance(event, str) and re.fullmatch("[0-9a-f]{32}", event), "事件格式错误")
    path = packages.PACKAGE_ROOT / ".local05" / f"skill-{event}.json"
    return path, dict(
        enabled=False,
        event=event,
        host=target["host"],
        thread=target["thread"],
        package=pin["digest"],
        plan=plan,
        source=source,
        sha256=checksum,
    )


def _ordinary(root, path):
    """Reject links at each component before opening it, including Windows junctions."""
    part = root
    for name in path.relative_to(root).parts:
        part /= name
        info = part.lstat()
        require(
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and (
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                if part == path
                else stat.S_ISDIR(info.st_mode)
            ),
            "Skill 路径含链接或文件类型错误",
        )
    return info.st_size


def authorize(seed, binding, skill):
    """A package selection is never a grant. Recheck the local switch on each use."""
    pin = seed["package05"]
    path, grant = permit(
        binding["event"],
        binding,
        pin,
        digest(seed["definition05"]),
        skill["source"],
        skill["sha256"],
    )
    try:
        require(_ordinary(packages.CODE_ROOT, path) <= 8192, "授权文件过大")
        require(encode(load(path)) == encode(dict(grant, enabled=True)), "授权不符")
    except (OSError, ValueError, RecursionError):
        raise SkillUnavailable("Skill 未获本单启用权限，保留原单待核") from None


def dispatch(seed, binding, skill, work):
    """Return the exact UTF-8 text separately from work, within the common wire budget."""
    authorize(seed, binding, skill)
    pin = seed["package05"]
    prefix = f"extensions/{pin['id']}/{pin['version']}/"
    source = skill["source"]
    try:
        require(
            skill["package"] == pin["digest"]
            and source.startswith(prefix)
            and "\\" not in source
            and all(p not in ("", ".", "..") and ":" not in p for p in source.split("/")),
            "Skill 来源越界",
        )
        root = packages.CODE_ROOT
        path = root / PurePosixPath(source)
        manifest = root / prefix / "manifest.json"
        _ordinary(root, manifest)
        bundle = load(manifest)
        require(
            digest(bundle) == pin["digest"]
            and bundle["skills"].get(source[len(prefix) :]) == skill["sha256"],
            "Skill 未登记",
        )
        size = _ordinary(root, path)
        raw = path.read_bytes()
        require(
            skill["bytes"] == size == len(raw) and sha256(raw).hexdigest() == skill["sha256"],
            "Skill 已变",
        )
        text = raw.decode("utf-8")
        require(text.strip(), "空 Skill")
    except (OSError, ValueError):
        raise SkillUnavailable("Skill 原文件不可用或已变，保留原单待核") from None
    return dict(_record(seed, binding, skill, work), text=text)


def _record(seed, binding, skill, work):
    return dict(
        **skill,
        event=binding["event"],
        generation=binding["generation"],
        host=binding["host"],
        thread=binding["thread"],
        attempt=binding.get("correction", seed["fixed"]["source"])["attempt"],
        work=digest(work),
        instruction=digest(binding["instruction"]),
        load="unverified",
    )


def check_confirmation(seed, binding, request, work):
    """Bind evidence to the active generation, including an individual correction."""
    saved = binding.get("skill", {})
    expected = _record(seed, binding, request["skill"], work)
    require(encode(saved) == encode(expected), "Skill 确认记录与当前工作单不符")
    if binding["phase"] in ("checking", "review", "closed"):
        checksum = binding.get("skill_receipt", {}).get("record_sha256")
        require(isinstance(checksum, str) and re.fullmatch("[0-9a-f]{64}", checksum), "缺加载记录")
        proof = dict(expected, turn=binding["turn"], load="loaded", record_sha256=checksum)
        require(encode(binding.get("skill_receipt")) == encode(proof), "Skill 加载凭据不符")


def observation(binding, turn, observer):
    """Only a trusted host integration may supply a reader. No agent/CLI JSON is accepted."""
    link = binding.get("native_link")
    require(
        link and link.get("turn") == turn and callable(observer),
        "Skill 未验证加载，缺少绑定宿主的独立凭据",
    )
    report = observer(binding["host"], binding["thread"], turn)
    expected = dict(binding["skill"], turn=turn, load="loaded")
    require(
        isinstance(report, HostLoad)
        and type(report.record) is bytes
        and report.record.strip()
        and encode(report.fields) == encode(expected),
        "Skill 未验证加载，宿主凭据与本轮确认记录不符",
    )
    return dict(expected, record_sha256=sha256(report.record).hexdigest())
