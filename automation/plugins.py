"""Compose explicitly installed releases with the frozen pull05 interface."""

from contextlib import ExitStack, contextmanager
from functools import partial
from hashlib import sha256
from threading import RLock
from types import ModuleType

from jobs.compatibility import BUILTIN, BUSINESS
from jobs.registry import JOBS, Job
from kernel03.graph import digest, require
from pull05 import mcp, packages
from . import catalog
from .releases.files import check_path


_lock = RLock()
_builtin_jobs = dict(JOBS)


def _external_job(business, version, expected):
    """Run only the reviewed entry bytes. No sys.path lookup, pyc or input-supplied path."""
    folder, manifest = catalog.verify(business, version)
    return _job(business, version, expected, folder, manifest)


def _job(business, version, expected, folder, manifest):
    require(digest(manifest) == expected, "扩展登记在核验期间改变")

    def local(name):
        entry = folder / name
        relative = entry.relative_to(folder).as_posix()
        key = f"extensions/{manifest['id']}/{version}/{relative}"
        require(key in manifest["code"] and entry.suffix == ".py", "未登记的扩展模块")
        check_path(entry)
        data = entry.read_bytes().replace(b"\r\n", b"\n")
        require(sha256(data).hexdigest() == manifest["code"][key], "扩展入口发生变化")
        module = ModuleType("automation_release_" + expected + "." + entry.stem)
        module.__file__ = str(entry)
        exec(compile(data, str(entry), "exec", dont_inherit=True), module.__dict__)
        return module

    try:
        module = local("plugin.py")
        job = module.bundled_job(local) if hasattr(module, "bundled_job") else module.job()
        require(isinstance(job, Job) and not job.local_modes, "扩展接口或本地执行权限不符")
        require(job.factory(None, None, None).name == business, "业务身份不符")
    except Exception as exc:
        raise packages.Unavailable(f"扩展入口不可用（{business} {version}）") from exc
    return job


def _compatible(base, job):
    # An implementation upgrade does not grant another tool or a broader answer schema.
    require(
        (base.submit, base.progress, base.local_modes, bool(base.output))
        == (job.submit, job.progress, job.local_modes, bool(job.output)),
        "跨版本业务接口不兼容",
    )


def _base(business, record, previews=None):
    if business in _builtin_jobs:
        return _builtin_jobs[business]
    # Scope and MCP contracts precede binding. Use the original installed interface,
    # not the selected default. A damaged sibling must not mask another usable release.
    for version, expected in record["approved"].items():
        try:
            return _external_job(business, version, expected)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    # A standalone job needs its tool schema before a broker can validate the pin.
    # No installation is restored while merely assembling that schema.
    for version, expected in record["approved"].items():
        try:
            with ExitStack() as active:
                folder, manifest = active.enter_context(
                    catalog.preview(business, version, expected)
                )
                job = _job(business, version, expected, folder, manifest)
                if previews is not None:
                    # Scope checks may consult package-local data before the first bind.
                    previews.enter_context(active.pop_all())
                return job
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise packages.Unavailable("没有可核验的业务接口，保留原单待核")


def _eligible(business, record):
    # Installation alone is not permission to import an entry. A disabled release
    # can only be used for an existing binding, never picked for a new root.
    versions = [
        entry["version"] for entry in catalog.history(business) if entry["action"] == "retained"
    ]
    versions.append(record["default"])
    allowed = {v: record["approved"][v] for v in versions if v in record["approved"]}
    return {**record, "approved": allowed}


def validate(business, version, expected):
    """Check the exact entry before selecting it, without retaining an unused version."""
    if business == BUSINESS and version in BUILTIN.approved:
        require(BUILTIN.approved[version] == expected, "内置摘要不符")
        catalog.verify(business, version)
        return
    record = _eligible(business, catalog.records()[business])
    job = _external_job(business, version, expected)
    if business in _builtin_jobs or record["approved"]:
        _compatible(_base(business, record), job)
    mcp._tools({**_builtin_jobs, business: job})
    _, manifest = catalog.verify(business, version)
    job.factory(None, None, None).use_package(manifest)


class _Approvals(dict):
    def __missing__(self, version):
        if version is None:
            raise packages.Unavailable("业务已停用，不接受新任务")
        raise packages.Unavailable("未登记当前工作单的执行版本")


class _Adapter:
    """Each broker owns its implementation. Changing defaults cannot retarget it."""

    def __init__(self, business, record, base, *readers):
        self._business = business
        self._readers = readers
        self._base = base
        self._impl = base.factory(*readers)
        self._loaded = None
        original = BUILTIN if business == BUSINESS else None
        self.catalog = packages.Catalog(
            record["id"],
            record["default"],
            original.legacy if original else "",
            _Approvals({**(original.approved if original else {}), **record["approved"]}),
            restore_missing=partial(catalog.restore, business),
        )

    def __getattr__(self, name):
        return getattr(self._impl, name)

    def sequence_adapter(self, checksum: str):
        """Read the designated contract without selecting or retaining a new default."""
        versions = [v for v, pin in self.catalog.approved.items() if pin == checksum]
        require(len(versions) == 1, "连续计划须指定已选用或保留的扩展摘要")
        version = versions[0]
        try:
            with ExitStack() as previews:
                record = {"approved": {version: checksum}}
                job = _base(self._business, record, previews)
                _compatible(self._base, job)
                return job.factory(*self._readers)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise packages.Unavailable("连续计划的冻结扩展不可用，保留原单待核") from exc

    def use_package(self, manifest):
        version = manifest["version"]
        expected = digest(manifest)
        # packages.bind revalidates the complete manifest and assets on each action.
        if self._loaded != expected:
            builtin = self._business == BUSINESS and version in BUILTIN.approved
            job = self._base
            if not builtin:
                job = _external_job(self._business, version, expected)
                _compatible(self._base, job)
            impl = job.factory(*self._readers)
            if not builtin:
                impl.flow_path = packages.PACKAGE_ROOT / manifest["id"] / version / manifest["flow"]
            impl.use_package(manifest)
            if not builtin:
                catalog.retain(self._business, version, expected)
            self._impl = impl
            self.bound_job = job
            self._loaded = expected


class _Output:
    def __getattr__(self, name):
        def call(broker, *args, **kwargs):
            broker.ensure_package()
            return getattr(broker.adapter.bound_job.output, name)(broker, *args, **kwargs)

        return call


@contextmanager
def registered():
    """One CLI process sees one registration set. No persistent edits to the registry."""
    with _lock, ExitStack() as previews:
        current = catalog.records()
        if not current:
            yield
            return
        before, tools = dict(JOBS), mcp.TOOLS
        try:
            for business, item in current.items():
                record = _eligible(business, item)
                if business not in _builtin_jobs and not record["approved"]:
                    continue
                try:
                    base = _base(business, record, previews)
                except packages.Unavailable:
                    # Don't break unrelated business or silently fall back to another engine.
                    continue
                JOBS[business] = Job(
                    partial(_Adapter, business, record, base),
                    base.submit,
                    base.progress,
                    _Output() if base.output else None,
                    base.local_modes,
                )
            mcp.TOOLS = mcp._tools(JOBS)
            yield
        finally:
            JOBS.clear()
            JOBS.update(before)
            mcp.TOOLS = tools
