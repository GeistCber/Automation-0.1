"""Business rules for native review of a copied bilingual manuscript."""

from contextlib import closing

from actions04.host import Host, ROOT
from jobs.handoff04 import check_ack
from jobs.review04 import audit_copy
from kernel03.graph import digest, load, require
from kernel03.runtime import Runtime


def legacy_issue(home):
    path = home / "prior-04.sqlite3"
    if not path.exists():
        return []
    with closing(Runtime(path, readonly=True)) as old:
        audit_copy(home, old)
        s = old.state()
        require(s["stage"] == "accepted" and s["mode"] == "closed", "前序报告未接受")
        return [
            {"line": r["line"], "note": r["note"]}
            for r in s["facts"]["answer"]["rows"]
            if r["verdict"] != "大意相符"
        ]


class Translation:
    reject_obsolete_drafts = True
    legacy_graph = "668be7880d1c7cf4cdbd2b5014fe3e5df680d6ca226dac3b8d69e61cd6f5cb00"
    name = "translation"
    flow_path = ROOT / "review.json"
    check_ack = staticmethod(check_ack)
    claim_status = "本次副本已恢复，view 表示历史暂停点。先复述记忆，按本次指令继续。"
    confirm_status = (
        "本次副本已明确恢复。view.mode 和 manual_hold 仅为历史记忆，"
        "当前按本次 instruction 和窗口实时指示执行。"
    )
    claim_next = (
        "根据 view 自主推断，调用 confirm，arguments 为 event、token、ack。"
        "ack 必须只含 instance、revision 整数、previous_executor、last_batch、"
        "stop_reason、next_batch、last_effect（最后一个 effect_id）。"
        "批次用完整 id。若原窗收到停止指令，改用 stop，arguments 仅 event、token。"
    )

    def __init__(self, read_seed, read_handoff, read_copy):
        self.read_seed = read_seed
        self.read_handoff = read_handoff
        self.read_copy = read_copy

    def seed(self, home):
        seed = self.read_seed(home)
        seed["fixed"]["handoff"] = self.read_handoff(home, seed["base"])
        seed["issues"] = legacy_issue(home)
        return seed

    @staticmethod
    def scope(seed, legacy_flow=None):
        base = seed["base"]
        # Keep installed 0.5 stop fences effective for the original translation flow.
        return digest(
            [
                base.get("legacy", {}).get("state", {}).get("instance_id"),
                base["batch"]["id"],
                legacy_flow or digest(load(Translation.flow_path)),
            ]
        )

    @staticmethod
    def size(seed):
        return len(seed["base"]["batch"]["lines"])

    @staticmethod
    def check_scope(scope):
        require(
            type(scope) is list
            and scope
            and all(type(n) is int and n > 0 for n in scope)
            and len(scope) == len(set(scope)),
            "核校范围须为不重复的正整数行号",
        )

    @classmethod
    def authorized_scope(cls, seed):
        lines = seed["base"]["batch"].get("lines")
        cls.check_scope(lines)
        source = seed["fixed"]["source"]
        actual = [row["line"] for row in source["rows"]]
        cls.check_scope(actual)
        require(
            seed.get("business05", cls.name) == cls.name
            and source["batch"] == seed["base"]["batch"]
            and actual == lines,
            "原文与核校行号不符",
        )
        return list(lines)

    @staticmethod
    def bind(seed, flow):
        return Host().bind(seed, flow)

    @staticmethod
    def prepare(rt):
        return Host().step(rt)

    def check(self, home, seed):
        job = self.read_copy(home, seed)
        require(
            job.seed() == seed["base"] and legacy_issue(home) == seed["issues"],
            "副本或上次验收已改变",
        )
        return job.job

    @staticmethod
    def validate(job, source, answer):
        job.validate(source["batch"], source["attempt"], answer)

    @staticmethod
    def proof(source, answer):
        return {"lines": source["batch"]["lines"], "matched_quotes": 2 * len(answer["rows"])}

    @staticmethod
    def resume_info(seed, progress):
        lines = seed["base"]["batch"]["lines"]
        seen = {line: set() for line in lines}
        for record in progress:
            require(record["line"] in seen, "历史引文越界")
            seen[record["line"]].add(record["excerpts"])
        return {
            "matched": [{"line": n, "pairs": len(seen[n])} for n in lines if seen[n]],
            "next_unmatched_line": next((n for n in lines if not seen[n]), None),
            "note": "引文命中只证明片段匹配。仍须核对本批所有译义和未决问题。",
        }

    @staticmethod
    def confirm_next(checking):
        if checking:
            return (
                "实际核校。先用 progress 交第11行一组原文与译文的逐字短引，"
                "再在原窗逐项分析两行。不可提交候选。"
            )
        return (
            "先在当前窗口简述已识别的进度。遵守 instruction。用 submit 提交 event、token、answer。"
            "answer 含 attempt、batch、rows，每行含 line、latin、chinese、verdict、note。"
        )

    @staticmethod
    def progress(source, args):
        rows = {r["line"]: r for r in source["rows"]}
        row = rows.get(args["line"])
        require(
            row
            and all(
                5 <= len(args[f].strip()) <= 45 and args[f] in row[f] for f in ("latin", "chinese")
            ),
            "片段须逐字来自当前工作单",
        )
        return {"line": args["line"], "excerpts": digest([args["latin"], args["chinese"]])}

    progress_next = "继续逐句核校。进度不作为候选。"
