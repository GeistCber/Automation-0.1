"""Build an uninstalled, reviewable release from the frozen single-batch package."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from automation import catalog
from automation.releases.files import IDENTIFIER, VERSION, check_field, check_path
from kernel03.graph import require
from pull05 import packages


BASE = Path(__file__).absolute().parent
ORIGINAL = "14e55c7e96d31b5f4c3f84bf9dd3256dd994165eca4ab4f109219536887d7738"


def create(
    version,
    dest,
    *,
    skill_id=None,
    skill_version=None,
    source=None,
    expected=None,
    same_session=False,
    host_handoff=False,
):
    """Copy only approved bytes into a new draft. No selection, grant or host access."""
    check_field(VERSION, version, "扩展版本")
    require(version != "1.0.0", "不得覆盖原版本")
    require(not (host_handoff and same_session), "同端接续与指定换端须分别选版")
    dest = dest.absolute()
    check_path(dest.parent, directory=True)
    require(
        not dest.exists() and not dest.is_relative_to(packages.CODE_ROOT),
        "草稿须位于安装区外的新目录",
    )
    original = BASE / "1.0.0"
    manifest, pin = catalog.inspect(original)
    require(pin == ORIGINAL, "单批扩展基线不符")
    prefix = f"extensions/{manifest['id']}/{version}/"
    code, skills = {}, {}
    with TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp) / "draft"
        folder.mkdir()
        modules = ["skill_plugin.py"]
        if same_session or host_handoff:
            modules.append("series_plugin.py")
        if host_handoff:
            modules.append("handoff_plugin.py")
        plugin = modules.pop()
        for old, checksum in manifest["code"].items():
            name = old.split("/", 3)[3]
            entry = BASE / plugin if name == "plugin.py" else original / name
            check_path(entry)
            raw = entry.read_bytes()
            actual = sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
            require(name == "plugin.py" or checksum == actual, "原始文件已变")
            (folder / name).write_bytes(raw)
            code[prefix + name] = actual
        for module in modules:
            entry = BASE / module
            check_path(entry)
            raw = entry.read_bytes()
            (folder / entry.name).write_bytes(raw)
            code[prefix + entry.name] = sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if any(x is not None for x in (source, skill_id, skill_version, expected)):
            check_field(IDENTIFIER, skill_id, "Skill 标识")
            check_field(VERSION, skill_version, "Skill 版本")
            require(source is not None and source.name == "SKILL.md", "须明确指定 SKILL.md")
            check_path(source)
            raw = source.read_bytes()
            require(sha256(raw).hexdigest() == expected, "Skill 原字节摘要不符")
            require(raw.decode("utf-8").strip(), "Skill 不能为空")
            name = f"skills/candidate/{skill_id}/{skill_version}/SKILL.md"
            (folder / name).parent.mkdir(parents=True)
            (folder / name).write_bytes(raw)
            skills[name] = expected
        draft = dict(manifest, version=version, code=code, skills=skills)
        (folder / "manifest.json").write_bytes(
            json.dumps(draft, ensure_ascii=False, indent=2).encode()
        )
        _, proposed = catalog.inspect(folder)
        require(not dest.exists(), "草稿目标已存在")
        folder.rename(dest)
    return proposed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--skill-id")
    parser.add_argument("--skill-version")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--expected")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--same-session", action="store_true")
    mode.add_argument("--host-handoff", action="store_true")
    print(create(**vars(parser.parse_args())))


if __name__ == "__main__":
    main()
