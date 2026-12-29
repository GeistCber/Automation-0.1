"""Produce a new, unapproved release directory. Never modify an installed version."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from jobs.compatibility import BUILTIN, BUSINESS, builtin_assets
from kernel03.graph import require
from pull05 import packages
from . import catalog


def create(business, original, version, destination, prompt_file=None):
    require(catalog.VERSION.fullmatch(version) and original != version, "请指定不同的新版本")
    target = Path(destination).absolute()
    catalog._independent(target.parent, directory=True)
    require(
        not target.exists() and not target.is_relative_to(packages.CODE_ROOT),
        "草稿须写入安装区之外的全新目录",
    )
    folder, base = catalog.verify(business, original)
    prompt = base["prompt"]
    if prompt_file:
        path = prompt_file.absolute()
        catalog._independent(path)
        prompt = path.read_bytes().decode("utf-8")
        require(prompt.strip(), "提示词不能为空")
    if business == BUSINESS and original in BUILTIN.approved:
        assets = builtin_assets()
        flow = "flow.json"
    else:
        assets = {name: folder / name for name, _ in catalog._assets(base)}
        flow = base["flow"]
    prefix = f"extensions/{base['id']}/{version}/"
    code = {}
    with TemporaryDirectory(dir=target.parent) as tmp:
        new = Path(tmp) / "release"
        new.mkdir()
        for name, path in assets.items():
            catalog._independent(path)
            data = path.read_bytes()
            if name not in base["skills"]:
                code[prefix + name] = sha256(data.replace(b"\r\n", b"\n")).hexdigest()
            file = new / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        manifest = dict(
            base, version=version, business=business, code=code, prompt=prompt, flow=flow
        )
        (new / "manifest.json").write_bytes(
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        )
        catalog.inspect(new)
        require(not target.exists(), "目标已存在")
        new.rename(target)
