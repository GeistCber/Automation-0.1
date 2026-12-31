"""Commit and re-read a cumulative edition. A delivered batch never closes the volume."""

from hashlib import sha256

from jobs.edition.preview_files import Evidence
from kernel03.graph import digest, encode, require


def make(base):
    """Use the pinned single-batch transaction and file primitives without changing them."""
    return VolumeDelivery(base)


class VolumeDelivery:
    def __init__(self, base):
        self.base = base
        self.fresh = base.fresh
        self.files = {**base.PRODUCTS, **base.FINAL}

    def edition(self, b, m, receipt, view):
        """The review view puts the active chapter first. Persist the original order."""
        src = b.seed["fixed"]["source"]
        batch = src["batch"]
        units = src["selection"]
        require(
            units
            and [u["number"] for u in units] == list(range(batch["first"], batch["last"] + 1))
            and all(u["section"] == batch["section"] for u in units)
            and [u["text"] for u in units] == src["units"]
            and [r["original"] for r in view["rows"]] == src["units"],
            "原文单元与本批审校范围不符",
        )
        record = self.base.edition(b, m, receipt, view)
        book = record["book"]
        order = book["chapter_order"]
        chapters = {c["id"]: c for c in book["outline"]}
        require(
            book["outline"][0]["id"] == batch["section"]
            and len(order) == len(book["outline"]) == len(chapters)
            and set(order) == set(chapters),
            "合入章与目录不符",
        )
        book["outline"] = [chapters[key] for key in order]
        book["cursor"].update(
            section=batch["section"], last=units[-1]["anchor"], next=src["next_anchor"]
        )
        record["ledger"]["accepted_tasks"][receipt].update(
            volume=src["volume"],
            sequence=src["sequence"],
            selection=digest(units),
            cursor_sha256=digest(book["cursor"]),
        )
        require(
            sum(t.get("last_merge_id") == receipt for t in record["queue"]["tasks"]) == 1,
            "合入回执未唯一关联本批队列",
        )
        return record

    def materialize(self, b, m, record):
        result = self.base.materialize(b, m, record)
        result["through"] = sum(len(c["paragraphs"]) for c in record["book"]["outline"])
        return result

    def _finals(self, b, m, edition):
        """Derive all three records from the same approved candidate and actual product hashes."""
        src = b.seed["fixed"]["source"]
        candidate = Evidence(b.home).document(src["candidate"], m["answer"]["rows"][0]["sha256"])
        products = {key: m["products"][key] for key in self.base.PRODUCTS}
        identity = dict(
            volume=src["volume"],
            sequence=src["sequence"],
            event=m["event"],
            receipt=m["merged"],
            batch=src["batch"],
        )
        record = dict(
            **identity,
            template="volume-increment/1",
            book_sha256=digest(edition["book"]),
            selection=digest(src["selection"]),
            outputs={name: products[k] for k, name in self.base.PRODUCTS.items()},
        )
        cursor = edition["book"]["cursor"]
        handover = dict(
            **identity,
            cursor=cursor,
            issues=candidate["issues"],
            notes=candidate["notes"],
            review=digest(m["formal_review"]),
            compile_sha256=digest(record),
            next_authorized=False,
        )
        products.update(compile_record=digest(record), handover=digest(handover))
        checkpoint = dict(
            **identity,
            **{k: digest(edition[k]) for k in self.base.BOOK},
            cursor=cursor,
            products=products,
            project_complete=False,
        )
        return dict(compile_record=record, handover=handover, checkpoint=checkpoint)

    def _checked(self, b, m, edition):
        """A restart may append to a verified prefix, never replace or skip a receipt."""
        expected = digest(edition)
        require(m.get("projected") == expected, "须先按原回执恢复书稿")
        self.base._book(b.home, edition)
        hashes = m.get("products", {})
        roles = list(self.files)
        known = roles[: len(hashes)]
        missing = roles[len(hashes) :]
        require(set(hashes) == set(known), "交付顺序冲突")
        rows = b.sql.execute(
            "SELECT kind,detail FROM delivery "
            "WHERE kind IN ('formal_projection','product','formal_delivery') ORDER BY seq"
        ).fetchall()
        wanted = [("formal_projection", encode(dict(edition=expected)))]
        for k in known:
            detail = dict(role=k, sha256=hashes[k], receipt=m["merged"])
            wanted.append(("product", encode(detail)))
        if "delivered" in m:
            require(not missing and m["delivered"] == digest(hashes), "交付汇总冲突")
            final = dict(receipt=m["merged"], outputs=m["delivered"])
            wanted.append(("formal_delivery", encode(final)))
        require(rows == wanted, "书稿或交付回执缺失、重复或冲突")
        finals = self._finals(b, m, edition) if "compile_record" in hashes else {}
        for k in known:
            name = self.files[k]
            raw = self.base._get(b.home, name)
            require(sha256(raw).hexdigest() == hashes[k], "成品回读摘要不符 " + name)
            if k in self.base.PRODUCTS:
                b.adapter.template.verify(k, raw, edition["book"])
            else:
                require(raw == encode(finals[k]).encode(), "交付记录不符 " + name)
        return missing

    def verify(self, b, m, edition):
        require(
            not self._checked(b, m, edition) and m.get("delivered"),
            "整批交付回执未齐，不得结束调度",
        )

    def status(self, b, m, edition):
        if "projected" not in m:
            return self.base.status(b, m, edition)
        return dict(
            event=m["event"],
            receipt=m["merged"],
            merged=True,
            missing=self._checked(b, m, edition),
            products=m.get("products", {}),
            batch_complete=bool(m.get("delivered")),
            project_complete=False,
        )

    def deliver(self, b, m, edition):
        """Only recover missing outputs of the committed edition, one transaction per file."""
        missing = self._checked(b, m, edition)
        for k in missing:
            with b.transaction() as current:
                require(current == m and not b.blocked(), "交付状态变化或已暂停")
                b.check_schedule(current)
                self.base._book(b.home, edition)
                if k in self.base.PRODUCTS:
                    raw = b.adapter.template.render(k, edition["book"])
                else:
                    raw = encode(self._finals(b, m, edition)[k]).encode()
                saved = self.base._put(b.home, self.files[k], raw)
                if k in self.base.PRODUCTS:
                    b.adapter.template.verify(k, saved, edition["book"])
                checksum = sha256(saved).hexdigest()
                current.setdefault("products", {})[k] = checksum
                b.log("product", role=k, sha256=checksum, receipt=m["merged"])
            m = b.meta()
        if not m.get("delivered"):
            with b.transaction() as current:
                require(
                    current == m and not b.blocked() and not self._checked(b, m, edition),
                    "交付状态变化或缺件",
                )
                b.check_schedule(current)
                current["delivered"] = digest(current["products"])
                b.log("formal_delivery", receipt=m["merged"], outputs=current["delivered"])
            m = b.meta()
        return dict(self.status(b, m, edition), completed_now=missing)
