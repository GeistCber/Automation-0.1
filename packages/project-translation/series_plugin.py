"""Opt-in same-session continuation. Only the copy ledger may authorize a successor."""

from dataclasses import replace
from pathlib import Path
import re

from kernel03.graph import digest, encode, require
from pull05.plan import stage_for


def _range(batch):
    match = re.fullmatch(r"([\w.-]+)\.P([1-9]\d*)-([1-9]\d*)", batch)
    require(match, "连续批次标识格式无效")
    return match[1], int(match[2]), int(match[3])


def _folder(batch):
    return "batches/" + batch


class _Inputs:
    """Project the approved prefix in memory. All source manifests remain immutable."""

    def __init__(self, files, home, steps, index, parent):
        self.files = files
        self.home = home
        self.batches = [item["scope"][0]["batch"] for item in steps[:index]]
        self.parent = parent
        self.read = files.read
        self.parse = files.parse
        self.fingerprint = files.fingerprint

    def inputs(self, folder, scope, config):
        task, blobs, size = self.files.inputs(folder, scope, config)
        book = self.parse(blobs["book"])
        self.identity = digest(book["source"])
        if not self.parent:
            return task, blobs, size
        require(
            self.parent["batch"] == self.batches[-1] and self.parent["source"] == self.identity,
            "前序批次或书稿来源不符",
        )
        sections = [s for s in book["outline"] if s["id"] == task["section"]]
        require(len(sections) == 1, "章节不唯一")
        previous = sections[0]["paragraphs"]
        require(
            type(previous) is list and len(previous) == _range(self.batches[0])[1] - 1,
            "须从最初授权的书稿断点接续",
        )
        for batch in self.batches:
            raw = self.files.read(
                self.home, _folder(batch) + "/candidate.json", config["candidate_bytes"]
            )
            _, start, end = _range(batch)
            rows = self.parse(raw)["paragraphs"]
            require(
                type(rows) is list
                and len(rows) == end - start + 1
                and all(type(p) is str for p in rows),
                "前序段落有缺失",
            )
            if batch == self.batches[-1]:
                require(
                    digest(previous) == self.parent["prefix"]
                    and self.fingerprint(raw) == self.parent["attachment"]
                    and [self.fingerprint(p.encode()) for p in rows] == self.parent["segments"],
                    "前文或逐段摘要与合入成果不符",
                )
            previous.extend(rows)
        # Account for the complete derived input, not just the last few visible paragraphs.
        projected = encode(book).encode()
        size += max(0, len(projected) - len(blobs["book"]))
        require(size <= config["input_bytes"], "接续后的完整输入超限")
        return task, dict(blobs, book=projected), size


def bundled_job(local):
    job = local("skill_plugin.py").bundled_job(local)
    base = job.factory()

    class Series(type(base)):
        @staticmethod
        def confirm_next(checking):
            require(not checking, "本批不支持仅核验引文")
            return "按本批 candidate 路径提交文件引用及逐段摘要，单批未指定时使用 candidate.json。"

        @staticmethod
        def check_same_session(steps):
            last = None
            for item in steps:
                section, start, end = _range(item["scope"][0]["batch"])
                require(
                    start <= end and (last is None or last == (section, start - 1)),
                    "须在同一章节内按段号连续接续",
                )
                last = section, end

        def _batch(self, home, definition, parent):
            index = stage_for(definition, parent)
            steps = definition["sequence"]
            scope = steps[index]["scope"]
            inputs = _Inputs(self.files, home, steps, index, parent)
            single = job.factory()
            # Only replace the source reader. Keep the frozen assembler and byte checks.
            single.files = inputs
            folder = Path(home) / _folder(scope[0]["batch"])
            return single, folder, scope

        def reading_for(self, home, definition, parent):
            """Prepare this event's attachments after its immediate parent has merged."""
            single, folder, scope = self._batch(home, definition, parent)
            return single.reading(folder, scope)

        @staticmethod
        def _paths(snapshot, identity):
            folder = _folder(snapshot["batch"]["id"])
            for item in snapshot["attachments"]:
                item["file"] = folder + "/" + item["file"]
            snapshot.update(candidate=folder + "/candidate.json", identity=identity)
            return snapshot

        def seed_for(self, home, definition, predecessor):
            if not definition or "same_session" not in definition:
                return super().seed_for(home, definition, predecessor)
            single, folder, scope = self._batch(home, definition, predecessor)
            seed = single.seed_for(folder, dict(definition, scope=scope), None)
            self._paths(seed["fixed"]["source"], single.files.identity)
            if predecessor:
                handoff = seed["fixed"]["handoff"]
                view = handoff["view"]
                prior = dict(batch_id=predecessor["batch"], effect_id=predecessor["receipt"])
                view.update(
                    previous_executor=predecessor["host"],
                    receipts=[prior],
                    batches=[{"id": prior["batch_id"]}, seed["base"]["batch"]],
                    last_stop={"reason": "merged"},
                )
                handoff["expected"].update(
                    previous_executor=predecessor["host"],
                    last_batch=prior["batch_id"],
                    last_effect=prior["effect_id"],
                    stop_reason="merged",
                )
            return seed

        def check(self, home, seed):
            definition = seed["definition05"]
            if "same_session" not in definition:
                return super().check(home, seed)
            single, folder, scope = self._batch(home, definition, seed.get("predecessor"))
            snapshot = single._snapshot(folder, scope)
            original = seed["fixed"]["source"]
            require(
                original
                == dict(
                    self._paths(snapshot, single.files.identity),
                    attempt=original["attempt"],
                    intake="native",
                ),
                "接续材料已变",
            )
            return home

        def receipt(self, home, source):
            if "candidate" not in source:
                return super().receipt(home, source)
            folder = Path(home) / _folder(source["batch"]["id"])
            return dict(super().receipt(folder, source), file=source["candidate"])

        @staticmethod
        def handoff_for(seed, answer):
            source = seed["fixed"]["source"]
            row = answer["rows"][0]
            return dict(
                batch=answer["batch"],
                prefix=source["prefix"],
                source=source["identity"],
                attachment=row["sha256"],
                segments=row["segments"],
            )

    def factory(*_):
        return Series(base.files, base.materials, base.candidate, base.delivery)

    return replace(job, factory=factory)
