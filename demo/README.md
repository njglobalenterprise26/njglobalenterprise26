# Faultscope triage demo

A small script that plays an AI SOC agent. It takes a queue of alerts, asks
Faultscope for the business context of each alert's entity, and re-ranks the
queue by business risk. It is the live version of slide 4 in the partner pitch
deck ("The same alert, triaged twice").

```
python3 triage_agent.py
```

No install is needed: it uses only Python's standard library (3.9+).

`triage_agent.py` is rule-based: a fixed, published scoring rubric stands in
for the agent. `llm_agent.py` is the real AI agent: a language model decides
which Faultscope tools to call and ranks the queue itself. See
[The AI agent](#the-ai-agent-llm_agentpy).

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

## The AI agent (`llm_agent.py`)

One agent loop, a swappable model. The model gets the alert queue and five
read-only Faultscope tools (`list_entities`, `list_zones`, `list_incidents`,
`get_entity_blast`, `list_zone_owners`), decides what to look up, and returns a
ranked queue with a reason and an owner for each alert. The output shows:

1. the queue without Faultscope (severity, then arrival time);
2. every tool call the model made;
3. the model's triage;
4. a cross-check against the rule-based baseline, which runs on the same data.

**A local open model** (default: any OpenAI-compatible API, standard library
only). With [Ollama](https://ollama.com) and a model that supports tool calling:

```
ollama pull qwen2.5:14b
python3 llm_agent.py --model qwen2.5:14b
```

The same flag set covers vLLM, llama.cpp's server, LM Studio and hosted
providers with an OpenAI-compatible API: pass `--base-url` (or
`FAULTSCOPE_LLM_BASE_URL`) and, if the API needs a key, set
`FAULTSCOPE_LLM_API_KEY` in your environment. Requests ask for temperature 0
so runs repeat; an API that rejects that setting will say so in the error.

**Claude**, through the official Anthropic SDK:

```
pip install -r requirements-claude.txt
ant auth login        # or set ANTHROPIC_API_KEY
python3 llm_agent.py --provider anthropic
```

It defaults to `claude-opus-5-5`; `--model` picks another. For the models
that support it, server-side fallback is on: if the model declines a request
on policy grounds, the API retries it on a fallback model and the output says so.

**Guardrails, whichever model runs:**

- Only the five read-only tools are offered; any other tool name is refused
  and logged.
- At most 12 tool calls per run (`--max-tool-calls`).
- Tool results are passed to the model as data, and the system prompt tells
  it not to follow instructions found in them.
- The answer must be JSON in a fixed shape: every alert once, ranks 1 to n,
  at most one escalation. If the model fails, can't be reached or answers in
  the wrong shape, the script says why, shows the baseline instead and exits 1.

`--live` and `--json` work as for `triage_agent.py`.

**What has been tested:** both backends against local stub servers that play
a scripted model (tool calls, then an answer; a refusal; a wrong-shaped
answer; an unreachable server). Neither has yet been run against a real
model, so the quality of a real model's ranking and reasons is still to be
seen. Try it with the model you plan to demo before the meeting.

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

`test_llm_agent.py` covers the AI agent: answer validation, the tool allowlist
and budget, and both backends against stub servers. The Claude backend's tests
are skipped unless the Anthropic SDK is installed.
