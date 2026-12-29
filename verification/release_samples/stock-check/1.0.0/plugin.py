"""Independent offline count, using only a copied snapshot and public job contracts."""

from actions04.host import ROOT, describe
from jobs.registry import Job
from jobs.schema import TEXT, obj
from kernel03.graph import digest, encode, load, require, valid, validate
from kernel03.runtime import uid


def snapshot(home):
    path = home / "inventory.json"
    require(
        path.is_file()
        and path.resolve() == path
        and path.stat().st_nlink == 1
        and path.stat().st_size <= 131072,
        "需要独立副本内的库存快照",
    )
    data = load(path)
    require(
        type(data) is dict
        and set(data) == {"instance", "revision", "batch", "items"}
        and valid(data["instance"])
        and valid(data["batch"])
        and type(data["revision"]) is int
        and data["revision"] > 0
        and type(data["items"]) is list,
        "库存快照格式无效",
    )
    for row in data["items"]:
        require(
            type(row) is dict
            and set(row) == {"sku", "book", "counted"}
            and all(type(row[k]) is int and 0 <= row[k] <= 10**9 for k in ("book", "counted")),
            "库存记录有误",
        )
    StockCheck.check_scope([row["sku"] for row in data["items"]])
    return data


class StockCheck:
    name = "stock-check"
    claim_status = "待核对当前快照中各货号的账实差异。"
    claim_next = (
        "从 view 取得 instance、revision、previous_executor，"
        "最后一条 receipts 中的 batch_id 和 effect_id 分别为 last_batch 和 last_effect，"
        "last_stop.reason 为 stop_reason，末项批次 id 为 next_batch。用 confirm 提交七项 ack。"
    )
    confirm_status = "仅核对本次快照，不修改库存。"

    def use_package(self, manifest):
        prompt = manifest["prompt"]
        require(type(prompt) is str and prompt.strip(), "未提供盘点说明")
        self.prompt = prompt

    @staticmethod
    def seed(home):
        data = snapshot(home)
        batch = dict(id=data["batch"], skus=[r["sku"] for r in data["items"]])
        source = dict(attempt=uid(), batch=batch, items=data["items"])
        base = dict(instance=data["instance"], revision=data["revision"])
        imported = "import-" + batch["id"]
        receipt = dict(batch_id=imported, effect_id=digest(data))
        ack = dict(
            **base,
            previous_executor="stock-import",
            last_batch=imported,
            last_effect=receipt["effect_id"],
            stop_reason="awaiting_count",
            next_batch=batch["id"],
        )
        view = dict(
            **base,
            previous_executor=ack["previous_executor"],
            receipts=[receipt],
            batches=[{"id": imported}, batch],
            last_stop={"reason": ack["stop_reason"]},
        )
        return {
            "base": {**base, "batch": batch},
            "fixed": {"source": source, "handoff": {"view": view, "expected": ack}},
            "issues": [],
            "mode": "live",
            "model_limit": 1,
            "required": ["answer", "evidence", "proof", "decision", "reviewed_hash"],
            "grants": {
                "stock.prepare": "local",
                "stock.count": "model",
                "stock.verify": "local",
                "human.review": "decision",
            },
        }

    @staticmethod
    def scope(seed, legacy_flow=None):
        # Both adapters must agree on ownership of the same physical count.
        base = seed["base"]
        return digest(["inventory", base["instance"], base["batch"]["id"]])

    @staticmethod
    def check_scope(skus):
        require(
            type(skus) is list
            and skus
            and all(valid(s) for s in skus)
            and len(set(skus)) == len(skus),
            "货号为空、无效或重复",
        )

    @classmethod
    def authorized_scope(cls, seed):
        source = seed["fixed"]["source"]
        skus = [r["sku"] for r in source["items"]]
        cls.check_scope(skus)
        require(
            seed.get("business05", cls.name) == cls.name
            and source["batch"] == seed["base"]["batch"]
            and source["batch"]["skus"] == skus,
            "快照与货号不一致",
        )
        return skus

    @staticmethod
    def size(seed):
        return len(seed["fixed"]["source"]["items"])

    @staticmethod
    def bind(seed, flow):
        human = describe(ROOT, "human.review")
        spec = human["spec"]
        require(spec["kind"] == "human" and spec["effect"] == "decision", "复核包未授权")
        actions = {
            "stock.prepare": dict(needs=[], writes=["request"], event="prepared"),
            "stock.count": dict(needs=["request"], writes=["answer", "evidence"], event="counted"),
            "stock.verify": dict(needs=["answer", "evidence"], writes=["proof"], event="verified"),
            "human.review": dict(
                needs=spec["needs"], writes=list(spec["writes"]), event=spec["event"]
            ),
        }
        contract = dict(actions=actions, final_requires=seed["required"])
        validate(flow, contract)
        return dict(seed, contract=contract, protocol=1, packages={"human.review": human})

    def request(self, seed):
        source = seed["fixed"]["source"]
        material = {**source, "batch": source["batch"]["id"]}
        return {"prompt": self.prompt + "\n" + encode(material)}

    def prepare(self, rt):
        def prepare(action, seed, facts, token):
            require(action == "stock.prepare", "盘点必须先读取快照")
            return {"request": self.request(seed)}

        return rt.step(prepare)

    def check_request(self, seed, request):
        require(request == self.request(seed), "盘点材料与扩展不匹配")

    @staticmethod
    def check(home, seed):
        data = snapshot(home)
        receipt = seed["fixed"]["handoff"]["expected"]["last_effect"]
        require(digest(data) == receipt, "库存快照已变")
        return data

    @staticmethod
    def check_ack(handoff, ack):
        require(encode(ack) == encode(handoff["expected"]), "盘点交接不符")

    @staticmethod
    def confirm_next(checking):
        require(not checking, "盘点不支持引文模式")
        return "用 submit 提交 event、token 和 answer。answer 仅含 attempt、batch 及有序 rows。"

    @staticmethod
    def progress(source, args):
        raise ValueError("盘点不支持引文进度")

    @staticmethod
    def validate(data, source, answer):
        rows = [dict(sku=r["sku"], delta=r["counted"] - r["book"]) for r in data["items"]]
        expected = dict(attempt=source["attempt"], batch=data["batch"], rows=rows)
        require(encode(answer) == encode(expected), "盘点尝试、货号顺序或差额有误")

    @staticmethod
    def proof(source, answer):
        deltas = [r["delta"] for r in answer["rows"]]
        return dict(
            skus=source["batch"]["skus"],
            net_delta=sum(deltas),
            discrepancies=sum(n != 0 for n in deltas),
        )

    @staticmethod
    def resume_info(seed, progress):
        require(not progress, "盘点无引文记录")
        return {"remaining_skus": seed["base"]["batch"]["skus"]}


def job():
    item = obj({"sku": TEXT, "delta": {"type": "integer"}})
    submit = obj({"attempt": TEXT, "batch": TEXT, "rows": {"type": "array", "items": item}})
    return Job(lambda *_: StockCheck(), submit)
