"""Tests for the model-agnostic agent. No real model is called: each backend talks to
a local stub server that plays a scripted model. Run: NO_PROXY=127.0.0.1 python3 -m unittest -v"""
import io
import json
import os
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import llm_agent as la
import triage_agent as ta
from backends.openai_compat import OpenAICompatBackend

HERE = Path(__file__).resolve().parent
NOW = datetime(2026, 12, 13, 2, 35, tzinfo=timezone.utc)
ALERTS = json.loads((HERE / "alerts.json").read_text())
FINAL = {"queue": [
    {"alert_id": "ALR-1043", "rank": 1, "decision": "escalate_now", "owner": "Payments Platform", "reason": "r"},
    {"alert_id": "ALR-1042", "rank": 2, "decision": "work_next", "owner": "Identity", "reason": "r"},
    {"alert_id": "ALR-1041", "rank": 3, "decision": "queue", "owner": "Internal Tools", "reason": "r"},
]}


def snapshot():
    return ta.SnapshotFaultscope(ta.DEFAULT_SNAPSHOT)


class StubServer:
    """Serves scripted replies in order and records every request body."""

    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                data = json.dumps(outer.replies.pop(0)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ParseAnswer(unittest.TestCase):
    def test_accepts_fenced_json(self):
        q = la.parse_answer("```json\n" + json.dumps(FINAL) + "\n```", ALERTS)
        self.assertEqual([x["alert_id"] for x in q], ["ALR-1043", "ALR-1042", "ALR-1041"])

    def test_rejects_two_escalations(self):
        bad = json.loads(json.dumps(FINAL))
        bad["queue"][1]["decision"] = "escalate_now"
        with self.assertRaisesRegex(la.AgentError, "more than one"):
            la.parse_answer(json.dumps(bad), ALERTS)

    def test_rejects_missing_alert(self):
        bad = {"queue": FINAL["queue"][:2]}
        with self.assertRaisesRegex(la.AgentError, "expected each"):
            la.parse_answer(json.dumps(bad), ALERTS)

    def test_rejects_prose(self):
        with self.assertRaisesRegex(la.AgentError, "no JSON"):
            la.parse_answer("Payments first, I think.", ALERTS)


class Executor(unittest.TestCase):
    def test_allowlist_and_budget(self):
        ex = la.ToolExecutor(snapshot(), max_calls=2)
        self.assertTrue(ex("update_connector_config", {})[1])  # not allowed
        text, err = ex("list_entities", {"zone_id": "payments"})
        self.assertFalse(err)
        self.assertTrue(all(e["zone_id"] == "payments" for e in json.loads(text)["data"]))
        text, err = ex("list_zones", {})
        self.assertTrue(err)
        self.assertIn("budget", text)


def oa_tool_reply(calls):
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"call_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, (n, a) in enumerate(calls)]}}]}


def oa_text_reply(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


class OpenAICompatible(unittest.TestCase):
    def test_tool_loop_and_final_answer(self):
        stub = StubServer([
            oa_tool_reply([("list_zones", {}), ("get_entity_blast", {"entity_id": "payments-api"})]),
            oa_text_reply(json.dumps(FINAL)),
        ])
        self.addCleanup(stub.close)
        os.environ.pop("FAULTSCOPE_LLM_API_KEY", None)
        backend = OpenAICompatBackend(stub.url + "/v1", "test-model", api_key="dummy")
        result = la.run(snapshot(), backend, ALERTS, 12, NOW)

        self.assertIsNone(result["error"])
        self.assertEqual(result["answer"][0]["alert_id"], "ALR-1043")
        self.assertEqual([c["tool"] for c in result["executor"].log], ["list_zones", "get_entity_blast"])
        first, second = stub.requests
        self.assertEqual(first["path"], "/v1/chat/completions")
        self.assertEqual(first["headers"]["Authorization"], "Bearer dummy")
        self.assertEqual(first["body"]["tool_choice"], "auto")
        tool_msgs = [m for m in second["body"]["messages"] if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tool_msgs], ["call_0", "call_1"])
        self.assertIn("payments", tool_msgs[0]["content"])

        out = io.StringIO()
        la.render(result, ALERTS, backend, "snapshot", out=out)
        self.assertIn("Agree on the full order", out.getvalue())

    def test_bad_answer_falls_back_to_baseline(self):
        stub = StubServer([oa_text_reply("Work payments first.")])
        self.addCleanup(stub.close)
        result = la.run(snapshot(), OpenAICompatBackend(stub.url + "/v1", "m"), ALERTS, 12, NOW)
        self.assertIn("no JSON", result["error"])
        self.assertEqual(result["baseline"][0].alert["id"], "ALR-1043")

    def test_unreachable_server_is_reported(self):
        result = la.run(snapshot(), OpenAICompatBackend("http://127.0.0.1:9/v1", "m", timeout=2), ALERTS, 12, NOW)
        self.assertIn("cannot reach", result["error"])


def msg(content, stop_reason):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 10}}


try:
    import anthropic  # noqa: F401
    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False


@unittest.skipUnless(HAVE_SDK, "pip install -r requirements-claude.txt to test the Claude backend")
class Claude(unittest.TestCase):
    def setUp(self):
        self._key = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "dummy-key-for-local-stub"

    def tearDown(self):
        if self._key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = self._key

    def backend(self, stub):
        from backends.anthropic_claude import ClaudeBackend
        return ClaudeBackend(base_url=stub.url)

    def test_tool_loop_returns_all_results_in_one_message(self):
        stub = StubServer([
            msg([{"type": "tool_use", "id": "tu_1", "name": "list_zones", "input": {}},
                 {"type": "tool_use", "id": "tu_2", "name": "drop_tables", "input": {}}], "tool_use"),
            msg([{"type": "text", "text": json.dumps(FINAL)}], "end_turn"),
        ])
        self.addCleanup(stub.close)
        result = la.run(snapshot(), self.backend(stub), ALERTS, 12, NOW)

        self.assertIsNone(result["error"])
        self.assertEqual(result["answer"][0]["decision"], "escalate_now")
        first, second = stub.requests
        self.assertTrue(first["path"].startswith("/v1/messages"))
        self.assertEqual(first["body"]["model"], "claude-opus-5-5")
        self.assertEqual(first["body"]["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", first["headers"].get("anthropic-beta", ""))
        self.assertNotIn("temperature", first["body"])
        self.assertNotIn("thinking", first["body"])
        last = second["body"]["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertEqual([b["tool_use_id"] for b in last["content"]], ["tu_1", "tu_2"])
        self.assertEqual([b["is_error"] for b in last["content"]], [False, True])

    def test_refusal_is_reported_not_parsed(self):
        stub = StubServer([msg([], "refusal")])
        self.addCleanup(stub.close)
        result = la.run(snapshot(), self.backend(stub), ALERTS, 12, NOW)
        self.assertIn("declined", result["error"])


if __name__ == "__main__":
    unittest.main()
