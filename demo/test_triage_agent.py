"""Tests for the Faultscope triage demo. Run: python3 -m unittest -v"""
import io
import json
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import triage_agent as ta

HERE = Path(__file__).resolve().parent
NOW = datetime(2026, 12, 13, 2, 35, tzinfo=timezone.utc)


def alerts():
    return json.loads((HERE / "alerts.json").read_text())


class SnapshotTriage(unittest.TestCase):
    def setUp(self):
        self.fs = ta.SnapshotFaultscope(ta.DEFAULT_SNAPSHOT)

    def ranked(self, queue):
        results, _ = ta.triage_queue(self.fs, queue, NOW)
        return sorted(results, key=lambda t: (-t.score, t.alert["received_at"]))

    def test_payments_alert_is_escalated_first(self):
        ranked = self.ranked(alerts())
        self.assertEqual([t.alert["id"] for t in ranked], ["ALR-1043", "ALR-1042", "ALR-1041"])
        self.assertTrue(ta.decision(ranked[0], 1).startswith("ESCALATE NOW"))
        self.assertEqual(ranked[0].owner, "Payments Platform")

    def test_owner_falls_back_to_service_owner_and_says_so(self):
        top = self.ranked(alerts())[0]
        self.assertIn("no zone owner", top.owner_source)

    def test_label_lookup_prefers_entity_with_owner(self):
        ent = ta.resolve_entity(self.fs.call("list_entities")["data"], "payments-api")
        self.assertEqual(ent["owner"], "Payments Platform")

    def test_unknown_entity_gets_severity_only_and_a_caveat(self):
        q = [{"id": "X", "received_at": "2026-12-13T09:00:00Z", "severity": "high", "entity": "nope", "title": "t"}]
        t = self.ranked(q)[0]
        self.assertIsNone(t.zone)
        self.assertEqual(t.score, 30)
        self.assertTrue(any("does not know" in c for c in t.caveats))

    def test_missing_blast_is_unknown_not_zero(self):
        q = [{"id": "X", "received_at": "2026-12-13T09:00:00Z", "severity": "low",
              "entity": "northwind/payments-api", "title": "t"}]
        t = self.ranked(q)[0]
        self.assertIsNone(t.blast_count)
        self.assertTrue(any("not available" in c for c in t.caveats))

    def test_stopped_and_simulated_inputs_are_flagged(self):
        caveats = " ".join(self.ranked(alerts())[0].caveats)
        self.assertIn("snyk", caveats)
        self.assertIn("simulated", caveats)

    def test_render_shows_both_queues_and_rubric(self):
        results, meta = ta.triage_queue(self.fs, alerts(), NOW)
        buf = io.StringIO()
        ta.render(results, meta, "snapshot", out=buf)
        out = buf.getvalue()
        for text in ("WITHOUT FAULTSCOPE", "WITH FAULTSCOPE", "RUBRIC", "(was 3, ▲2)", "read-only"):
            self.assertIn(text, out)


class _StubMcp(BaseHTTPRequestHandler):
    """Answers like a streamable-HTTP MCP server, replaying the snapshot."""
    snapshot = json.loads(ta.DEFAULT_SNAPSHOT.read_text())["tools"]
    use_sse = False
    seen_auth = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen_auth.append(self.headers.get("Authorization"))
        if "id" not in msg:
            self.send_response(202)
            self.end_headers()
            return
        if msg["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "stub"}}
        else:
            name, args = msg["params"]["name"], msg["params"]["arguments"]
            payload = self.snapshot[name]
            if name == "get_entity_blast":
                payload = payload[args["entity_id"]]
            result = {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}
        body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "s-1")
        if self.use_sse:
            self.send_header("Content-Type", "text/event-stream")
            data = f"event: message\ndata: {body}\n\n".encode()
        else:
            self.send_header("Content-Type", "application/json")
            data = body.encode()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LiveClientAgainstStub(unittest.TestCase):
    def run_with(self, sse):
        _StubMcp.use_sse = sse
        _StubMcp.seen_auth = []
        srv = HTTPServer(("127.0.0.1", 0), _StubMcp)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            fs = ta.McpFaultscope(f"http://127.0.0.1:{srv.server_port}/mcp", token="dummy")
            self.assertEqual(fs.session_id, "s-1")
            results, _ = ta.triage_queue(fs, alerts(), NOW)
        finally:
            srv.shutdown()
            srv.server_close()
        top = max(results, key=lambda t: t.score)
        self.assertEqual(top.alert["id"], "ALR-1043")
        self.assertTrue(all(a == "Bearer dummy" for a in _StubMcp.seen_auth))

    def test_json_responses(self):
        self.run_with(sse=False)

    def test_event_stream_responses(self):
        self.run_with(sse=True)


if __name__ == "__main__":
    unittest.main()
