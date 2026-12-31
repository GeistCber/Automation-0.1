"""Create an unselected book package. Its closing rules must precede the first batch."""

import argparse
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from automation import catalog
from automation.releases.files import check_path
from kernel03.graph import encode, load, require
from pull05.packages import CODE_ROOT

NAME = "project-translation-book"
VERSION = "1.6.0"
BASE = Path(__file__).absolute().parent
VOLUME = "5737a900e6efb11e9829b063a980edb1abdfed522100d0b1798fb5494b4e422a"


def create(dest: Path) -> str:
    dest = dest.absolute()
    check_path(dest.parent, directory=True)
    require(not dest.exists() and not dest.is_relative_to(CODE_ROOT), "须在安装外指定新目录")
    with TemporaryDirectory(dir=dest.parent) as temp:
        stage = Path(temp) / "draft"
        volume = import_module("packages.project-translation.volume_draft")
        require(volume.create(stage) == VOLUME, "连续译校基线不符")
        manifest = load(stage / "manifest.json")
        (stage / "plugin.py").rename(stage / "volume_plugin.py")
        for name in ("plugin", "evidence", "tracks", "archive", "epub", "pdf", "docx"):
            path = BASE / f"final_{name}.py"
            check_path(path)
            target = "plugin.py" if name == "plugin" else path.name
            (stage / target).write_bytes(path.read_bytes())
        flow = load(stage / "workflow.json")
        flow.update(id="book-revision", version=4)
        (stage / "workflow.json").write_bytes(encode(flow).encode())
        code = {
            f"extensions/{NAME}/{VERSION}/{p.name}": sha256(
                p.read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for p in stage.iterdir()
            if p.name != "manifest.json"
        }
        manifest.update(
            id=NAME,
            business=NAME,
            version=VERSION,
            code=code,
            prompt=manifest["prompt"] + "按已批准前文、有效修订和术语依据复核本批。",
        )
        (stage / "manifest.json").write_bytes(encode(manifest).encode())
        _, proposed = catalog.inspect(stage)
        require(not dest.exists(), "目标已存在")
        stage.rename(dest)
        return proposed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, type=Path)
    print(create(parser.parse_args().dest))
