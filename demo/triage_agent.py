#!/usr/bin/env python3
"""Faultscope triage demo: an AI SOC agent that ranks alerts by business risk.

The agent takes a queue of alerts, asks Faultscope (over MCP, read-only) for
the business context of each alert's entity, and re-ranks the queue. It prints
the queue as a severity-only agent would order it, then as it orders it with
Faultscope context, and explains every decision.

Two modes:
  --snapshot PATH   Replay recorded Faultscope responses (default; no network).
  --live            Call a Faultscope MCP server. Set FAULTSCOPE_MCP_URL and,
                    if the server needs one, FAULTSCOPE_TOKEN.

The scoring rubric is deliberately simple and printed in full, so a partner
can see exactly why an alert moved. It is a demo rubric, not a calibrated
model: Faultscope supplies the facts, the rubric only weighs them.

Standard library only. Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SNAPSHOT = HERE / "fixtures" / "northwind_snapshot.json"
DEFAULT_ALERTS = HERE / "alerts.json"

# ---------------------------------------------------------------------------
# Faultscope access
# ---------------------------------------------------------------------------


class FaultscopeError(RuntimeError):
    pass


class SnapshotFaultscope:
    """Answers tool calls from a recorded snapshot of real responses."""

    mode = "snapshot"

    def __init__(self, path: Path):
        self.path = path
        self.doc = json.loads(path.read_text(encoding="utf-8"))
        self.tools = self.doc["tools"]
        self.retrieved_at = self.doc.get("retrieved_at")

    def call(self, tool: str, args: dict | None = None) -> dict:
        args = args or {}
        if tool not in self.tools:
            raise FaultscopeError(f"snapshot has no response for {tool}")
        if tool == "get_entity_blast":
            resp = self.tools[tool].get(args.get("entity_id"))
            if resp is None:
                # Not recorded: report unknown rather than inventing "no blast".
                return {"computed_at": None, "data": None}
            return resp
        return self.tools[tool]


class McpFaultscope:
    """Minimal MCP client over streamable HTTP (JSON-RPC 2.0)."""

    mode = "live"

    def __init__(self, url: str, token: str | None = None, timeout: float = 30.0):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.session_id: str | None = None
        self._next_id = 0
        self.retrieved_at = None
        self._initialize()

    def _post(self, payload: dict, expect_reply: bool = True):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                if not expect_reply:
                    return None
                body = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise FaultscopeError(f"HTTP {exc.code} from Faultscope: {detail}") from exc
        except urllib.error.URLError as exc:
            raise FaultscopeError(f"cannot reach Faultscope at {self.url}: {exc.reason}") from exc

        if "text/event-stream" in ctype:
            for line in body.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == payload.get("id"):
                        return msg
            raise FaultscopeError("no reply in the event stream")
        return json.loads(body)

    def _rpc(self, method: str, params: dict) -> dict:
        self._next_id += 1
        msg = self._post({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        if "error" in msg:
            raise FaultscopeError(f"{method}: {msg['error'].get('message', msg['error'])}")
        return msg["result"]

    def _initialize(self):
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "faultscope-triage-demo", "version": "0.1"},
            },
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)

    def call(self, tool: str, args: dict | None = None) -> dict:
        result = self._rpc("tools/call", {"name": tool, "arguments": args or {}})
        if result.get("structuredContent") is not None:
            payload = result["structuredContent"]
        else:
            texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
            text = "".join(texts)
            if result.get("isError"):
                raise FaultscopeError(f"{tool}: {text[:300]}")
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                raise FaultscopeError(f"{tool} returned non-JSON text: {text[:200]}") from exc
        if result.get("isError"):
            raise FaultscopeError(f"{tool}: {payload}")
        self.retrieved_at = payload.get("retrieved_at", self.retrieved_at)
        return payload


# ---------------------------------------------------------------------------
# Triage
# ---------------------------------------------------------------------------

SEVERITY_POINTS = {"critical": 40, "high": 30, "medium": 15, "low": 5}
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
INCIDENT_WINDOW_DAYS = 180

RUBRIC = [
    ("Alert severity", "critical 40 · high 30 · medium 15 · low 5"),
    ("Business exposure", "up to 25, scaled to the zone with the most $ exposure"),
    ("Zone pressure", "up to 15, TPS as a share of the zone's rupture point"),
    ("Incident history", f"5 per high or critical incident in the zone, last {INCIDENT_WINDOW_DAYS} days, up to 20"),
    ("Blast radius", "2 per dependent entity, up to 10"),
]


@dataclass
class Triage:
    alert: dict
    entity: dict | None = None
    zone: dict | None = None
    owner: str = "unassigned"
    owner_source: str = ""
    incidents: list = field(default_factory=list)
    serious_incidents: int = 0
    blast_count: int | None = None
    points: dict = field(default_factory=dict)
    caveats: list = field(default_factory=list)

    @property
    def score(self) -> float:
        return round(sum(self.points.values()), 1)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def resolve_entity(entities: list, ref: str) -> dict | None:
    """Exact id first; then a label match, preferring an entity with an owner."""
    for ent in entities:
        if ent["entity_id"] == ref:
            return ent
    matches = [e for e in entities if e.get("label") == ref]
    matches.sort(key=lambda e: (not e.get("owner"), e["entity_id"]))
    return matches[0] if matches else None


def triage_queue(fs, alerts: list, now: datetime) -> tuple[list, dict]:
    zones_resp = fs.call("list_zones")
    entities = fs.call("list_entities", {"limit": 1000})["data"]
    incidents = fs.call("list_incidents")["data"]
    owners = fs.call("list_zone_owners")["data"].get("owners", [])

    zones = {z["id"]: z for z in zones_resp["data"]}
    max_exposure = max((z.get("exposure_usd") or 0) for z in zones.values()) or 1
    zone_owner = {o.get("zone_id"): o.get("name") or o.get("owner") for o in owners}
    since = now - timedelta(days=INCIDENT_WINDOW_DAYS)

    results = []
    for alert in alerts:
        t = Triage(alert=alert)
        sev = alert.get("severity", "low").lower()
        t.points["Alert severity"] = SEVERITY_POINTS.get(sev, 5)

        t.entity = resolve_entity(entities, alert["entity"])
        if t.entity is None:
            t.caveats.append(f"Faultscope does not know the entity '{alert['entity']}', so no business context was added.")
            results.append(t)
            continue

        t.zone = zones.get(t.entity.get("zone_id"))
        if t.zone is None:
            t.caveats.append(f"Entity {t.entity['entity_id']} has no zone in Faultscope, so no business context was added.")
            results.append(t)
            continue

        z = t.zone
        exposure = z.get("exposure_usd") or 0
        t.points["Business exposure"] = round(25 * exposure / max_exposure, 1)
        rupture = z.get("rupture_tps") or 70
        t.points["Zone pressure"] = round(15 * min(z.get("tps") or 0, rupture) / rupture, 1)

        t.incidents = [
            i for i in incidents
            if i.get("zone_id") == z["id"] and (_parse_time(i.get("detected_at")) or now) >= since
        ]
        t.serious_incidents = sum(1 for i in t.incidents if i.get("severity") in ("high", "critical"))
        t.points["Incident history"] = min(20, 5 * t.serious_incidents)

        blast = fs.call("get_entity_blast", {"entity_id": t.entity["entity_id"]}).get("data")
        if blast is None:
            t.blast_count = None
            t.points["Blast radius"] = 0
            t.caveats.append("Blast radius not available for this entity.")
        else:
            t.blast_count = blast.get("blast_count", len(blast.get("blast", [])))
            t.points["Blast radius"] = min(10, 2 * t.blast_count)
            if t.blast_count == 0:
                t.caveats.append("Faultscope knows no dependencies for this entity, so blast radius adds nothing.")

        if zone_owner.get(z["id"]):
            t.owner, t.owner_source = zone_owner[z["id"]], "zone owner"
        elif t.entity.get("owner"):
            t.owner, t.owner_source = t.entity["owner"], "service owner (no zone owner assigned)"
        else:
            t.owner, t.owner_source = "unassigned", "no zone or service owner on record"

        stopped = [s["source_id"] for s in z.get("inputs", {}).get("sources", []) if not s.get("delivering")]
        if stopped:
            t.caveats.append(f"Zone inputs partly stopped ({', '.join(stopped)} not delivering); the score may lag.")
        if any(s["source_id"] == "simulated_value_seed" for s in z.get("inputs", {}).get("sources", [])):
            t.caveats.append("Some of this zone's inputs are simulated (demo tenant).")
        results.append(t)

    meta = {"computed_at": zones_resp.get("computed_at"), "retrieved_at": getattr(fs, "retrieved_at", None)}
    return results, meta


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def money(v) -> str:
    if v is None:
        return "n/a"
    return f"${v/1000:,.0f}K" if v >= 1000 else f"${v:,.0f}"


def decision(t: Triage, rank: int) -> str:
    if t.zone is None:
        return "Handle by severity (no business context)"
    if rank == 1:
        return f"ESCALATE NOW → {t.owner}"
    if t.score >= 60:
        return f"Work next → {t.owner}"
    return f"Queue → {t.owner}"


def render(results: list, meta: dict, mode: str, out=sys.stdout):
    w = out.write
    line = "─" * 78
    w(f"\nFaultscope triage demo · mode: {mode}\n")
    if meta.get("computed_at"):
        w(f"Zone scores as of {meta['computed_at']} (Faultscope recomputes every 4 hours)\n")
    if meta.get("retrieved_at"):
        w(f"Retrieved {meta['retrieved_at']}\n")

    by_severity = sorted(results, key=lambda t: (SEVERITY_ORDER.get(t.alert.get("severity", "low"), 9), t.alert["received_at"]))
    w(f"\n{line}\n1. WITHOUT FAULTSCOPE: severity, then arrival time\n{line}\n")
    for i, t in enumerate(by_severity, 1):
        a = t.alert
        w(f"  {i}. {a['id']}  {a['severity']:<8} {a['received_at'][11:16]}  {a['title']}\n")

    ranked = sorted(results, key=lambda t: (-t.score, t.alert["received_at"]))
    w(f"\n{line}\n2. WITH FAULTSCOPE: business risk score (rubric below)\n{line}\n")
    for i, t in enumerate(ranked, 1):
        a = t.alert
        moved = by_severity.index(t) + 1
        arrow = "" if moved == i else (f"  (was {moved}, ▲{moved - i})" if moved > i else f"  (was {moved}, ▼{i - moved})")
        w(f"  {i}. {a['id']}  score {t.score:>5}  {decision(t, i)}{arrow}\n")

    w(f"\n{line}\n3. WHY: what the agent learned from Faultscope\n{line}\n")
    for i, t in enumerate(ranked, 1):
        a = t.alert
        w(f"\n  {i}. {a['id']} · {a['title']}\n")
        if t.zone is None:
            for c in t.caveats:
                w(f"     ! {c}\n")
            continue
        z = t.zone
        w(f"     Entity   {t.entity['entity_id']} → zone {z['label']} ({z['id']})\n")
        w(f"     Exposure {money(z.get('exposure_usd'))} (range {money(z.get('exposure_lower_usd'))}–{money(z.get('exposure_upper_usd'))})\n")
        w(f"     Pressure {z.get('tps')}/100 (95% CI {z.get('tps_ci_lower')}–{z.get('tps_ci_upper')}), led by {str(z.get('top_driver','')).replace('force_','')}\n")
        sev_counts = {}
        for inc in t.incidents:
            sev_counts[inc["severity"]] = sev_counts.get(inc["severity"], 0) + 1
        hist = ", ".join(f"{n} {s}" for s, n in sorted(sev_counts.items(), key=lambda kv: SEVERITY_ORDER.get(kv[0], 9))) or "none"
        n = len(t.incidents)
        w(f"     History  {n} incident{'s' if n != 1 else ''} in {INCIDENT_WINDOW_DAYS} days ({hist})\n")
        w(f"     Blast    {'unknown' if t.blast_count is None else t.blast_count} dependent entities\n")
        w(f"     Owner    {t.owner} — {t.owner_source}\n")
        parts = " + ".join(f"{k.lower()} {v:g}" for k, v in t.points.items())
        w(f"     Score    {parts} = {t.score}\n")
        for c in t.caveats:
            w(f"     ! {c}\n")

    w(f"\n{line}\nRUBRIC (demo weights, not a calibrated model)\n{line}\n")
    for name, rule in RUBRIC:
        w(f"  {name:<18} {rule}\n")
    w("\nFaultscope was called read-only. No score, signal or route was changed.\n\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    src = p.add_mutually_exclusive_group()
    src.add_argument("--snapshot", type=Path, default=None, help="recorded Faultscope responses (default: Northwind snapshot)")
    src.add_argument("--live", action="store_true", help="call the Faultscope MCP server in FAULTSCOPE_MCP_URL")
    p.add_argument("--alerts", type=Path, default=DEFAULT_ALERTS, help="alert queue as JSON (default: alerts.json)")
    p.add_argument("--json", action="store_true", help="print the triage result as JSON instead of text")
    args = p.parse_args(argv)

    try:
        if args.live:
            url = os.environ.get("FAULTSCOPE_MCP_URL")
            if not url:
                p.error("--live needs FAULTSCOPE_MCP_URL (and FAULTSCOPE_TOKEN if the server requires one)")
            fs = McpFaultscope(url, os.environ.get("FAULTSCOPE_TOKEN"))
        else:
            fs = SnapshotFaultscope(args.snapshot or DEFAULT_SNAPSHOT)

        alerts = json.loads(args.alerts.read_text(encoding="utf-8"))
        # Snapshot replays are judged against the snapshot's own date, so the
        # 180-day incident window gives the same answer whenever it is run.
        now = _parse_time(getattr(fs, "retrieved_at", None)) if fs.mode == "snapshot" else None
        results, meta = triage_queue(fs, alerts, now or datetime.now(timezone.utc))
    except FaultscopeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        ranked = sorted(results, key=lambda t: (-t.score, t.alert["received_at"]))
        print(json.dumps({
            "mode": fs.mode, **meta,
            "queue": [{
                "rank": i, "alert_id": t.alert["id"], "score": t.score, "decision": decision(t, i),
                "zone": t.zone and t.zone["id"], "owner": t.owner, "points": t.points, "caveats": t.caveats,
            } for i, t in enumerate(ranked, 1)],
        }, indent=2))
    else:
        render(results, meta, fs.mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
