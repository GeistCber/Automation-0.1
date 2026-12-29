"""MCP transport checks using only in-memory requests and a synthetic handler."""

import io
import json
import unittest
from unittest.mock import Mock, patch

from pull05.mcp import call, dispatch, serve


def rpc(method, params=None, rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}


class McpTest(unittest.TestCase):
    def setUp(self):
        self.handler = Mock(return_value={"state": "待验收"})
        self.ack = dict(
            instance="i",
            revision=2,
            previous_executor="a",
            last_batch="b",
            stop_reason="paused",
            next_batch="c",
            last_effect="d",
        )
        self.row = dict(line=1, latin="exemplum", chinese="例子", verdict="证据不足", note="样例")
        self.args = {
            "status": {"event": "e"},
            "claim": {"event": "e"},
            "progress": {
                "event": "e",
                "token": "t",
                "line": 1,
                "latin": "exemplum",
                "chinese": "这是一条例子",
            },
            "stop": {"event": "e", "token": "t"},
            "confirm": {"event": "e", "token": "t", "ack": self.ack},
            "submit": {
                "event": "e",
                "token": "t",
                "answer": {"attempt": "n", "batch": "c", "rows": [self.row]},
            },
        }

    def test_tools_share_cli_contract(self):
        listed = dispatch(self.handler, rpc("tools/list"))["result"]["tools"]
        self.assertEqual(set(self.args), {tool["name"] for tool in listed})
        for name, arguments in self.args.items():
            with self.subTest(name=name):
                request = rpc("tools/call", {"name": name, "arguments": arguments})
                result = dispatch(self.handler, request)["result"]
                self.assertEqual(result["structuredContent"], call(self.handler, name, arguments))
                self.assertEqual(
                    json.loads(result["content"][0]["text"]), result["structuredContent"]
                )

    def test_untrusted_fields_and_incomplete_objects_do_not_reach_handler(self):
        for name, args in self.args.items():
            for bad in (
                {**args, "thread": "other"},
                {**args, "path": "x"},
                {**args, "account": "y"},
                {**args, "event": ""},
                {},
            ):
                with self.assertRaises(ValueError):
                    call(self.handler, name, bad)
        for invalid in ({"revision": True}, {"revision": 2.0}, {"sender": "x"}):
            args = {**self.args["confirm"], "ack": {**self.ack, **invalid}}
            with self.assertRaises(ValueError):
                call(self.handler, "confirm", args)
        for invalid in ({"line": False}, {"verdict": "forged"}, {"path": "x"}):
            args = {
                **self.args["submit"],
                "answer": {**self.args["submit"]["answer"], "rows": [{**self.row, **invalid}]},
            }
            with self.assertRaises(ValueError):
                call(self.handler, "submit", args)
        self.handler.assert_not_called()

    def test_notifications_never_claim_and_failures_do_not_leak(self):
        request = rpc("tools/call", {"name": "claim", "arguments": {"event": "e"}})
        del request["id"]
        self.assertIsNone(dispatch(self.handler, request))
        self.handler.assert_not_called()
        self.handler.side_effect = RuntimeError("private local data")
        reply = dispatch(self.handler, {**request, "id": 3})
        self.assertTrue(reply["result"]["isError"])
        self.assertNotIn("private", json.dumps(reply))

    def test_stdio_handshake_framing_and_malformed_inputs(self):
        for version in ("2025-11-25", "2025-06-18"):
            self.handler.reset_mock()
            request = rpc("tools/call", {"name": "claim", "arguments": self.args["claim"]})
            messages = [
                request,
                rpc("initialize", {"protocolVersion": version}, "init"),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                rpc("ping"),
                request,
                rpc("unknown"),
            ]
            stream = "\n".join(map(json.dumps, messages)) + '\n{"a":1,"a":2}\n'
            with patch("sys.stdin", io.StringIO(stream)), patch("sys.stdout", io.StringIO()) as out:
                serve(self.handler)
            results = list(map(json.loads, out.getvalue().splitlines()))
            self.assertEqual(len(results), 6)
            self.assertIn("error", results[0])
            self.assertEqual(results[1]["id"], "init")
            self.assertEqual(results[1]["result"]["protocolVersion"], version)
            self.assertEqual(results[2]["result"], {})
            self.assertEqual(results[3]["result"]["structuredContent"], self.handler.return_value)
            self.assertEqual(results[4]["error"]["code"], -32601)
            self.assertEqual(results[5]["error"]["code"], -32700)
            self.handler.assert_called_once_with("claim", self.args["claim"])
