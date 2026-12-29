"""Reconcile a bounded inventory snapshot without changing the stock ledger."""

from actions04.host import ROOT, describe
from kernel03.graph import digest, encode, load, require, valid, validate
from kernel03.runtime import uid


def read_snapshot(home) -> dict:
    """Validate the local inventory snapshot before it becomes part of a frozen job."""
    path = home / "inventory.json"
    require(
        path.is_file()
        and path.resolve() == path
        and path.stat().st_nlink == 1
        and path.stat().st_size <= 131072,
        "需要副本内独立的 inventory.json",
    )
    data = load(path)
    require(
        type(data) is dict
        and set(data) == {"instance", "revision", "batch", "items"}
        and valid(data["instance"])
        and valid(data["batch"])
        and type(data["revision"]) is int
        and data["revision"] > 0
        and type(data["items"]) is list
        and data["items"],
        "库存快照格式有误",
    )
    skus = set()
    for row in data["items"]:
        require(
            type(row) is dict
            and set(row) == {"sku", "book", "counted"}
            and valid(row["sku"])
            and row["sku"] not in skus
            and all(type(row[k]) is int and 0 <= row[k] <= 10**9 for k in ("book", "counted")),
            "货号重复、格式有误或库存数量越界",
        )
        skus.add(row["sku"])
    return data


def snapshot_seed(data: dict, attempt: str) -> dict:
    """Bind the requested SKUs and revision to this single counting attempt."""
    instance, revision = data["instance"], data["revision"]
    batch = {"id": data["batch"], "skus": [row["sku"] for row in data["items"]]}
    source = {"attempt": attempt, "batch": batch, "items": data["items"]}
    # The receipt identifies the import, not a previous model run or a completed count.
    receipt = {"batch_id": "import-" + batch["id"], "effect_id": digest(data)}
    view = {
        "instance": instance,
        "revision": revision,
        "previous_executor": "inventory-import",
        "batches": [{"id": receipt["batch_id"]}, batch],
        "last_stop": {"reason": "awaiting_reconciliation"},
        "receipts": [receipt],
    }
    ack = {
        "instance": instance,
        "revision": revision,
        "previous_executor": view["previous_executor"],
        "last_batch": receipt["batch_id"],
        "stop_reason": view["last_stop"]["reason"],
        "next_batch": batch["id"],
        "last_effect": receipt["effect_id"],
    }
    return {
        "base": {"instance": instance, "revision": revision, "batch": batch},
        "fixed": {"source": source, "handoff": {"view": view, "expected": ack}},
        "issues": [],
        "mode": "live",
        "model_limit": 1,
        "required": ["answer", "evidence", "proof", "decision", "reviewed_hash"],
        "grants": {
            "inventory.prepare": "local",
            "inventory.reconcile": "model",
            "inventory.verify": "local",
            "human.review": "decision",
        },
    }


