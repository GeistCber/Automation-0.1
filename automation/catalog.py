"""Operator-approved local releases. Reading or installing data never imports a plugin."""

from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory

from jobs.compatibility import BUSINESS, BUILTIN, RESERVED_BUSINESSES, RESERVED_DIRECTORIES
from kernel03.graph import digest, load, require, validate_header
from pull05 import packages


FIELDS = {"id", "business", "version", "interface", "prompt", "code", "skills", "flow"}
IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
HASH = re.compile(r"[0-9a-f]{64}")
DEVICE = re.compile(r"(?:aux|nul|con|prn|(?:com|lpt)[1-9¹²³])(?:\.|$)", re.I)


def _check(pattern, value, field):
    require(isinstance(value, str) and pattern.fullmatch(value), f"{field}格式无效")


def _identity(business, name):
    for key in (business, name):
        _check(IDENTIFIER, key, "扩展标识")
        require(not DEVICE.match(key), "禁止 Windows 设备名")
    require(
        business not in RESERVED_BUSINESSES
        and name not in RESERVED_DIRECTORIES
        and (business == BUSINESS) == (name == BUILTIN.name),
        "不能替换内置业务或借用其目录",
    )


def _independent(path, *, directory=False, optional=False):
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
        _independent(child, directory=directory)
        if directory:
            require(child in allowed_empty or any(child.iterdir()), "扩展含未登记的空目录")
            yield from _files(child, allowed_empty)
        else:
            yield child


def _assets(m):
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
            _check(HASH, fingerprint, "文件摘要")
            names.add(path.casefold())
            yield path, (fingerprint, kind)


def _manifest(folder):
    _independent(folder, directory=True)
    _independent(folder / "manifest.json")
    return load(folder / "manifest.json")


def _checked_files(folder, m, *, withdrawing=False):
    require(
        type(m) is dict
        and set(m) == FIELDS
        and m["interface"] == "pull05/1"
        and isinstance(m["prompt"], str),
        "扩展清单字段或接口无效",
    )
    _identity(m["business"], m["id"])
    _check(VERSION, m["version"], "扩展版本")
    assets = dict(_assets(m))
    dirs = _parents(folder, assets) if withdrawing else ()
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


def inspect(source: Path) -> tuple[dict, str]:
    """Check source data and compute the proposed digest without granting approval."""
    folder = Path(source).absolute()
    manifest = _manifest(folder)
    _checked_files(folder, manifest)
    return manifest, digest(manifest)


def _inspect(folder, expected):
    _check(HASH, expected, "预期清单摘要")
    m = _manifest(folder)
    require(digest(m) == expected, "扩展清单与预期摘要不符")
    return m, _checked_files(folder, m)


@contextmanager
def _database(*, create=False, write=False):
    root = packages.PACKAGE_ROOT
    directory = root / ".local05"
    path = directory / "catalog.sqlite3"
    for folder in (root, directory):
        _independent(folder, directory=True, optional=True)
        if create:
            folder.mkdir(exist_ok=True)
            _independent(folder, directory=True)
    for suffix in ("", "-journal", "-wal", "-shm"):
        _independent(path.with_name(path.name + suffix), optional=True)
    if not create and not path.exists():
        require(not write, "业务未登记")
        yield None
        return
    mode = "rwc" if create else "rw" if write else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        if create:
            # A failed first install must leave an empty, readable catalog.
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS jobs(business TEXT PRIMARY KEY,"
                "name TEXT NOT NULL UNIQUE,selected TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS releases(business TEXT,version TEXT,"
                "hash TEXT NOT NULL,PRIMARY KEY(business,version))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS history(seq INTEGER PRIMARY KEY,"
                "at TEXT DEFAULT CURRENT_TIMESTAMP,action TEXT,business TEXT,"
                "version TEXT,hash TEXT,previous TEXT)"
            )
            db.commit()
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def _records(db):
    result = {}
    if db is None:
        return result
    for business, name, default in db.execute("SELECT business,name,selected FROM jobs"):
        _identity(business, name)
        result[business] = {"id": name, "default": default, "approved": {}}
    for business, version, fingerprint in db.execute("SELECT business,version,hash FROM releases"):
        _check(VERSION, version, "登记版本")
        _check(HASH, fingerprint, "登记摘要")
        require(business in result, "登记的业务缺失")
        require(business != BUSINESS or version not in BUILTIN.approved, "内置版本不得覆盖")
        result[business]["approved"][version] = fingerprint
    for business, item in result.items():
        require(
            item["default"] is None
            or item["default"] in item["approved"]
            or (business == BUSINESS and item["default"] in BUILTIN.approved),
            "当前版本未登记",
        )
    return result


