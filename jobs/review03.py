"""Read-only case study. Import a suspended 0.2 checkpoint, never its successor's cursor."""

from contextlib import closing
from pathlib import Path

from jobs.descartes import Review, INSTRUCTION, SCHEMA
from kernel.engine import verify_memory
from kernel.memory import Memory
from kernel03.graph import digest, require


def capability(event, needs, writes):
    return {"event": event, "needs": needs, "writes": writes}


CONTRACT = {
    "purpose": "independent-report-verification-only",
    "validator": "review-quotes-v1",
    "instructions": digest([INSTRUCTION, SCHEMA]),
    "actions": {
        "read_report": capability("loaded", [], ["candidate", "origin"]),
        "check_quotes": capability("verified", ["candidate", "origin"], ["proof"]),
        "check_order": capability("ordered", ["candidate"], ["order"]),
        "screen_notes": capability("screened", ["proof"], ["ocr", "disputed", "flagged_lines"]),
        "locate_quotes": capability("located", ["proof", "flagged_lines"], ["locations"]),
    },
    "final_requires": ["candidate", "origin", "proof"],
}


def safe_home(path):
    home = Path(path).absolute()
    old = [
        Path("D:/书/哲学著作首版中译"),
        Path("D:/Automation/内核实测-01"),
        Path("D:/Automation/反重力接手实测-01"),
        Path("D:/Automation/GPT接手实测-01"),
    ]
    require(
        home.resolve(strict=True) == home
        and home.is_dir()
        and not any(home.is_relative_to(x.resolve()) for x in old)
        and not (home / "memory.sqlite3").exists(),
        "请使用独立的 0.3 实验目录",
    )
    return home


def archive(path):
    require(
        path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
        "需要独立的归档副本",
    )
    with closing(Memory(path, readonly=True)) as mem, mem.db:
        mem.db.execute("BEGIN")
        require(mem.db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "归档数据库异常")
        s = mem.state()
        receipts, events = verify_memory(mem, s)
        return {"state": s, "events": events, "receipts": receipts}


class ReviewCopy:
    def __init__(self, home):
        self.home = safe_home(home)
        root = self.home / "哲学著作首版中译"
        require(root.is_dir() and root.resolve() == root, "需要独立书库副本")
        self.job = Review(root)
        self.plan = self.job.plan()
        self.material = digest(self.job.pairs)

    def seed(self):
        parent = archive(self.home / "checkpoint-02.sqlite3")
        s = parent["state"]
        require(
            s["plan"] == self.plan
            and s["mode"] == "paused"
            and not s["active"]
            and s["reason"] == "manual_hold"
            and 0 < s["done"] < len(self.plan["batches"]),
            "需要无在途任务的 0.2 人工暂停点",
        )
        for batch, rec in zip(self.plan["batches"], parent["receipts"]):
            self.job.validate(batch, rec["attempt_id"], rec["answer"])
        return {
            "legacy": parent,
            "last_stop": s["last_stop"],
            "material": self.material,
            "contract": CONTRACT,
            "batch": self.plan["batches"][s["done"]],
        }

    def source(self, seed):
        # Only a matching report may cross this boundary. Do not adopt progress from the archive.
        archive_data = archive(self.home / "evidence-02.sqlite3")
        old = seed["legacy"]
        s, successor = old["state"], archive_data["state"]
        i = s["done"]
        require(
            s["instance_id"] == successor["instance_id"]
            and s["plan"] == successor["plan"]
            and old["receipts"] == archive_data["receipts"][:i]
            and old["events"] == archive_data["events"][: s["revision"]]
            and len(archive_data["receipts"]) > i,
            "候选来源与已有记忆不同",
        )
        r = archive_data["receipts"][i]
        trace = {
            e["kind"]: e["data"]
            for e in archive_data["events"]
            if e["attempt_id"] == r["attempt_id"]
        }
        require(
            r["batch_id"] == seed["batch"]["id"]
            and r["transport"]["status"] == "completed"
            and r["binding"]["thread"] == trace["execution_started"]["thread"]
            and r["transport"]["turn"] == trace["turn_accepted"]["turn"]
            and r["result_revision"] == trace["candidate_located"]["result_revision"],
            "历史候选未通过来源校验",
        )
        self.job.validate(seed["batch"], r["attempt_id"], r["answer"])
        return {
            "candidate": r["answer"],
            "origin": {
                "type": "archived",
                "adapter": r["binding"]["adapter"],
                "model": r["binding"]["model"],
                "attempt": r["attempt_id"],
                "turn": r["transport"]["turn"],
                "effect": r["effect_id"],
                "hash": r["result_revision"],
            },
        }

    def worker(self, action, seed, facts, token):
        self.check(seed)
        if action == "read_report":
            return self.source(seed)
        candidate = facts["candidate"]
        require(digest(candidate) == facts["origin"]["hash"], "候选摘要变化")
        rows = candidate["rows"]
        if action == "check_quotes":
            self.job.validate(seed["batch"], facts["origin"]["attempt"], candidate)
            return {
                "proof": {
                    "candidate": digest(candidate),
                    "material": self.material,
                    "lines": seed["batch"]["lines"],
                    "matched_quotes": 2 * len(rows),
                }
            }
        if action == "check_order":
            lines = [r["line"] for r in rows]
            require(lines == seed["batch"]["lines"], "行号或顺序变化")
            return {"order": lines}
        if action == "screen_notes":
            # Identify explicit OCR notes in an existing review. No new semantic verdict.
            marked = [r["line"] for r in rows if "识别" in r["note"] or "OCR" in r["note"].upper()]
            disputed = [r["line"] for r in rows if r["verdict"] != "大意相符"]
            return {
                "ocr": bool(marked),
                "disputed": bool(disputed),
                "flagged_lines": sorted(set(marked + disputed)),
            }
        if action == "locate_quotes":
            positions = {}
            for row in rows:
                if row["line"] in facts["flagged_lines"]:
                    pair = self.job.pairs[row["line"]]
                    positions[str(row["line"])] = {
                        k: pair[k].index(row[k]) for k in ("chinese", "latin")
                    }
            return {"locations": positions}
        raise ValueError("未知本地能力")

    def check(self, seed):
        require(
            seed["material"] == self.material
            and seed["contract"] == CONTRACT
            and seed["legacy"]["state"]["plan"] == self.plan,
            "材料、历史基线或验收约定改变",
        )

    def audit(self, db):
        info = db.audit()
        s = db.state()
        seed = db.inputs(s)
        self.check(seed)
        legacy = seed["legacy"]
        facts = s["facts"]
        if "candidate" in facts:
            require(facts["origin"]["hash"] == digest(facts["candidate"]), "候选不匹配")
            self.job.validate(seed["batch"], facts["origin"]["attempt"], facts["candidate"])
        for action, spec in CONTRACT["actions"].items():
            if action != "read_report" and any(key in facts for key in spec["writes"]):
                check = self.worker(action, seed, facts, None)
                require(all(facts[k] == v for k, v in check.items()), "重验结果不符 " + action)
        return {
            **info,
            "history_hash": digest(legacy["events"]),
            "receipts_hash": digest(legacy["receipts"]),
            "material": self.material,
            "proof": facts.get("proof"),
            "locations": facts.get("locations"),
            "origin": facts.get("origin"),
            "result": "audit_ok",
        }
