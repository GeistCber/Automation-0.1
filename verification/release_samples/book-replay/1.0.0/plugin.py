"""Offline evidence for a single historical file transfer. No host or publishing logic."""

from hashlib import sha256
import json
from pathlib import Path

from actions04.host import ROOT, describe
from jobs.registry import Job
from jobs.schema import TEXT, obj
from kernel03.graph import digest, encode, load, require, validate
from kernel03.runtime import uid


FILES = load(Path(__file__).with_name("files.json"))
BATCH = "resp-4.P84-104"
INPUT_LIMIT = 2 * 1024 * 1024
OUTPUT_LIMIT = 32 * 1024
OUTPUT = "history-candidate.json"


def read(path, limit):
    require(
        path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
        "历史文件不是独立副本",
    )
    require(path.stat().st_size <= limit, "文件超出本次离线附件预算")
    content = path.read_bytes()
    require(0 < len(content) <= limit, "附件为空或超限")
    return content


def snapshot(home):
    root = home / "哲学著作首版中译"
    files, total = {}, 0
    for name in FILES:
        data = read(root / name, INPUT_LIMIT - total)
        if name == FILES[0]:
            book = json.loads(data)
        files[name] = dict(bytes=len(data), sha256=sha256(data).hexdigest())
        total += len(data)
    sections = [s for s in book["outline"] if s["id"] == "resp-4"]
    require(
        len(sections) == 1
        and len(sections[0]["paragraphs"]) == 83
        and book["cursor"]["section"] == "resp-4",
        "须使用 §83 接缝",
    )
    return dict(
        files=files,
        bytes=total,
        input_limit=INPUT_LIMIT,
        output_limit=OUTPUT_LIMIT,
        prior=digest(sections[0]["paragraphs"]),
        cursor=digest(book["cursor"]),
        glossary=digest(book["glossary"]),
        output=OUTPUT,
    )


def candidate(home):
    raw = read(home / OUTPUT, OUTPUT_LIMIT)
    rows = json.loads(raw)
    require(
        type(rows) is list
        and len(rows) == 21
        and all(type(r) is str and r.strip() for r in rows)
        and encode(rows).encode() == raw,
        "须完整提供 §84–104 历史段落数组",
    )
    return dict(
        file=OUTPUT,
        bytes=len(raw),
        sha256=sha256(raw).hexdigest(),
        segments=[sha256(r.encode()).hexdigest() for r in rows],
    )


class Replay:
    name = "book-replay"
    claim_status = "仅限本地历史回放，交接依据为 §83 文件快照。"
    claim_next = "核对快照、段号和本次批次后确认。"
    confirm_status = "按文件清单逐项核验，仅收存历史候选。"

    def use_package(self, manifest):
        self.prompt = manifest["prompt"]

    @staticmethod
    def seed(home):
        require(not (home / OUTPUT).exists(), "建单前不得放入候选")
        data = snapshot(home)
        source = dict(attempt=uid(), batch=dict(id=BATCH, first=84, last=104), **data)
        base = dict(instance="resp-4-offline", revision=83)
        previous = dict(batch_id="resp-4.P1-83", effect_id=digest(data))
        view = dict(
            **base,
            previous_executor="offline-snapshot",
            receipts=[previous],
            batches=[dict(id=previous["batch_id"]), source["batch"]],
            last_stop=dict(reason="snapshot_boundary"),
        )
        expected = dict(
            **base,
            previous_executor=view["previous_executor"],
            last_batch=previous["batch_id"],
            last_effect=previous["effect_id"],
            stop_reason=view["last_stop"]["reason"],
            next_batch=BATCH,
        )
        return dict(
            base=dict(**base, batch=source["batch"]),
            fixed=dict(source=source, handoff=dict(view=view, expected=expected)),
            issues=[dict(file="D054", line=12, note="编号待核")],
            mode="live",
            model_limit=1,
            required=["answer", "evidence", "proof", "decision", "reviewed_hash"],
            grants={
                "archive.prepare": "local",
                "archive.replay": "model",
                "archive.verify": "local",
                "human.review": "decision",
            },
        )

    @staticmethod
    def scope(seed, legacy_flow=None):
        return digest([BATCH, seed["base"]["instance"]])

    @staticmethod
    def check_scope(scope):
        require(scope == [BATCH], "仅允许一份完整的历史批次文件")

    @staticmethod
    def authorized_scope(seed):
        batch = seed["fixed"]["source"]["batch"]
        require(
            seed["base"]["batch"] == batch == dict(id=BATCH, first=84, last=104), "历史批次边界不符"
        )
        return [BATCH]

    @staticmethod
    def size(seed):
        return len(Replay.authorized_scope(seed))

    @staticmethod
    def bind(seed, flow):
        human = describe(ROOT, "human.review")
        spec = human["spec"]
        actions = {
            "archive.prepare": dict(needs=[], writes=["request"], event="prepared"),
            "archive.replay": dict(
                needs=["request"], writes=["answer", "evidence"], event="submitted"
            ),
            "archive.verify": dict(
                needs=["answer", "evidence"], writes=["proof"], event="verified"
            ),
            "human.review": dict(
                needs=spec["needs"], writes=list(spec["writes"]), event=spec["event"]
            ),
        }
        contract = dict(actions=actions, final_requires=seed["required"])
        validate(flow, contract)
        return dict(seed, contract=contract, protocol=1, packages={"human.review": human})

    def request(self, seed):
        return {"prompt": self.prompt + "\n" + encode(seed["fixed"]["source"])}

    def prepare(self, rt):
        def step(action, seed, facts, token):
            require(action == "archive.prepare", "必须先准备历史清单")
            return {"request": self.request(seed)}

        return rt.step(step)

    def check_request(self, seed, request):
        require(request == self.request(seed), "历史文件清单有变化")

    @staticmethod
    def check(home, seed):
        data = snapshot(home)
        require(
            digest(data) == seed["fixed"]["handoff"]["expected"]["last_effect"], "历史输入文件变化"
        )
        return home

    @staticmethod
    def check_ack(handoff, ack):
        require(encode(ack) == encode(handoff["expected"]), "历史回放交接不符")

    @staticmethod
    def confirm_next(checking):
        require(not checking, "不支持引文模式")
        return "提交一份独立成果文件的字节数、摘要及依次排列的 21 个段落摘要。"

    @staticmethod
    def progress(source, args):
        raise ValueError("本实验无逐行领取")

    @staticmethod
    def validate(home, source, answer):
        row = candidate(home)
        expected = dict(attempt=source["attempt"], batch=BATCH, rows=[row])
        require(encode(answer) == encode(expected), "历史候选与附件不符")

    @staticmethod
    def proof(source, answer):
        return dict(attachment=answer["rows"][0]["sha256"], verification="offline_file_only")

    @staticmethod
    def resume_info(seed, progress):
        require(not progress, "不得注入外部进度")
        return dict(first=84, last=104)


def job():
    row = obj(
        dict(
            file=TEXT,
            bytes={"type": "integer"},
            sha256=TEXT,
            segments={"type": "array", "items": TEXT},
        )
    )
    return Job(
        lambda *_: Replay(),
        obj(dict(attempt=TEXT, batch=TEXT, rows={"type": "array", "items": row})),
    )
