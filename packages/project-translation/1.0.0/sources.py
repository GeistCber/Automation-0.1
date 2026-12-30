"""Read pinned local data only. Never follow a path supplied by a manuscript or a candidate."""

from hashlib import sha256
import json
from pathlib import Path
import re
import stat

from kernel03.graph import require


def fingerprint(raw):
    return sha256(raw).hexdigest()


def _unique(pairs):
    require(len(pairs) == len(dict(pairs)), "重复的 JSON 字段")
    return dict(pairs)


def parse(raw):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)


def independent(path, directory):
    info = path.lstat()
    require(
        not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and (
            stat.S_ISDIR(info.st_mode)
            if directory
            else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        ),
        "材料须为独立目录及普通文件",
    )
    return info


def read(home, relative, limit):
    require(isinstance(relative, str), "材料路径无效")
    parts = relative.split("/")
    require(
        all(
            re.fullmatch(r"[\w·（）()， .-]+", name)
            and not name.endswith((".", " "))
            and not re.match(r"(?i)^(?:com[1-9¹²³]|lpt[1-9¹²³]|con|aux|prn|nul) *(?:\.|$)", name)
            for name in parts
        ),
        "只允许副本内的相对路径",
    )
    root = Path(home).absolute()
    for parent in (*reversed(root.parents), root):
        independent(parent, True)
    path = root
    for name in parts[:-1]:
        path /= name
        independent(path, True)
    path /= parts[-1]
    size = independent(path, False).st_size
    require(0 < size <= limit, "材料或候选超限或为空")
    with path.open("rb") as file:
        raw = file.read(size + 1)
    require(len(raw) == size, "读取中材料长度改变")
    return raw


def reference(home, approved, config):
    """Audit historical sources as opaque bytes. No original instructions enter the model job."""
    refs = config["sources"]
    require(set(approved) == set(refs), "原版来源不完整")
    result = {}
    for role, path in refs.items():
        raw = read(home, path, config["input_bytes"])
        require(fingerprint(raw) == approved[role], "原版文件字节不符 " + role)
        result[role] = dict(bytes=len(raw), sha256=approved[role], crlf=raw.count(b"\r\n"))
    return result


def inputs(home, scope, config):
    raw = read(home, "batch.json", 32768)
    require(fingerprint(raw) == scope["sha256"], "批次说明与授权摘要不符")
    task = parse(raw)
    fields = {
        "profile",
        "root",
        "section",
        "first",
        "last",
        "pages",
        "parallel_pages",
        "terms",
        "issues",
        "files",
    }
    require(
        type(task) is dict and set(task) == fields and task["profile"] == config["profile"],
        "只接收指定的脱敏正式译校批次",
    )
    root = task["root"]
    require(isinstance(root, str) and "/" not in root, "项目根须为副本内一级目录")
    files = task["files"]
    named = config["rules"] + config["context"]
    require(
        type(files) is dict
        and set(files) == {"brief", "book", "source", "aux", "parallel", *named},
        "材料角色不匹配",
    )
    values, seen = {}, set()
    remaining = config["input_bytes"]
    for role, entry in files.items():
        require(type(entry) is dict and set(entry) == {"path", "sha256"}, "文件清单字段不符")
        name = entry["path"]
        require(isinstance(name, str) and name.casefold() not in seen, "材料路径重复")
        seen.add(name.casefold())
        if role in named:
            require(name == config["sources"][role], "提示词相对来源不符")
        elif role == "brief":
            require(name == "work.md", "批次说明位置不符")
        else:
            require(name.endswith(".md" if role == "aux" else ".json"), "材料类型不符")
        path = name if role == "brief" else root + "/" + name
        body = read(home, path, remaining)
        require(fingerprint(body) == entry["sha256"], "材料字节已变 " + role)
        remaining -= len(body)
        values[role] = body
    return task, values, config["input_bytes"] - remaining
