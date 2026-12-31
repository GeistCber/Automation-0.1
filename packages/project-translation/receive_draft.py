"""Build an unselected package with a new submit contract, without changing a routed release."""

import argparse
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from automation import catalog
from automation.releases.files import check_path
from kernel03.graph import digest, encode, load, require
from pull05.packages import CODE_ROOT

NAME = "project-translation-receive"
VERSION = "1.8.0"
ROUTED = "b9ee49fb7fa863714496e989c1e0fb243b3be466bdc03cc3c78f4bdbb8bd905b"


def create(dest, *, source=None, skill_id=None, skill_version=None, expected=None):
    dest = Path(dest).absolute()
    check_path(dest.parent, directory=True)
    require(not dest.exists() and not dest.is_relative_to(CODE_ROOT), "在安装外新建草稿")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "draft"
        base = import_module("packages.project-translation.route_draft")
        base.create(
            stage, source=source, skill_id=skill_id, skill_version=skill_version, expected=expected
        )
        manifest = load(stage / "manifest.json")
        require(digest(dict(manifest, skills={})) == ROUTED, "原路线包不符")
        (stage / "plugin.py").rename(stage / "route_plugin.py")
        entry = Path(__file__).with_name("receive_plugin.py")
        check_path(entry)
        (stage / "plugin.py").write_bytes(entry.read_bytes())
        manifest.update(
            id=NAME,
            business=NAME,
            version=VERSION,
            code={
                f"extensions/{NAME}/{VERSION}/{p.name}": sha256(
                    p.read_bytes().replace(b"\r\n", b"\n")
                ).hexdigest()
                for p in stage.iterdir()
                if p.is_file() and p.name != "manifest.json"
            },
        )
        (stage / "manifest.json").write_bytes(encode(manifest).encode())
        _, pin = catalog.inspect(stage)
        require(not dest.exists(), "目标已存在")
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
