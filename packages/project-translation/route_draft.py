"""Build an unselected, separate package for explicitly routed formal batches."""

import argparse
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from automation import catalog
from automation.releases.files import IDENTIFIER, VERSION as SEMVER, check_field, check_path
from kernel03.graph import encode, load, require
from pull05.packages import CODE_ROOT

NAME = "project-translation-route"
VERSION = "1.7.0"
BOOK = "279c44b299dd6863398051e85de5d3a1948489ed45af123f42aa879398191f4b"


def create(dest, *, source=None, skill_id=None, skill_version=None, expected=None):
    dest = Path(dest).absolute()
    check_path(dest.parent, directory=True)
    require(not dest.exists() and not dest.is_relative_to(CODE_ROOT), "须在安装外新建草稿")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "draft"
        book = import_module("packages.project-translation.final_draft")
        require(book.create(stage) == BOOK, "整卷基线不符")
        manifest = load(stage / "manifest.json")
        (stage / "plugin.py").rename(stage / "book_plugin.py")
        # Specialize only the pinned, private draft. Never patch a loaded module or old release.
        archive = stage / "final_archive.py"
        template = archive.read_bytes().replace(b"\r\n", b"\n")
        marker = b'    members["project.json"] = _bytes(vol.project)\n'
        require(template.count(marker) == 1, "整卷归档模板不符")
        archive.write_bytes(
            template.replace(marker, marker + b'    members["route.json"] = _bytes(vol.route)\n')
        )
        for filename in ("route_plugin.py", "skill_plugin.py"):
            src = Path(__file__).with_name(filename)
            check_path(src)
            name = "plugin.py" if filename == "route_plugin.py" else filename
            (stage / name).write_bytes(src.read_bytes())
        workflow = load(stage / "workflow.json")
        workflow.update(id="routed-revision", version=5)
        (stage / "workflow.json").write_bytes(encode(workflow).encode())
        code = {
            f"extensions/{NAME}/{VERSION}/{p.name}": sha256(
                p.read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for p in stage.iterdir()
            if p.name != "manifest.json"
        }
        assets = {}
        if any(item is not None for item in (source, skill_id, skill_version, expected)):
            check_field(IDENTIFIER, skill_id, "Skill 标识")
            check_field(SEMVER, skill_version, "Skill 版本")
            require(source is not None and source.name == "SKILL.md", "须显式指定 Skill")
            check_path(source)
            raw = source.read_bytes()
            require(sha256(raw).hexdigest() == expected and raw.decode().strip(), "Skill 不符")
            path = f"skills/candidate/{skill_id}/{skill_version}/SKILL.md"
            (stage / path).parent.mkdir(parents=True)
            (stage / path).write_bytes(raw)
            assets[path] = expected
        manifest.update(id=NAME, business=NAME, version=VERSION, code=code, skills=assets)
        (stage / "manifest.json").write_bytes(encode(manifest).encode())
        _, pin = catalog.inspect(stage)
        require(not dest.exists(), "草稿目标已存在")
        stage.rename(dest)
        return pin


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--skill-id")
    parser.add_argument("--skill-version")
    parser.add_argument("--expected")
    print(create(**vars(parser.parse_args())))
