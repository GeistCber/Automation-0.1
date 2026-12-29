"""Read-only consistency checks for the historical translation snapshot."""

import hashlib
import json
from pathlib import Path


def read(path: Path) -> dict:
    """Read UTF-8 project JSON, with or without the original byte order mark."""
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check(condition: object, what: str) -> None:
    """Reject a mismatch before assigning work from the snapshot."""
    if not condition:
        raise ValueError(what)


def canonical_digest(value: object) -> str:
    """Preserve the byte representation used by the historical merge ledger."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def resolve(root: Path, relative: str) -> Path:
    """Resolve a reference only if the result belongs to this project."""
    path = (root / relative).resolve()
    check(root in path.parents, "项目外引用")
    return path


def _verified_files(root: Path, state: dict, manifest: dict) -> tuple[dict, dict]:
    """Resolve the snapshot index and compare each file with its stored digest."""
    refs = {k: resolve(root, v) for k, v in state["refs"].items()}
    files = {refs[k]: digest for k, digest in state["file_sha256"].items()}
    files[refs["queue"]] = state["queue_observation"]["snapshot_queue_sha256"]
    for group in ["rules", "reference_implementation", "domain_tools", "snapshot_indexes"]:
        files.update({resolve(root, name): checksum for name, checksum in manifest[group].items()})
    changed = []
    for path, digest in files.items():
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            changed.append(str(path.relative_to(root)))
    check(not changed, "与示例快照不同或缺失，请先检查版本，勿覆盖现稿：" + "、".join(changed))
    return refs, files


def _check_queue(refs: dict, state: dict, profile: dict, policy: dict) -> None:
    q = read(refs["queue"])
    check(not any(t["status"] == "in_progress" for t in q["tasks"]), "队列有未结案任务")
    pending = sorted(
        (t for t in q["tasks"] if t["status"] == "pending"), key=lambda t: t["priority"]
    )
    check(
        [t["id"] for t in pending] == state["queue_observation"]["pending_in_order"], "候选顺序不同"
    )
    check(
        pending[0]["id"] == state["next"]["when_reconciled_and_enabled"]["task_id"],
        "首选候选任务变化",
    )
    check(pending[0]["book_json"] == state["refs"]["book"], "正式书稿路径变化")
    check(
        pending[0]["retries"] == state["queue_observation"]["first_task_retries"],
        "任务失败计数变化",
    )
    check(q["budget"]["default_lease_minutes"] == policy["lease_minutes"], "租约时长变化")
    check(q["budget"]["max_retries_per_task"] == policy["max_retries_per_task"], "重试上限变化")
    for name in ["max_sections_per_run", "max_source_pages_per_run"]:
        check(q["budget"][name] == profile["work_unit"][name], "工作量边界变化")


def _check_manuscript(root: Path, refs: dict, files: dict, state: dict) -> None:
    book = read(refs["book"])
    formal = state["domain"]["formal"]
    check(resolve(root, book["source"]) == refs["source"], "底本引用变化")
    check(canonical_digest(book["cursor"]) == formal["cursor_sha256"], "游标变化")
    check(canonical_digest(book["glossary"]) == formal["glossary_sha256"], "术语变化")
    check(book["cursor"]["last"].endswith(formal["last_suffix"]), "上段末句变化")
    check(book["cursor"]["next"].startswith(formal["next_heading"]), "下段起点变化")
    (ix,) = [i for i, s in enumerate(book["outline"]) if s["id"] == formal["section"]]
    segments = book["outline"][ix]["paragraphs"]
    check(len(segments) == formal["paragraph_count"], "段数变化")
    check(book["outline"][ix + 1]["id"] == formal["next_section"], "下一章节变化")
    digest = canonical_digest(segments)
    ledger = read(refs["ledger"])["accepted_tasks"][state["last_confirmed"]["last_merge_id"]]
    check(
        digest == formal["paragraphs_sha256"] == ledger["result_section_sha256"],
        "正式段落与合并台账有差异",
    )
    rec = read(refs["compile_record"])
    for key in ["book", "source"]:
        check(rec[key + "_sha256"] == files[refs[key]], "编译输入变化")
    for key in ["docx", "pdf", "chapter_table"]:
        check(rec["outputs"][refs[key].name] == files[refs[key]], "编译产物变化")


def _check_auxiliary(refs: dict, state: dict) -> None:
    aux = state["domain"]["auxiliary"]
    compare = refs[aux["candidate_id"]]
    check(compare.name in refs["aux_index"].read_text(encoding="utf-8-sig"), "辅助稿索引未命中")
    page_map = refs["aux_pages"].read_text(encoding="utf-8-sig").splitlines()
    first, last = (int(x[2:]) for x in aux["candidate_pages"])
    for page in range(first, last + 1):
        check(
            any(line.startswith(f"PA{page}\t") and compare.name + ":" in line for line in page_map),
            "辅助稿页码未命中",
        )


def verify(root: Path, state: dict, profile: dict, policy: dict, manifest: dict) -> int:
    """Return the file count only after the queue, manuscript and index all agree."""
    root = root.resolve(strict=True)
    refs, files = _verified_files(root, state, manifest)
    _check_queue(refs, state, profile, policy)
    _check_manuscript(root, refs, files, state)
    _check_auxiliary(refs, state)
    return len(files)
