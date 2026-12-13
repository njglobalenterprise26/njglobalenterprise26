# Faultscope triage demo

A small script that plays an AI SOC agent. It takes a queue of alerts, asks
Faultscope for the business context of each alert's entity, and re-ranks the
queue by business risk. It is the live version of slide 4 in the partner pitch
deck ("The same alert, triaged twice").

```
python3 triage_agent.py
```

No install is needed: it uses only Python's standard library (3.9+).

## What it shows

Three alerts arrive with the **same severity (high)**. A severity-only agent
works them in arrival order. With Faultscope context the agent escalates the
payments alert first and routes it to its owner, even though it arrived last:

```
1. WITHOUT FAULTSCOPE: severity, then arrival time
  1. ALR-1041  high  08:58  Unusual token use ... internal-tools
  2. ALR-1042  high  09:03  Burst of failed admin logins ... identity
  3. ALR-1043  high  09:07  Unusual token use ... payments-api

2. WITH FAULTSCOPE: business risk score
  1. ALR-1043  score  77.6  ESCALATE NOW → Payments Platform  (was 3, ▲2)
  2. ALR-1042  score  52.7  Queue → Identity & Access
  3. ALR-1041  score  40.2  Queue → Developer Experience  (was 1, ▼2)
```

Section 3 of the output explains each decision: zone, $ exposure and range,
pressure with its confidence interval, incident history, blast radius, owner,
and the score's arithmetic. Every caveat Faultscope's data carries is printed
too: stopped inputs, simulated inputs, a missing zone owner, unknown blast.

## Recorded clip

For a meeting with no laptop or network, play `media/triage-demo.mp4`
(25 seconds). `media/triage-demo-ranked.png` is a still of the re-ranked
queue for a slide or an email. Both show the real output of the snapshot run.

![The re-ranked queue](media/triage-demo-ranked.png)

To regenerate them after refreshing the snapshot (also writes a GIF, which is
kept out of git for size): `python3 demo/media/record.py`. It needs Pillow,
ffmpeg and the JetBrains Mono font.

## How it works

The agent calls five read-only Faultscope MCP tools:

| Tool | Used for |
|---|---|
| `list_entities` | Find the alert's entity and its zone |
| `list_zones` | Zone pressure (TPS), confidence interval, $ exposure, input health |
| `list_incidents` | Incident history in the zone (last 180 days) |
| `get_entity_blast` | How many entities depend on this one |
| `list_zone_owners` | Who is accountable; falls back to the service owner, and says so |

It then weighs those facts with a deliberately simple rubric, printed in full
at the end of every run:

| Factor | Points |
|---|---|
| Alert severity | critical 40 · high 30 · medium 15 · low 5 |
| Business exposure | up to 25, scaled to the zone with the most $ exposure |
| Zone pressure | up to 15, TPS as a share of the zone's rupture point |
| Incident history | 5 per high or critical incident in the zone, last 180 days, up to 20 |
| Blast radius | 2 per dependent entity, up to 10 |

The rubric is a demo weighting, not a calibrated model. Faultscope supplies the
facts; a partner would replace the rubric with their own agent's reasoning.

## Modes

**Snapshot (default).** Replays `fixtures/northwind_snapshot.json`, a trimmed
copy of real Faultscope responses for the Northwind demo tenant, retrieved
2026-12-13. It runs offline, gives the same answer every time, and is the safe
choice in a meeting.

**Live.** Calls a Faultscope MCP server over streamable HTTP:

```
export FAULTSCOPE_MCP_URL=https://<your-faultscope-host>/mcp
export FAULTSCOPE_TOKEN=...        # only if the server requires one
python3 triage_agent.py --live
```

Keep the token in your environment or a secrets manager, never in this repo.

**Other options.** `--alerts my_alerts.json` triages your own queue (same shape
as `alerts.json`). `--json` prints the ranked queue as JSON for another tool.

## Caveats to say out loud in a demo

- **Northwind is a demo tenant.** Some of its inputs are seeded or simulated,
  and GitHub and Snyk have stopped delivering. The script prints both.
- **The alerts are samples** written for the demo. They are not from a real
  SOC queue.
- **No zone has an owner** in Northwind, so routing uses the service owner.
- **Blast radius is zero** for these entities because Faultscope has no
  dependencies on record for them, not because the blast is known to be small.
- **Scores move.** Faultscope recomputes every 4 hours; the snapshot shows
  Payments pressure at 11.97/100, higher than when the deck was written.
  Exposure and incident history, which drive this ranking, were unchanged.

## Tests

```
NO_PROXY=127.0.0.1 python3 -m unittest -v
```

The tests cover the ranking, owner fallback, unknown entities, missing blast
data and input caveats, and run the live MCP client against a local stub
server in both JSON and event-stream modes. `NO_PROXY` keeps the stub's local
traffic away from any HTTP proxy.
