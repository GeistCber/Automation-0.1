"""Resolve operator-reviewed data and installed implementations. Never import job input."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from kernel03.graph import digest, load, require


CODE_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = CODE_ROOT / "extensions"


@dataclass(frozen=True)
class Catalog:
    name: str
    default: str
    legacy: str
    approved: dict[str, str]
    restore_missing: Callable[[str, str], None] | None = None


class Unavailable(ValueError):
    """The instance must remain in place until its reviewed release is restored."""


def _file(root, relative):
    path = root / relative
    require(
        path.is_relative_to(root)
        and path.resolve(strict=True) == path
        and path.is_file()
        and path.stat().st_nlink == 1,
        "文件不是已登记目录中的独立文件",
    )
    return path


def _load(catalog, pin):
    version = pin["version"]
    require(
        version in catalog.approved
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        and pin["id"] == catalog.name
        and pin["digest"] == catalog.approved[version],
        "版本未经登记或摘要不符",
    )
    folder = PACKAGE_ROOT / catalog.name / version
    if catalog.restore_missing is not None:
        try:
            folder.lstat()
        except FileNotFoundError:
            # Only the operator's resolver can restore an absent, already pinned
            # directory. Always run the ordinary checks afterwards.
            catalog.restore_missing(version, pin["digest"])
    path = _file(PACKAGE_ROOT, Path(catalog.name) / version / "manifest.json")
    manifest = load(path)
    require(
        digest(manifest) == pin["digest"]
        and manifest["interface"] == "pull05/1"
        and manifest["id"] == catalog.name
        and manifest["version"] == version
        and manifest["code"],
        "清单、接口或版本不符",
    )
    from pull05.runtime_compat import installed_code

    for name, expected in installed_code(manifest["code"]).items():
        data = _file(CODE_ROOT, name).read_bytes().replace(b"\r\n", b"\n")
        require(sha256(data).hexdigest() == expected, "执行实现已变 " + name)
    # Skills are approved data dependencies, never executable paths or global lookups.
    for name, expected in manifest["skills"].items():
        data = _file(path.parent, name).read_bytes()
        require(sha256(data).hexdigest() == expected, "依赖已变 " + name)
    return manifest


def bind(adapter, rules, pin=None, *, legacy=False):
    """Default selection is permitted only for new roots. Historical jobs use a fixed baseline."""
    catalog = getattr(adapter, "catalog", None)
    if catalog is None:
        if pin is not None:
            raise Unavailable("扩展未登记，保留原单待核")
        return None
    try:
        if pin is None:
            version = catalog.legacy if legacy else catalog.default
            pin = dict(
                id=catalog.name,
                version=version,
                digest=catalog.approved[version],
                policy=digest(rules),
            )
        require(pin["policy"] == digest(rules), "授权边界不符")
        adapter.use_package(_load(catalog, pin))
        return pin
    except (OSError, KeyError, TypeError, ValueError) as exc:
        reason = "文件缺失或不可读" if isinstance(exc, OSError) else str(exc)
        raise Unavailable(f"扩展不可用，保留原单待核（{reason}）") from exc


def queued(home, event, attempt, adapter, rules):
    from pull05.scheduler import Scheduler

    with Scheduler(home) as queue:
        row = queue.get(event)
        require(row["attempt"] == attempt, "调度尝试不符")
        pin = row["payload"].get("package05")
        try:
            if row["parent"] and pin != queue.get(row["parent"])["payload"].get("package05"):
                raise Unavailable("扩展与前序绑定不一致")
            return bind(adapter, rules, pin, legacy=True)
        except Unavailable as exc:
            queue.hold(row["scope"], "wait", str(exc))
            raise
