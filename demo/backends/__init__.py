"""Model backends for llm_agent.py. Each one runs the tool-calling loop for one kind of model API."""
from dataclasses import dataclass, field


@dataclass
class Reply:
    text: str
    notes: list = field(default_factory=list)
