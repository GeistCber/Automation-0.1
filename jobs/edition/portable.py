"""Entry for a book release exported by the operator. No global module replacement."""

from jobs.edition import adapter as environment
from jobs.registry import Job


def bundled_job(local):
    # Keep historical imports byte-for-byte while isolating the four mutable policies.
    adapter = local("adapter.py")
    adapter.CHECKPOINT = environment.CHECKPOINT
    adapter.Translation = local("translation.py").Translation
    schema = local("schema.py")
    memory = local("memory.py")
    memory.compare = local("compare.py").compare
    review = local("review.py")
    review.memory = memory
    adapter.Edition.reviewer = review
    return Job(lambda *_: adapter.Edition(), schema.SUBMIT, schema.PROGRESS, memory)
