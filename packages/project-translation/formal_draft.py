"""Assemble the formal single-batch package outside the installation, without selecting it."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from automation import catalog
from automation.releases.files import check_path
from kernel03.graph import encode, require
from pull05.packages import CODE_ROOT

NAME = "project-translation-formal"
VERSION = "1.4.0"
BASE = Path(__file__).absolute().parent
ORIGINAL = "14e55c7e96d31b5f4c3f84bf9dd3256dd994165eca4ab4f109219536887d7738"


def create(dest: Path) -> str:
    """Reuse the reviewed reader and submit schema. A separate job owns the output gate."""
    dest = dest.absolute()
    check_path(dest.parent, directory=True)
    require(not dest.exists() and not dest.is_relative_to(CODE_ROOT), "请指定安装外的新目录")
    original = BASE / "1.0.0"
    manifest, pin = catalog.inspect(original)
    require(pin == ORIGINAL, "单批扩展基线不符")
    files = {}
    for key, checksum in manifest["code"].items():
        name = key.split("/", 3)[3]
        path = original / name
        check_path(path)
        raw = path.read_bytes()
        require(sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == checksum, "原件变化")
        files["intake.py" if name == "plugin.py" else name] = raw
    flow = json.loads(files["workflow.json"])
    flow.update(id="formal-revision", version=2)
    flow["states"]["human"]["label"] = "核对逐段差异、审校意见和目标底稿"
    flow["states"]["accepted"]["label"] = "本稿获批，另待合入及成品验收"
    flow["states"]["rejected"]["label"] = "本稿封存，仅退修允许另行申请修订"
    files["workflow.json"] = encode(flow).encode()
    for module in ("plugin", "review", "delivery", "template"):
        path = BASE / f"formal_{module}.py"
        check_path(path)
        files[path.name if module != "plugin" else "plugin.py"] = path.read_bytes()
    prefix = f"extensions/{NAME}/{VERSION}/"
    code = {prefix + n: sha256(v.replace(b"\r\n", b"\n")).hexdigest() for n, v in files.items()}
    prompt = manifest["prompt"].replace(
        "仅提交候选", "按 units 逐段翻译。退修时对照退回稿和审校意见。仅提交 candidate 指定的新稿"
    )
    draft = dict(manifest, id=NAME, business=NAME, version=VERSION, code=code, prompt=prompt)
    with TemporaryDirectory(dir=dest.parent) as temp:
        folder = Path(temp) / "draft"
        folder.mkdir()
        for name, raw in {**files, "manifest.json": encode(draft).encode()}.items():
            (folder / name).write_bytes(raw)
        _, proposed = catalog.inspect(folder)
        require(not dest.exists(), "草稿已存在")
        folder.rename(dest)
    return proposed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, type=Path)
    print(create(parser.parse_args().dest))
