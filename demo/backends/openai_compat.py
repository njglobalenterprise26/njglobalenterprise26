"""Backend for any OpenAI-compatible /chat/completions API, standard library only.

Covers local open models (Ollama, vLLM, llama.cpp server, LM Studio) and the
many hosted providers that expose the same API shape. The model must support
tool (function) calling.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import Reply


class OpenAICompatBackend:
    def __init__(self, base_url: str, model: str, api_key: str | None = None, timeout: float = 180.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def describe(self) -> str:
        return f"{self.model} (OpenAI-compatible API at {self.base_url})"

    def _post(self, body: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(f"{self.base_url}/chat/completions", data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"model API returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"cannot reach the model API at {self.base_url}: {exc.reason}") from exc

    def run(self, system: str, user: str, tools: list, execute) -> Reply:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        spec = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in tools]
        # Each turn either calls tools or answers; the executor's own budget bounds tool calls,
        # and this bounds turns in case a model keeps calling after the budget is spent.
        for _ in range(execute.max_calls + 4):
            data = self._post({"model": self.model, "messages": messages, "tools": spec,
                               "tool_choice": "auto", "temperature": 0})
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            calls = msg.get("tool_calls") or []
            if not calls:
                return Reply(text=msg.get("content") or "")
            messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
            for call in calls:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                text, _is_error = execute(fn.get("name", ""), args)
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": text})
        return Reply(text="", notes=["The model kept calling tools and never gave a final answer."])
