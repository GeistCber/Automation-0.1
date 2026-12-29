"""Validate release files without opening the catalog, loading plugins or writing state."""

from hashlib import sha256
import re
import stat

from jobs.compatibility import BUSINESS, BUILTIN, RESERVED_BUSINESSES, RESERVED_DIRECTORIES
from kernel03.graph import load, require, validate_header


FIELDS = {"id", "business", "version", "interface", "prompt", "code", "skills", "flow"}
IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
HASH = re.compile(r"[0-9a-f]{64}")
DEVICE = re.compile(r"(?:aux|nul|con|prn|(?:com|lpt)[1-9¹²³])(?:\.|$)", re.I)


def check_field(pattern, value, field):
    require(isinstance(value, str) and pattern.fullmatch(value), f"{field}格式无效")


def check_identity(business, name):
    for key in (business, name):
        check_field(IDENTIFIER, key, "扩展标识")
        require(not DEVICE.match(key), "禁止 Windows 设备名")
    require(
        business not in RESERVED_BUSINESSES
        and name not in RESERVED_DIRECTORIES
        and (business == BUSINESS) == (name == BUILTIN.name),
        "不能替换内置业务或借用其目录",
    )


def check_path(path, *, directory=False, optional=False):
    require(path.is_absolute(), "需要绝对路径")
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        if optional:
            require(path.resolve() == path, "不能通过链接创建扩展目录")
            return
        raise ValueError("扩展文件或目录缺失") from exc
    require(
        not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and path.resolve() == path
        and (
            stat.S_ISDIR(info.st_mode)
            if directory
            else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        ),
        "扩展目录和文件必须独立，禁止链接",
    )


def _files(folder, allowed_empty=()):
    """Enumerate package-local names without following symlinks or junctions."""
    for child in folder.iterdir():
        directory = stat.S_ISDIR(child.lstat().st_mode)
        check_path(child, directory=directory)
        if directory:
            require(child in allowed_empty or any(child.iterdir()), "扩展含未登记的空目录")
            yield from _files(child, allowed_empty)
        else:
            yield child


def declared_assets(m):
    prefix = f"extensions/{m['id']}/{m['version']}/"
    require(type(m["code"]) is dict and type(m["skills"]) is dict, "扩展文件清单无效")
    require(
        type(m["flow"]) is str
        and m["flow"].endswith(".json")
        and prefix + m["flow"] in m["code"]
        and prefix + "plugin.py" in m["code"],
        "入口 plugin.py 和流程 JSON 必须登记在 code",
    )
    names = {"manifest.json"}
    for kind in ("code", "skills"):
        for path, fingerprint in m[kind].items():
            if kind == "code":
                require(path.startswith(prefix), "实现必须位于当前扩展版本目录")
                path = path[len(prefix) :]
            require(
                path.casefold() not in names
                and all(
                    re.fullmatch(r"[\w-][\w.-]*", part)
                    and not part.endswith(".")
                    and not DEVICE.match(part)
                    and part.casefold() != "__pycache__"
                    for part in path.split("/")
                ),
                "扩展文件路径冲突或越界",
            )
            check_field(HASH, fingerprint, "文件摘要")
            names.add(path.casefold())
            yield path, (fingerprint, kind)


def parents(folder, names):
    return {p for name in names for p in (folder / name).parents if p.is_relative_to(folder)}


def checked_files(folder, m, *, withdrawing=False):
    require(
        type(m) is dict
        and set(m) == FIELDS
        and m["interface"] == "pull05/1"
        and isinstance(m["prompt"], str),
        "扩展清单字段或接口无效",
    )
    check_identity(m["business"], m["id"])
    check_field(VERSION, m["version"], "扩展版本")
    assets = dict(declared_assets(m))
    dirs = parents(folder, assets) if withdrawing else ()
    actual = {p.relative_to(folder).as_posix() for p in _files(folder, dirs)}
    allowed = {"manifest.json", *assets}
    require(actual <= allowed and (withdrawing or actual == allowed), "包中有未登记或缺失的文件")
    for name, (fingerprint, kind) in assets.items():
        if name not in actual:
            continue
        data = (folder / name).read_bytes()
        if kind == "code":
            data = data.replace(b"\r\n", b"\n")
        require(sha256(data).hexdigest() == fingerprint, "扩展文件摘要不符 " + name)
    if not withdrawing:
        validate_header(load(folder / m["flow"]))
    return actual
