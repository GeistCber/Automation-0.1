"""Opt-in, offline historical content comparison. Never send prompts to a host."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobs.edition import compare
from kernel03.graph import digest, require
from verification import book_delivery05 as delivery


# Only the three pre-batch files are from the saved checkpoint. The other
# documents are a reviewed, later snapshot, not a claim about historical context.
CHECKPOINT = {
    delivery.BOOK: delivery.BASE_HASH,
    compare.AT: delivery.AT_HASH,
    compare.AUX: "4f8edeca8d0d52bcf96eb6b8082efad85f4b26a10fff9346d414751f48d89761",
}
SUPPLEMENTS = {
    compare.BLAEU: "2f30d2427e5b8a330f613424d26fd1f5d8d4fbff8f21547966a4cde427dad6f1",
    Path(
        "工具/自动续译提示词.md"
    ): "b35c635e1626850e9be4aa9b6a5b7d196680a41381a9cbf6016ba40a86db8e9b",
    Path(
        "书目/自动续译附加指令.md"
    ): "9f4c78eb3b7da94c9b189a8cb772004c2f48407a4a60f4840a4655bbd2d7fc8a",
    Path("书稿续译说明.md"): "15b77634907a7d7a779e6be5038c8d0ffcc89c0b10702879f9c3b26e30bf47e5",
    Path(
        "GPT 暂时接手/索引.md"
    ): "4d4658981c33c63048d72f2234a54661f5f667f3217edeef7025ab6e2fdb7884",
}


def _inputs(original, base):
    files = {
        name.as_posix(): delivery._bytes(root, name, expected)
        for root, pins in [(base, CHECKPOINT), (original, SUPPLEMENTS)]
        for name, expected in pins.items()
    }
    for name in (compare.AT, compare.AUX):
        delivery._bytes(original, name, CHECKPOINT[name])
    manuscript = json.loads(
        files[delivery.BOOK.as_posix()], object_pairs_hook=compare.unique_fields
    )
    require(
        manuscript["cursor"]["section"] == "resp-4"
        and manuscript["cursor"]["pdf"] == "277"
        and len(manuscript["glossary"]) == 153
        and compare.TERMS <= manuscript["glossary"].keys(),
        "交接游标或术语不符",
    )
    pages = json.loads(files[compare.AT.as_posix()])["pages"]
    actual = [(p["pdf"], p["printed"]) for p in pages if 277 <= p["pdf"] <= 286 and p["wikitext"]]
    require(actual == [(n, str(n - 30)) for n in range(277, 287)], "AT 底本或页码不完整")
    return files


def _inspect(recorded, sample):
    """Only compare after collection. The original reference is never a work attachment."""
    require(len(recorded) == len(sample) == 21, "需要完整的 §84–104")
    rows = []
    for n, (old, new) in enumerate(zip(recorded, sample), 84):
        body, marks, notes, emphasis = compare._fragment(old)
        other, pages, refs, count = compare._fragment(new)
        rows.append(
            dict(
                paragraph=n,
                exact=old == new,
                body_equal=body == other,
                notes_equal=notes == refs,
                marks_equal=marks == pages,
                emphasis_count_equal=emphasis == count,
                note_count=len(notes),
                pages=[m["pdf"] for m in marks],
                original_sha256=sha256(old.encode()).hexdigest(),
                sample_sha256=sha256(new.encode()).hexdigest(),
            )
        )
    return rows


def _snapshot(original, base, reference):
    return {
        f"{label}/{name.as_posix()}": sha256(
            compare.checked_file(root, name).read_bytes()
        ).hexdigest()
        for label, root, names in (
            ("base", base, CHECKPOINT),
            ("reference", reference, (delivery.BOOK, delivery.LEDGER)),
            (
                "project",
                original,
                (
                    delivery.BOOK,
                    delivery.LEDGER,
                    compare.AT,
                    compare.AUX,
                    *SUPPLEMENTS,
                    *(Path("工具") / name for name in delivery.TOOLS),
                ),
            ),
        )
        for name in names
    }


def run(original, base, reference):
    from verification import book_queue05

    roots = original, base, reference
    require(
        all(root.is_absolute() and root.resolve(strict=True) == root for root in roots)
        and all(
            not a.is_relative_to(b)
            for i, a in enumerate(roots)
            for j, b in enumerate(roots)
            if i != j
        ),
        "三个材料目录须独立，无链接或嵌套",
    )
    before = _snapshot(*roots)
    files = _inputs(original, base)
    raw = delivery._bytes(reference, delivery.BOOK, delivery.REFERENCE_HASH)
    archived, _ = compare._book(compare.checked_file(reference, delivery.BOOK))
    require(len(archived) == 104 and raw not in files.values(), "历史稿范围或参考稿隔离错误")
    previous, recorded = archived[:83], archived[83:]
    delivery._previous(reference, previous, recorded)
    unchanged = {k: sha256(v).hexdigest() for k, v in files.items()}
    # Both legs deliberately use the same recorded result. Neither generates
    # a translation. The second leg must first read its own durable candidate.
    direct = delivery.replay(*roots, recorded)
    collected, queue = book_queue05.replay(dict(files), list(recorded))
    rows = _inspect(recorded, collected)
    require(all(row["exact"] for row in rows), "排队回读与历史原段有差异，禁止交付复演")
    queued = delivery.replay(*roots, collected)
    require(direct == queued, "两份隔离镜像的交付内容或核验记录不同")
    latest, _ = compare._book(compare.checked_file(original, delivery.BOOK))
    require(len(latest) == 104, "当前校订本的章节范围有变化")
    revised = _inspect(recorded, latest[83:])
    require(before == _snapshot(*roots), "核对期间来源已变，无法确认一致性")
    return {
        "mode": "offline_historical_replay",
        "input_files": unchanged,
        "input_bytes": sum(map(len, files.values())),
        "checked_source_count": len(before),
        "source_snapshot": digest(before),
        "historical_prefix": digest(previous),
        "historical_full": digest(archived),
        "sample_sha256": digest(recorded),
        "queue": queue,
        "results": rows,
        "delivery_equal": True,
        "direct_delivery": direct,
        "queued_delivery": queued,
        "later_changes": [row for row in revised if not row["exact"]],
        "unresolved": ["D054 第 12 行编号待核"],
        "new_translations": 0,
        "native_pairs": {"codex": "not_run", "antigravity": "not_run"},
        "limits": [
            "仅回放已合入译文。未复原当日完整交接、模型上下文、实际工具调用和审批。",
            "现行提示作为只读材料，含原项目绝对路径，禁止直接交给执行者。",
            "重建交付单独使用历史台账核对，未授权队列自动批准或发布。",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("original", "base", "reference"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.original, args.base, args.reference), ensure_ascii=False, indent=2))
