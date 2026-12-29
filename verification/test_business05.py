"""Exercise the pull protocol against a local count, without either desktop."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jobs.registry import adapter_for
from kernel03.graph import digest, encode, load
from pull05 import broker
from pull05.broker import Broker, create
from pull05.plan import options


SAMPLES = Path(__file__).resolve().parents[1] / "extensions" / "business05"
THREAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


class AdapterRegistryTest(TestCase):
    def test_registered_adapters_and_legacy_broker_readers(self):
        with (
            patch.object(broker, "seed_from_copy") as read,
            patch.object(broker, "handoff_from_copy") as handoff,
            patch.object(broker, "check_copy") as check,
        ):
            adapter = broker.business_adapter("translation")
            self.assertIs(adapter.read_seed, read)
            self.assertIs(adapter.read_handoff, handoff)
            self.assertIs(adapter.read_copy, check)
            self.assertEqual(broker.business_adapter("inventory").name, "inventory")
        for value in ("jobs.translation.Translation", "../inventory", "", None, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                adapter_for(value)

    def test_scopes_require_domain_identifiers_and_actual_material_order(self):
        for name, key, rows, field, scope, bad in (
            ("translation", "lines", "rows", "line", [11, 12], ([True], [0], ["11"], [11, 11])),
            (
                "inventory",
                "skus",
                "items",
                "sku",
                ["A01", "B02"],
                ([11], [""], ["../X"], ["A01", "A01"]),
            ),
        ):
            adapter = adapter_for(name)
            for invalid in ([], None, *bad):
                with self.subTest(name=name, scope=invalid), self.assertRaises(ValueError):
                    adapter.check_scope(invalid)
            batch = {"id": "fixture", key: scope}
            source = {"batch": batch, rows: [{field: value} for value in scope]}
            seed = {"base": {"batch": batch}, "fixed": {"source": source}, "business05": name}
            self.assertEqual(adapter.authorized_scope(seed), scope)
            source[rows].reverse()
            with self.assertRaises(ValueError):
                adapter.authorized_scope(seed)


class InventoryTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.snapshot = self.home / "inventory.json"
        copyfile(SAMPLES / "inventory.json", self.snapshot)
        self.plan = load(SAMPLES / "count-plan.json")

    def start(self, **kwargs):
        event = create(self.home, "codex", THREAD, **(kwargs or options(self.plan)))
        self.b = self.reopen(event)
        return event

    def reopen(self, event):
        b = Broker(self.home, event)
        self.addCleanup(b.close)
        return b

    def call(self, name, **kwargs):
        m = self.b.meta()
        return self.b.handle(name, {"event": m["event"], **kwargs}, m["host"], m["thread"])

    def claim(self):
        reply = self.call("claim")
        view = reply["view"]
        receipt = view["receipts"][-1]
        ack = dict(
            instance=view["instance"],
            revision=view["revision"],
            previous_executor=view["previous_executor"],
            last_batch=receipt["batch_id"],
            stop_reason=view["last_stop"]["reason"],
            next_batch=view["batches"][-1]["id"],
            last_effect=receipt["effect_id"],
        )
        return reply["token"], ack

    def receive(self):
        token, ack = self.claim()
        reply = self.call("confirm", token=token, ack=ack)
        work = json.loads(reply["work"].split("\n", 1)[1])
        answer = {
            "attempt": work["attempt"],
            "batch": work["batch"],
            "rows": [
                {"sku": row["sku"], "delta": row["counted"] - row["book"]} for row in work["items"]
            ],
        }
        return token, reply, answer

    def test_count_after_host_change_and_reopen(self):
        event = self.start()
        before = self.snapshot.read_bytes()
        self.assertEqual(self.b.notify(lambda *_: {"status": "queued"})["status"], "queued")
        token, ack = self.claim()
        self.b.control("pause")
        self.b.close()
        self.b = self.reopen(event)
        self.assertTrue(self.b.blocked())
        self.b.control("resume", host="antigravity", thread=OTHER)
        with self.assertRaises(ValueError):
            self.call("confirm", token=token, ack=ack)
        token, reply, answer = self.receive()
        self.assertEqual(reply["terms"], self.plan["terms"])
        self.assertEqual([row["delta"] for row in answer["rows"]], [-2, 3])
        self.assertEqual(self.call("submit", token=token, answer=answer)["status"], "stored")
        self.b.close()
        self.b = self.reopen(event)
        self.assertEqual(self.call("submit", token=token, answer=answer)["status"], "duplicate")
        with self.assertRaises(ValueError):
            self.b.verify(THREAD, "fixture")
        self.assertEqual(self.b.verify(OTHER, "fixture")["phase"], "review")
        state = self.b.rt.state()
        proof = state["facts"]["proof"]
        self.assertEqual(
            (proof["skus"], proof["net_delta"], proof["discrepancies"]), (["A01", "B02"], 1, 2)
        )
        self.assertEqual(self.b.decide(state["entry"], "approve")["stage"], "accepted")
        self.assertEqual(self.b.audit()["received"], 4)
        self.assertEqual(self.snapshot.read_bytes(), before)

    def test_snapshot_not_translation_and_no_fabricated_quantities(self):
        self.start(business="inventory")
        token, reply, answer = self.receive()
        self.assertNotIn("terms", reply)
        self.assertNotIn("latin", reply["work"])
        for rows in (
            answer["rows"][1:],
            answer["rows"][::-1],
            [{"sku": "A01", "delta": False}, answer["rows"][1]],
            [{"sku": "A02", "delta": -2}, answer["rows"][1]],
            [{"sku": "A01", "delta": -2.0}, answer["rows"][1]],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.call("submit", token=token, answer={**answer, "rows": rows})
        with self.assertRaises(ValueError):
            self.call("progress", token=token)
        changed = load(self.snapshot)
        changed["items"][0]["counted"] += 1
        self.snapshot.write_text(encode(changed), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.call("submit", token=token, answer=answer)
        self.assertNotIn("candidate", self.b.meta())

    def test_inventory_scope_budget_and_definition_cannot_expand(self):
        for name, change in (
            ("batch", {"scope": ["A01", "C03"]}),
            ("host", {"allowed_hosts": ["antigravity"]}),
            ("budget", {"limits": {**self.plan["limits"], "max_request_bytes": 1}}),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.start(**options({**self.plan, **change}))
        self.assertEqual(list(self.home.glob("native05-*.sqlite3")), [])
        self.plan["allowed_hosts"] = ["codex"]
        event = self.start()
        self.assertEqual(
            create(self.home, "codex", THREAD, event=event, **options(self.plan)), event
        )
        with self.assertRaises(ValueError):
            create(self.home, "codex", THREAD, event=event, business="translation")
        self.b.control("pause")
        with self.assertRaises(ValueError):
            self.b.control("resume", host="antigravity", thread=OTHER)
        self.assertEqual(self.b.status()["phase"], "paused")

    def test_duplicate_sku_and_non_integer_counts_are_refused(self):
        data = load(self.snapshot)
        for field, value in (("sku", "A01"), ("counted", -1), ("book", True), ("counted", 3.0)):
            changed = deepcopy(data)
            changed["items"][1][field] = value
            self.snapshot.write_text(encode(changed), encoding="utf-8")
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.start(business="inventory")

    def test_custom_stage_names_same_batch_and_explicit_rejection(self):
        graph = load(SAMPLES / "inventory-flow.json")
        graph["version"] = 2
        for old, new in (
            ("model", "recount"),
            ("verify", "check"),
            ("human", "supervisor"),
            ("rejected", "returned"),
        ):
            graph["states"][new] = graph["states"].pop(old)
            for edge in graph["edges"]:
                for key in ("from", "to"):
                    if edge[key] == old:
                        edge[key] = new
        self.start(**options({**self.plan, "flow": graph}))
        self.assertEqual(self.b.status()["stage"], "recount")
        token, _, answer = self.receive()
        other = create(self.home, "antigravity", OTHER, **options(self.plan))
        with closing(Broker(self.home, other)) as sibling:
            self.assertEqual(sibling.scope, self.b.scope)
            with self.assertRaises(ValueError):
                sibling.handle("claim", {"event": other}, "antigravity", OTHER)
            self.call("submit", token=token, answer=answer)
            self.b.verify(THREAD, "fixture")
            self.assertEqual(
                self.b.decide(self.b.rt.state()["entry"], "reject")["stage"], "returned"
            )
            self.assertEqual(self.b.audit()["received"], 4)
            self.assertEqual(self.b.rt.state()["facts"]["reviewed_hash"], digest(answer))
            self.assertIn("token", sibling.handle("claim", {"event": other}, "antigravity", OTHER))