class Inventory:
    """Check count differences against the snapshot without updating the source ledger."""

    name = "inventory"
    flow_path = ROOT.parent / "business05" / "inventory-flow.json"
    legacy_graph = "aaa058c451eecf18659b512720d42a47ff2b75a159f9bd2a9265957a59c47a1e"
    claim_status = "盘点表已导入，等待按批次核对。导入回执不代表盘点完成。"
    confirm_status = "仅核对当前盘点批次，不改动库存。"
    claim_next = (
        "从 view 复述导入进度，用 confirm 提交 event、token、ack。"
        "ack 只含 instance、revision 整数、"
        "previous_executor、last_batch、stop_reason、next_batch、last_effect。"
        "last_batch 和 last_effect 取最后的导入回执，next_batch 为待核对的完整批次 id。"
    )

    @staticmethod
    def seed(home):
        return snapshot_seed(read_snapshot(home), uid())

    @staticmethod
    def scope(seed, legacy_flow=None):
        return digest(["inventory", seed["base"]["instance"], seed["base"]["batch"]["id"]])

    @staticmethod
    def size(seed):
        return len(seed["fixed"]["source"]["items"])

    @staticmethod
    def check_scope(scope):
        require(
            type(scope) is list
            and scope
            and all(valid(sku) for sku in scope)
            and len(scope) == len(set(scope)),
            "盘点范围须为不重复的货号",
        )

    @classmethod
    def authorized_scope(cls, seed):
        skus = seed["base"]["batch"].get("skus")
        cls.check_scope(skus)
        source = seed["fixed"]["source"]
        require(
            seed.get("business05", cls.name) == cls.name
            and source["batch"] == seed["base"]["batch"]
            and [item["sku"] for item in source["items"]] == skus,
            "盘点材料与货号不符",
        )
        return list(skus)

    @staticmethod
    def bind(seed, flow):
        # These are in-process and pull actions. Only the human action invokes an
        # external package, pinned and checked by the same Host as in 0.4.
        human = describe(ROOT, "human.review")
        spec = human["spec"]
        require(spec["kind"] == "human" and spec["effect"] == "decision", "人工复核包不符")
        actions = {
            "inventory.prepare": {"needs": [], "writes": ["request"], "event": "prepared"},
            "inventory.reconcile": {
                "needs": ["request"],
                "writes": ["answer", "evidence"],
                "event": "reviewed",
            },
            "inventory.verify": {
                "needs": ["answer", "evidence"],
                "writes": ["proof"],
                "event": "verified",
            },
            "human.review": {
                "needs": spec["needs"],
                "writes": list(spec["writes"]),
                "event": spec["event"],
            },
        }
        contract = {"actions": actions, "final_requires": seed["required"]}
        validate(flow, contract)
        return {**seed, "contract": contract, "packages": {"human.review": human}, "protocol": 1}

    @staticmethod
    def prepare(rt):
        def request(action, seed, facts, token):
            require(action == "inventory.prepare", "库存入口必须先准备材料")
            source = seed["fixed"]["source"]
            work = {
                "attempt": source["attempt"],
                "batch": source["batch"]["id"],
                "items": source["items"],
            }
            return {
                "request": {
                    "prompt": "按原顺序逐项核算差额 delta = counted - book，保留零值与负号。\n"
                    + encode(work)
                }
            }

        return rt.step(request)

    @staticmethod
    def check(home, seed):
        data = read_snapshot(home)
        current = snapshot_seed(data, seed["fixed"]["source"]["attempt"])
        require(
            seed["fixed"] == current["fixed"] and seed["base"] == current["base"], "库存快照已改变"
        )
        return data

    @staticmethod
    def check_ack(handoff, ack):
        require(
            type(ack) is dict and encode(ack) == encode(handoff["expected"]), "盘点交接回执不符"
        )

    @staticmethod
    def confirm_next(checking):
        require(not checking, "库存盘点不使用原文校勘模式")
        return (
            "用 submit 提交 event、token、answer。answer 仅含原 attempt、batch 与 rows，"
            "每行仅含货号 sku 与整数 delta。"
        )

    @staticmethod
    def progress(source, args):
        raise ValueError("库存盘点不支持引文进度")

    @staticmethod
    def validate(data, source, answer):
        expected = {
            "attempt": source["attempt"],
            "batch": data["batch"],
            "rows": [{"sku": r["sku"], "delta": r["counted"] - r["book"]} for r in data["items"]],
        }
        require(
            type(answer) is dict and encode(answer) == encode(expected),
            "盘点批次、货号、顺序或差额不符",
        )

    @staticmethod
    def proof(source, answer):
        return {
            "skus": source["batch"]["skus"],
            "net_delta": sum(row["delta"] for row in answer["rows"]),
            "discrepancies": sum(row["delta"] != 0 for row in answer["rows"]),
        }

    @staticmethod
    def resume_info(seed, progress):
        require(not progress, "盘点不能导入翻译引文")
        return {
            "remaining_skus": seed["base"]["batch"]["skus"],
            "note": "尚无已收存候选，按原顺序核对。",
        }