def records() -> dict:
    with _database() as db:
        return {k: v for k, v in _records(db).items() if v["approved"] or k == BUSINESS}


def _verified(business, version, entries):
    _check(VERSION, version, "扩展版本")
    if business == BUSINESS and version in BUILTIN.approved:
        pin = dict(id=BUILTIN.name, version=version, digest=BUILTIN.approved[version])
        return packages.PACKAGE_ROOT / BUILTIN.name / version, packages._load(BUILTIN, pin)
    entry = entries.get(business)
    require(entry and version in entry["approved"], "扩展版本未登记")
    folder = packages.PACKAGE_ROOT / entry["id"] / version
    manifest, _ = _inspect(folder, entry["approved"][version])
    require(
        (manifest["business"], manifest["id"], manifest["version"])
        == (business, entry["id"], version),
        "登记与扩展身份不符",
    )
    return folder, manifest


def verify(business: str, version: str) -> tuple[Path, dict]:
    return _verified(business, version, records())


def _history(db, action, business, version, fingerprint, previous):
    db.execute(
        "INSERT INTO history(action,business,version,hash,previous) VALUES(?,?,?,?,?)",
        (action, business, version, fingerprint, previous),
    )


def history(business: str) -> list[dict]:
    with _database() as db:
        if db is None:
            return []
        db.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in db.execute(
                "SELECT seq,at,action,business,version,hash AS digest,previous "
                "FROM history WHERE business=? ORDER BY seq",
                (business,),
            )
        ]


def _slot(action, expected):
    _check(HASH, expected, "预期清单摘要")
    slot = packages.PACKAGE_ROOT / ".local05" / f"{action}-{expected}"
    _independent(slot, directory=True, optional=True)
    return slot


def _publish(source, files, target, expected):
    """A durable, empty marker distinguishes a post-rename crash from an unmanaged copy."""
    marker = _slot("install", expected)
    require(not _slot("withdraw", expected).exists(), "上次撤销未完成，请先重试同一移除命令")
    require(not marker.exists() or not any(marker.iterdir()), "安装标记内容异常")
    if target.exists():
        require(marker.exists(), "禁止覆盖已有版本目录")
        _inspect(target, expected)
        return
    with TemporaryDirectory(dir=marker.parent) as staging:
        ready = Path(staging) / "ready"
        for filename in files:
            dest = ready / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / filename, dest)
        _inspect(ready, expected)
        target.parent.mkdir(exist_ok=True)
        _independent(target.parent, directory=True)
        _independent(ready, directory=True)
        require(
            target.resolve() == target and not target.exists() and not target.is_symlink(),
            "版本目录冲突",
        )
        marker.mkdir(exist_ok=True)
        ready.rename(target)


def _published(expected):
    marker = _slot("install", expected)
    if marker.exists():
        marker.rmdir()


def install(source: Path, expected: str) -> dict:
    """Publish one checked, independent copy. Never auto-promote the installed release."""
    source = Path(source).absolute()
    m, files = _inspect(source, expected)
    business, name, version = m["business"], m["id"], m["version"]
    require(business != BUSINESS or version not in BUILTIN.approved, "内置版本不可覆盖")
    root = packages.PACKAGE_ROOT
    folder = root / name
    target = folder / version
    with _database(create=True, write=True) as db:
        entries = _records(db)
        if business in entries:
            item = entries[business]
            require(item["id"] == name, "同一业务不可更换扩展标识")
            default = item["default"]
            if version in item["approved"]:
                require(item["approved"][version] == expected, "同一版本清单冲突")
                _verified(business, version, entries)
                _published(expected)
                return dict(
                    status="unchanged",
                    business=business,
                    id=name,
                    version=version,
                    digest=expected,
                    default=default,
                )
        else:
            require(all(r["id"] != name for r in entries.values()), "扩展标识已登记")
            default = BUILTIN.default if business == BUSINESS else None
            db.execute("INSERT INTO jobs VALUES(?,?,?)", (business, name, default))
        _independent(folder, directory=True, optional=True)
        require(
            not db.execute(
                "SELECT 1 FROM history WHERE business=? AND version=? "
                "AND action='install' AND hash<>?",
                (business, version, expected),
            ).fetchone(),
            "历史版本清单冲突",
        )
        _publish(source, files, target, expected)
        db.execute("INSERT INTO releases VALUES(?,?,?)", (business, version, expected))
        _history(db, "install", business, version, expected, default)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if _records(db)[business]["approved"].get(version) == expected:
            _published(expected)
    return dict(
        status="installed",
        business=business,
        id=name,
        version=version,
        digest=expected,
        default=default,
    )


