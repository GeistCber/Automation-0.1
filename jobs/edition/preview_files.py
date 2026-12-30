"""Bounded reads of explicit, quiescent translation copies. No runtime initializers."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat

from jobs.edition.compare import unique_fields
from kernel03.graph import require

_UNPINNED = object()


def parse(raw: bytes | str) -> dict:
    def invalid(_):
        raise ValueError("非有限数值")

    value = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=invalid)
    require(isinstance(value, dict), "需要 JSON 对象")
    return value


def _component(name: str) -> None:
    require(
        re.fullmatch(r"[\w·（）()， .-]+", name)
        and not name.endswith((".", " "))
        and not re.match(r"(?i)^(con|aux|prn|nul|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\.|$)", name),
        "只允许独立副本内的普通文件名",
    )


def _check(path: Path, directory: bool) -> os.stat_result:
    info = path.lstat()
    require(
        not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and (
            stat.S_ISDIR(info.st_mode)
            if directory
            else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        ),
        "拒绝链接、联接点和非独立文件",
    )
    return info


def private_root(path: Path) -> Path:
    """Reject excluded names before probing any component. Never resolve a deny-list path."""
    require(path.is_absolute() and path.parent != path, "须明确指定隔离副本的绝对路径")
    win = PureWindowsPath(path)
    require(
        not win.is_relative_to(PureWindowsPath("D:/书")) and not win.drive.startswith("\\"),
        "禁止原书库或共享路径",
    )
    for name in path.parts[1:]:
        _component(name)
    if os.name == "nt":
        import ctypes

        target = ctypes.create_unicode_buffer(1024)
        require(
            ctypes.windll.kernel32.QueryDosDeviceW(path.drive, target, len(target))
            and target.value.startswith("\\Device\\HarddiskVolume"),
            "只允许本机磁盘，禁止映射和替代盘符",
        )
    for parent in (*reversed(path.parents), path):
        _check(parent, True)
    require(path.resolve(strict=True) == path, "拒绝路径别名")
    return path


class Evidence:
    """Track source locations and fingerprints, never serialize arbitrary source records."""

    def __init__(self, root: Path):
        self.root = private_root(root)
        self.files = {}
        self.issues = []
        self._seen = {}

    def path(self, name: str) -> Path:
        require(isinstance(name, str), "需要副本相对路径")
        parts = name.split("/")
        for part in parts:
            _component(part)
        path = self.root
        for part in parts[:-1]:
            path /= part
            _check(path, True)
        path /= parts[-1]
        info = _check(path, False)
        stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        require(self._seen.setdefault(name, stamp) == stamp, "读取期间证据变化")
        return path

    def read(self, name: str, expected=_UNPINNED, *, limit=32 << 20) -> bytes:
        path = self.path(name)
        size = self._seen[name][2]
        require(0 < size <= limit, "证据为空或超过读取上限")
        with path.open("rb") as stream:
            raw = stream.read(size + 1)
        checksum = sha256(raw).hexdigest()
        require(len(raw) == size, "读取期间长度变化")
        self.files[name] = {"bytes": size, "sha256": checksum}
        require(expected is _UNPINNED or checksum == expected, f"{name} 字节摘要不符")
        return raw

    def document(self, name: str, expected=_UNPINNED) -> dict:
        return parse(self.read(name, expected))

    def verify(self) -> None:
        """Reject a mixed snapshot even when a previously read file changed on disk."""
        private_root(self.root)
        for name in self._seen:
            self.path(name)

    @contextmanager
    def inspect(self, source: str):
        """Keep independent facts visible. Never echo raw parsing errors or SQL rows."""
        try:
            yield
        except FileNotFoundError as exc:
            missing = Path(exc.filename)
            name = missing.relative_to(self.root) if missing.is_relative_to(self.root) else "副本"
            self.problem(source, f"缺少 {name}", "unknown")
        except KeyError as exc:
            self.problem(source, f"缺少字段 {exc.args[0]}", "unknown")
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            self.problem(source, "证据编码或 JSON 结构无效")
        except (OSError, sqlite3.Error, TypeError, AttributeError, IndexError, OverflowError):
            self.problem(source, "无法读取或记录结构不符")
        except ValueError as exc:
            self.problem(source, str(exc))

    def problem(self, source: str, reason: str, kind="conflict") -> None:
        self.issues.append(dict(kind=kind, source=source, reason=reason))

    @contextmanager
    def database(self, name: str):
        """Use immutable read-only SQLite only on closed copies without recovery sidecars."""
        path = self.path(name)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                path.with_name(name + suffix).lstat()
            except FileNotFoundError:
                continue
            raise ValueError(f"{name} 有事务旁文件，须先取得静止副本")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only = ON")
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA temp_store = MEMORY")
            yield db
