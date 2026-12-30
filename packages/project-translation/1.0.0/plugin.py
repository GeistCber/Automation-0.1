"""Register the declared modules. No global imports of translation implementations."""

from jobs.registry import Job
from jobs.schema import TEXT, obj


def bundled_job(local):
    adapter = local("adapter.py")
    files = local("sources.py")
    materials = local("materials.py")
    candidate = local("candidate.py")
    delivery = local("delivery.py")

    def factory(*_):
        return adapter.Project(files, materials, candidate, delivery)

    row = obj(
        dict(
            file=TEXT,
            bytes={"type": "integer"},
            sha256=TEXT,
            segments={"type": "array", "items": TEXT},
        )
    )
    return Job(factory, obj(dict(attempt=TEXT, batch=TEXT, rows={"type": "array", "items": row})))
