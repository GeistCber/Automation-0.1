"""An explicitly selected volume. Reuse the formal job's claim, review and merge gates."""

from dataclasses import replace

from jobs.edition.preview_files import Evidence, private_root
from kernel03.graph import digest, encode, require
from pull05 import plan


def bundled_job(local):
    single = local("formal_plugin.py").bundled_job(local)
    chain = local("volume_chain.py")
    source = local("volume_source.py")
    template = local("volume_template.py").make(local("formal_template.py"))
    artifacts = local("volume_delivery.py").make(local("formal_delivery.py"))
    parent = type(single.factory())

    class VolumeJob(parent):
        name = chain.NAME

        def use_package(self, manifest):
            require(
                manifest["version"] == chain.VERSION
                and manifest["business"] == self.name
                and not manifest["skills"],
                "须选用已审定的连续译校包",
            )
            self.prompt = manifest["prompt"]
            self.pin = digest(manifest)

        def volume(self, root, pin):
            return chain.Volume(self, root, pin)

        def prepare_batch(self, root, pin, target):
            """Prepare the sole next authorized batch without dispatching or resuming."""
            vol = self.volume(root, pin).replay()
            batch = vol.proposal()
            require(batch and digest(batch) == target, "无后继、已推进或选段变化")
            base, context, definition = vol.materials(batch)
            plan.check(definition)
            home = vol.home
            key = home.name + ".reserved.json"
            if chain.exists(root / key):
                require(chain.exists(home), "已保留本批，缺少原工作区，须先对账")
                require(
                    chain.exists(root / (home.name + ".ready.json")), "准备中断，须核对原工作区"
                )
                vol.check_input(batch)
                chain.issued(home)
            else:
                require(not chain.exists(home), "目标已有未核对文件")
                chain.save(root, key, batch)
                home.mkdir()
            private_root(home)
            (home / "base").mkdir(exist_ok=True)
            for role, body in base.items():
                chain.save(home / "base", role + ".json", body)
            chain.save(home, "batch.json", batch)
            chain.save(home, "context.json", context)
            started = home.name + ".ready.json"
            if chain.exists(root / started):
                Evidence(home).path("definitions05.sqlite3")
                Evidence(home).path("scheduler05.sqlite3")
                require(plan.active(home, definition["name"]) == definition, "既有计划变化")
                self.contract(home, definition)
            else:
                from pull05.scheduler import Scheduler

                plan.install(home, definition)
                plan.bind(home, vol.project["host"], vol.project["thread"], home)
                with Scheduler(home):
                    pass
                chain.save(root, started, definition)
            return dict(home=home.name, plan=definition["name"], target=target)

        def _snapshot(self, home, scope):
            self.check_scope(scope)
            spec = scope[0]
            e = Evidence(home)
            batch = e.document("batch.json", spec["sha256"])
            base = e.document("base/checkpoint.json", spec["checkpoint"])
            book = e.document("base/book.json", base["file_sha256"]["book"])
            raw = e.read("context.json", limit=self.config["reading_bytes"])
            section = batch["section"]
            units = batch["selection"]
            manifest = spec["sha256"]
            size = len(encode(batch).encode())
            require(
                batch["batch"] == spec["batch"]
                and book["outline"][0]["id"] == section
                and len(units) <= self.config["max_paragraphs"]
                and size + len(raw) <= self.config["input_bytes"],
                "选段、材料或批量不符",
            )
            return dict(
                batch=dict(
                    id=spec["batch"], section=section, first=batch["first"], last=batch["last"]
                ),
                manifest=manifest,
                prefix=digest(book["outline"][0]["paragraphs"]),
                cursor=digest(book["cursor"]),
                glossary=book["glossary"],
                issues=[],
                markers=[],
                input_bytes=size,
                reading_bytes=len(raw),
                attachments=[
                    dict(file="context.json", bytes=len(raw), sha256=self.files.fingerprint(raw))
                ],
            )

        def contract(self, home, definition):
            spec = definition["scope"][0]
            e = Evidence(home)
            batch = e.document("batch.json", spec["sha256"])
            n = batch["sequence"]
            require(type(n) is int and n > 0, "批序无效")
            vol = self.volume(home.parent, batch["volume"]).replay(n)
            require(
                home == vol.home
                and batch == vol.proposal()
                and definition == vol.check_input(batch),
                "冻结计划、前批回执、章界或范围不符",
            )
            plan.check_target(
                home, dict(host=definition["allowed_hosts"][0], thread=spec["thread"])
            )
            return dict(
                volume=vol.pin,
                sequence=n,
                selection=batch["selection"],
                previous=batch["previous"],
                base=digest(vol.materials(batch)[0]["book"]),
                checkpoint=spec["checkpoint"],
                first_line=batch["first"],
                units=[row["text"] for row in batch["selection"]],
                next_anchor=batch["next_anchor"],
            )

        def seed_for(self, home, definition, predecessor):
            events = chain.issued(home)
            require(events, "缺少操作端排队回执")
            return super().seed_for(home, definition, predecessor)

        def enqueue(self, home, d, previous):
            require(
                not chain.exists(home.parent / (home.name + ".accepted.json")),
                "本批已验收，禁止重派",
            )
            chain.issued(home)
            event = super().enqueue(home, d, previous)
            require(chain.issued(home, recover=True)[-1] == event, "排队回执冲突")
            return event

        def receipt(self, home, source):
            result = super().receipt(home, source)
            draft = Evidence(home).document(source["candidate"], result["sha256"])
            for text, unit in zip(draft["paragraphs"], source["selection"], strict=True):
                require(
                    text.count("<fn ") == len(unit["notes"]),
                    "译段注释与原文归属不符",
                )
            return result

        def seal(self, root, pin, event, writer):
            vol = self.volume(root, pin).replay()
            require(writer == vol.project["roles"]["compiler"], "无验收登记权")
            for item in vol.history:
                if item["event"] == event:
                    return {k: v for k, v in item.items() if k != "boundary"}
            home = vol.home
            batch = vol.proposal()
            require(batch, "卷末没有后继")
            report = vol.accept(batch, event)
            chain.save(root, home.name + ".accepted.json", report)
            return report

        def boundary(self, root, pin, packet):
            vol = self.volume(root, pin).replay()
            if vol.history and vol.history[-1].get("boundary") == digest(packet):
                return dict(boundary=digest(packet), through=vol.offset)
            vol.boundary(packet)
            name = chain.directory(root, len(vol.history)).name + ".boundary.json"
            chain.save(root, name, packet)
            return dict(boundary=digest(packet), through=vol.offset)

    def factory(*_):
        base = single.factory()
        job = VolumeJob(base.files, base.materials, base.candidate, base.delivery)
        job.source = source
        job.template = template
        job.artifacts = artifacts
        job.review = single.output
        return job

    return replace(single, factory=factory)
