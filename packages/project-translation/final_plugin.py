"""Bind cumulative translation and a separately authorized book closure to a new root."""

from dataclasses import replace

from kernel03.graph import digest, encode, require

NAME = "project-translation-book"
VERSION = "1.6.0"


def bundled_job(local):
    previous = local("volume_plugin.py").bundled_job(local)
    chain = local("volume_chain.py")
    evidence = local("final_evidence.py")
    tracks = local("final_tracks.py")
    archive = local("final_archive.py")
    formats = {kind: local(f"final_{kind}.py") for kind in ("docx", "pdf", "epub")}
    parent = type(previous.factory())

    class Book(chain.Volume):
        def __init__(self, adapter, root, pin):
            super().__init__(adapter, root, pin)
            self.charter = evidence.contract(self)

        def proposal(self):
            selected = super().proposal()
            return dict(selected, charter=digest(self.charter)) if selected else None

        def materials(self, batch):
            base, context, definition = super().materials(batch)
            definition.update(business=NAME, version=4)
            context["approved_memory"] = evidence.approved_memory(self)
            require(
                len(encode(context).encode()) <= self.adapter.config["reading_bytes"],
                "带术语与修订记忆的完整语境超限",
            )
            return base, context, definition

    class BookJob(parent):
        name = NAME

        def use_package(self, manifest):
            require(
                manifest["version"] == VERSION
                and manifest["business"] == NAME
                and not manifest["skills"],
                "须明确选择整卷版",
            )
            self.prompt = manifest["prompt"]
            self.pin = digest(manifest)

        def volume(self, root, pin):
            return Book(self, root, pin)

        def finish(self, root, pin, charter, action, packet):
            vol = self.volume(root, pin).replay()
            require(digest(vol.charter) == charter, "结案契约已变")
            proof = evidence.complete(vol)
            if action in ("track", "submit-line", "check-line"):
                return tracks.command(vol, proof, action, packet)
            lines = {k: tracks.check(vol, proof, k) for k in ("auxiliary", "collation")}
            return archive.command(self, vol, proof, lines, action, packet)

    def factory(*_):
        base = previous.factory()
        job = BookJob(base.files, base.materials, base.candidate, base.delivery)
        job.source = base.source
        job.template = base.template
        job.artifacts = base.artifacts
        job.review = base.review
        job.formats = formats
        job.archive = archive
        job.exists = chain.exists
        job.save = chain.save
        return job

    return replace(previous, factory=factory)