def select(business: str, version: str | None, expected: str | None) -> dict:
    """Activate an explicitly approved revision, or disable selection for new tasks."""
    with _database(create=business == BUSINESS, write=True) as db:
        if business == BUSINESS:
            db.execute(
                "INSERT OR IGNORE INTO jobs VALUES(?,?,?)",
                (BUSINESS, BUILTIN.name, BUILTIN.default),
            )
        entries = _records(db)
        require(business in entries, "业务未登记")
        item = entries[business]
        if version is None:
            require(expected is None, "停用时无需版本摘要")
        else:
            _check(HASH, expected, "预期清单摘要")
            _, manifest = _verified(business, version, entries)
            require(digest(manifest) == expected, "目标版本摘要不符")
        status = "unchanged"
        if item["default"] != version:
            status = "disabled" if version is None else "selected"
            db.execute("UPDATE jobs SET selected=? WHERE business=?", (version, business))
            _history(db, status, business, version, expected, item["default"])
    return dict(
        status=status,
        business=business,
        id=item["id"],
        version=version,
        digest=expected,
        default=version,
    )


def _external(db, business, version, expected):
    _check(HASH, expected, "预期清单摘要")
    entries = _records(db)
    item = entries.get(business)
    require(item and item["approved"].get(version) == expected, "外部版本未登记或摘要不符")
    directory, _ = _verified(business, version, entries)
    retained = db.execute(
        "SELECT 1 FROM history WHERE business=? AND version=? AND action='retained'",
        (business, version),
    ).fetchone()
    return item, directory, retained


def retain(business: str, version: str, expected: str) -> None:
    """Pin a referenced release permanently before handing its implementation to a task."""
    with _database(write=True) as db:
        item, _, retained = _external(db, business, version, expected)
        if not retained:
            _history(db, "retained", business, version, expected, item["default"])


def _parents(folder, names):
    return {p for name in names for p in (folder / name).parents if p.is_relative_to(folder)}


def _discard(folder, expected):
    """Keep the verified manifest until last so a partial withdrawal can be retried."""
    _independent(folder, directory=True)
    if not any(folder.iterdir()):
        folder.rmdir()
        return
    manifest = _manifest(folder)
    require(digest(manifest) == expected, "撤销目录清单不符")
    names = _checked_files(folder, manifest, withdrawing=True)
    directories = _parents(folder, dict(_assets(manifest)))
    for name in names - {"manifest.json"}:
        path = folder / name
        _independent(path)
        require(path.is_relative_to(folder), "卸载路径越界")
        path.unlink()
    for path in sorted(directories - {folder}, key=lambda p: len(p.parts), reverse=True):
        if path.exists():
            _independent(path, directory=True)
            path.rmdir()
    _independent(folder / "manifest.json")
    (folder / "manifest.json").unlink()
    folder.rmdir()


def remove(business: str, version: str, expected: str) -> dict:
    """Withdraw only an unused, inactive, independently installed version."""
    _check(VERSION, version, "扩展版本")
    with _database(write=True) as db:
        staging = _slot("withdraw", expected)
        item = _records(db).get(business)
        require(item and item["default"] != version, "业务未登记或当前默认版本不可移除")
        if version in item["approved"]:
            require(item["approved"][version] == expected, "外部版本摘要不符")
            directory = packages.PACKAGE_ROOT / item["id"] / version
            if staging.exists():
                # The rename completed, but SQLite rolled the deregistration back.
                require(not directory.exists() and not directory.is_symlink(), "撤销目录冲突")
                _independent(directory.parent, directory=True)
                _inspect(staging, expected)
                staging.rename(directory)
            _, directory, retained = _external(db, business, version, expected)
            require(not retained, "已被工作单引用，永久保留，只可停用")
            _published(expected)
            db.execute("DELETE FROM releases WHERE business=? AND version=?", (business, version))
            _history(db, "removed", business, version, expected, item["default"])
            directory.rename(staging)
            try:
                _inspect(staging, expected)
                db.commit()
            except BaseException:
                _independent(staging, directory=True)
                require(directory.resolve() == directory and not directory.exists(), "原目录被占用")
                staging.rename(directory)
                raise
            db.execute("BEGIN IMMEDIATE")
        # After commit only an exact, previously withdrawn quarantine may be discarded.
        previous = db.execute(
            "SELECT action,hash FROM history WHERE business=? AND version=? "
            "ORDER BY seq DESC LIMIT 1",
            (business, version),
        ).fetchone()
        require(previous == ("removed", expected), "外部版本未登记或撤销记录不符")
        if staging.exists():
            _discard(staging, expected)
    return dict(
        status="removed",
        business=business,
        id=item["id"],
        version=version,
        digest=expected,
        default=item["default"],
    )
