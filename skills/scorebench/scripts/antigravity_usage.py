"""Count Antigravity CLI (agy) model usage from its headless stream-json output.

``agy -p ... --output-format stream-json`` prints one ``step_update`` event per
step; a finished (``DONE``) step that called a model carries that step's
``usage``. Input tokens exclude cache reads, output tokens include thinking, and
``total_tokens`` is input plus output. Step indices are per conversation and
continue across ``--conversation`` resumes, so (conversation, step) identifies
one model call even when a resumed process appends to the same file.

Subagents run in their own conversations. Their steps are counted from the
stream when it carries them; otherwise from the child's own transcript under
``~/.gemini/antigravity-cli/brain``. Each ``result`` event reports the session's
cumulative usage, so every counter is also at least the largest result seen:
usage is never undercounted, and a result that already includes subagents is
not added twice.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

COUNTERS = ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")
DEFAULT_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"


@dataclass(frozen=True)
class AntigravityUsage:
    input_tokens: int
    cache_read_tokens: int
    output_tokens: int
    thinking_tokens: int
    conversation_id: str | None
    models: tuple[str, ...]


def _events(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                # A process killed mid-write can leave a partial last line.
                continue
            if isinstance(event, dict):
                yield event


def _count(value: Any, name: str, where: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"invalid Antigravity {name} in {where}")
    return value


def _step_usage(usage: Any, where: str, *, thinking_required: bool) -> dict[str, int]:
    if not isinstance(usage, dict):
        raise ValueError(f"Antigravity usage is not an object in {where}")
    counts = {name: _count(usage.get(name), name, where)
              for name in ("input_tokens", "cache_read_tokens", "output_tokens")}
    thinking = usage.get("thinking_tokens")
    if thinking is None and not thinking_required:
        thinking = 0
    counts["thinking_tokens"] = _count(thinking, "thinking_tokens", where)
    if counts["thinking_tokens"] > counts["output_tokens"]:
        raise ValueError(f"Antigravity thinking_tokens exceed output_tokens in {where}")
    return counts


def _transcript_steps(path: Path) -> dict[int, dict[str, int]]:
    """Model calls in a conversation transcript (PLANNER_RESPONSE steps carry usage)."""
    steps: dict[int, dict[str, int]] = {}
    for event in _events(path):
        if "input_tokens" not in event:
            continue
        index = event.get("step_index")
        if type(index) is not int:
            raise ValueError(f"Antigravity transcript usage without a step index in {path}")
        steps[index] = _step_usage(event, str(path), thinking_required=False)
    return steps


def stream_usage(path: Path, *, brain_root: Path | None = None) -> AntigravityUsage:
    steps: dict[tuple[str, int], dict[str, int]] = {}
    conversations: list[str] = []
    children: list[str] = []
    models: list[str] = []
    result_max = dict.fromkeys(COUNTERS, 0)
    for event in _events(path):
        kind = event.get("event")
        if kind == "init":
            conversation = event.get("conversation_id")
            init = event.get("init") if isinstance(event.get("init"), dict) else {}
            if isinstance(conversation, str) and conversation and conversation not in conversations:
                conversations.append(conversation)
            if isinstance(init.get("model"), str) and init["model"] not in models:
                models.append(init["model"])
            continue
        if kind == "result":
            result = event.get("result")
            if isinstance(result, dict) and result.get("usage") is not None:
                counts = _step_usage(result["usage"], f"a result event in {path}", thinking_required=False)
                for name in COUNTERS:
                    result_max[name] = max(result_max[name], counts[name])
            continue
        if kind != "step_update":
            continue
        update = event.get("step_update")
        if not isinstance(update, dict):
            continue
        info = update.get("subagent_info")
        for child in (info.get("subagents") if isinstance(info, dict) else None) or []:
            child_id = child.get("conversation_id") if isinstance(child, dict) else None
            if isinstance(child_id, str) and child_id and child_id not in children:
                children.append(child_id)
        if update.get("state") != "DONE" or update.get("usage") is None:
            continue
        conversation = update.get("conversation_id")
        index = update.get("step_index")
        if not isinstance(conversation, str) or not conversation or type(index) is not int:
            raise ValueError(f"Antigravity step usage without a conversation and step index in {path}")
        counts = _step_usage(update["usage"], f"step {index} of {path}", thinking_required=False)
        previous = steps.get((conversation, index))
        if previous is not None and previous != counts:
            raise ValueError(f"conflicting Antigravity usage for step {index} in {path}")
        steps[(conversation, index)] = counts
    if len(conversations) > 1:
        raise ValueError(f"multiple Antigravity conversations in {path}; use one stream per run")
    streamed = {conversation for conversation, _ in steps}
    root = brain_root or DEFAULT_BRAIN_ROOT
    for child in children:
        if child in streamed:
            continue
        transcript = root / child / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript.is_file():
            raise ValueError(f"Antigravity subagent {child} has no transcript at {transcript}")
        for index, counts in _transcript_steps(transcript).items():
            steps[(child, index)] = counts
    totals = {name: sum(step[name] for step in steps.values()) for name in COUNTERS}
    for name in COUNTERS:
        totals[name] = max(totals[name], result_max[name])
    if totals["thinking_tokens"] > totals["output_tokens"]:
        raise ValueError(f"Antigravity thinking tokens exceed output tokens in {path}")
    return AntigravityUsage(conversation_id=conversations[0] if conversations else None,
                            models=tuple(models), **totals)
