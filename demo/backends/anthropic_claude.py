"""Backend for Claude, using the official Anthropic SDK (pip install -r requirements-claude.txt).

Credentials: the SDK finds them itself - ANTHROPIC_API_KEY, or a profile from
`ant auth login`. Nothing is read or stored by this demo.

A manual tool loop is used (not the SDK's tool runner) so the demo can cap the
number of tool calls and log every call, the same as the other backend.
"""
from __future__ import annotations

from . import Reply

# Models that take the server-side refusal fallback: on a policy decline the API
# re-runs the request on a fallback model inside the same call.
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
                    "claude-fable-5-2", "claude-fable-5-1"}


class ClaudeBackend:
    def __init__(self, model: str = "claude-opus-5-5", base_url: str | None = None):
        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError("the Claude backend needs the Anthropic SDK: "
                               "pip install -r demo/requirements-claude.txt") from exc
        self.model = model
        self.client = anthropic.Anthropic(base_url=base_url) if base_url else anthropic.Anthropic()

    def describe(self) -> str:
        return f"{self.model} (Anthropic API)"

    def _create(self, **kw):
        try:
            return self._send(**kw)
        except TypeError as exc:
            if "authentication" in str(exc):
                raise RuntimeError("no Claude credentials found: run `ant auth login`, "
                                   "or set ANTHROPIC_API_KEY") from exc
            raise

    def _send(self, **kw):
        if self.model in _FALLBACK_MODELS:
            return self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
        return self.client.messages.create(**kw)

    def run(self, system: str, user: str, tools: list, execute) -> Reply:
        spec = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                for t in tools]
        messages = [{"role": "user", "content": user}]
        notes = []
        for _ in range(execute.max_calls + 4):
            resp = self._create(model=self.model, max_tokens=16000, system=system, tools=spec, messages=messages)
            if any(getattr(e, "type", None) == "fallback_message" for e in (getattr(resp.usage, "iterations", None) or [])):
                notes.append(f"Answer served by fallback model {resp.model} after a policy decline.")
            if resp.stop_reason == "refusal":
                details = getattr(resp, "stop_details", None)
                category = getattr(details, "category", None) if details else None
                raise RuntimeError(f"the model declined the request (category: {category or 'unknown'})")
            if resp.stop_reason == "max_tokens":
                raise RuntimeError("the model's answer was cut off at max_tokens")
            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not tool_uses:
                text = "".join(b.text for b in resp.content if b.type == "text")
                return Reply(text=text, notes=notes)
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for tu in tool_uses:
                text, is_error = execute(tu.name, tu.input if isinstance(tu.input, dict) else {})
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": text, "is_error": is_error})
            # All results for one turn go back in a single user message.
            messages.append({"role": "user", "content": results})
        return Reply(text="", notes=notes + ["The model kept calling tools and never gave a final answer."])
