"""Stream-throughput floor (``agent.stream_min_tps``).

A provider that accepts the request and then stalls before the first token (or
trickles tokens far below the configured floor) otherwise sits out the 180-300s
stale-stream detector before any fallback is tried. With a floor configured and
a fallback provider still pending, the streaming monitor cuts such an attempt
early and the classifier hands the turn to the next provider:

- no output token within ``agent.stream_min_tps_grace_seconds`` of dispatch, or
- output rate (estimated tokens / seconds since the first token) below
  ``agent.stream_min_tps`` once that grace window of streaming has elapsed.

Visible answer text already delivered is never cut — falling back after the
user saw part of the answer would duplicate it, so that case stays with the
partial-delivery machinery. ``agent.stream_min_tps: 0`` (default) disables the
gate.
"""

from __future__ import annotations

import contextlib
import logging
import math
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_GRACE_SECONDS = 15.0


@dataclass(frozen=True)
class SpeedGate:
    """Resolved ``agent.stream_min_tps`` floor and its grace window."""

    min_tps: float
    grace_seconds: float


class SlowStreamError(TimeoutError):
    """A streaming attempt cut by ``agent.stream_min_tps`` before any visible answer text.

    ``rate`` is the measured output rate (0.0 when no first token arrived);
    ``elapsed`` is the window it was measured over (seconds since dispatch for a
    missing first token, seconds since the first token otherwise)."""

    def __init__(self, rate: float, floor: float, elapsed: float):
        self.rate = rate
        self.floor = floor
        self.elapsed = elapsed
        super().__init__(
            f"Provider stream too slow: {rate:.1f} tok/s over {elapsed:.0f}s is below the "
            f"{floor:g} tok/s floor (agent.stream_min_tps)"
        )


def resolve_speed_gate() -> SpeedGate | None:
    """The configured floor, or ``None`` when ``agent.stream_min_tps`` is unset/<= 0/invalid."""
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
    except Exception:  # unreadable config = the documented default (off)
        logger.debug("stream_min_tps: config unreadable, gate off", exc_info=True)
        return None
    agent_cfg = cfg.get("agent") if isinstance(cfg, dict) else None
    if not isinstance(agent_cfg, dict):
        return None
    min_tps = _positive_float(agent_cfg.get("stream_min_tps"))
    if min_tps is None:
        return None
    grace = _positive_float(agent_cfg.get("stream_min_tps_grace_seconds"))
    return SpeedGate(min_tps=min_tps, grace_seconds=grace if grace is not None else DEFAULT_GRACE_SECONDS)


def _positive_float(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) and value > 0 else None


def _chunk_texts(chunk: object) -> list[str]:
    """Output text carried by one SSE chunk/event, across the chat_completions and
    anthropic_messages wire shapes the streaming call consumes."""
    texts: list[str] = []

    def add(obj: object, *attrs: str) -> None:
        for attr in attrs:
            value = getattr(obj, attr, None)
            if isinstance(value, str) and value:
                texts.append(value)

    choices = getattr(chunk, "choices", None)
    if choices:
        delta = getattr(choices[0], "delta", None)
        if delta is not None:
            add(delta, "content", "reasoning_content", "reasoning")
            for tool_call in getattr(delta, "tool_calls", None) or ():
                fn = getattr(tool_call, "function", None)
                if fn is not None:
                    add(fn, "arguments", "name")
    else:
        delta = getattr(chunk, "delta", None)
        if delta is not None:
            add(delta, "text", "thinking", "partial_json")
        else:
            add(chunk, "content", "text")
    return texts


def estimate_chunk_bytes(chunk: object) -> int:
    """Cheap per-chunk size estimate for the stream diagnostic counters: delta
    string lengths plus a framing floor (~3x cheaper than ``len(repr(chunk))``
    in the agent's hottest loop). Unknown shapes just keep the floor."""
    size = 40  # SSE/JSON framing floor per chunk

    def add(obj: object, *attrs: str) -> None:
        nonlocal size
        for attr in attrs:
            value = getattr(obj, attr, None)
            if isinstance(value, str):
                size += len(value)

    with contextlib.suppress(Exception):
        choices = getattr(chunk, "choices", None)
        if choices:
            delta = getattr(choices[0], "delta", None)
            if delta is not None:
                add(delta, "content", "reasoning_content", "reasoning")
                for tool_call in getattr(delta, "tool_calls", None) or ():
                    fn = getattr(tool_call, "function", None)
                    if fn is not None:
                        add(fn, "arguments", "name")
        else:
            add(getattr(chunk, "delta", None), "text", "partial_json")
    return size


def estimate_output_tokens(chunk: object) -> int:
    """Rough output-token count of one stream chunk (reasoning, content and tool args)."""
    try:
        from agent.model_metadata import estimate_tokens_rough

        return sum(estimate_tokens_rough(text) for text in _chunk_texts(chunk))
    except Exception:
        logger.debug("stream_min_tps: chunk token estimate failed", exc_info=True)
        return 0


def evaluate_speed_gate(
    gate: SpeedGate,
    *,
    started_at: float,
    first_token_at: float | None,
    out_tokens: int,
    now: float,
) -> tuple[float, float] | None:
    """``(rate, window_seconds)`` when the attempt is below the floor, else ``None``.

    Before the first token the whole time since dispatch is the window (a silent
    prefill past ``grace_seconds`` is 0 tok/s); after it, the rate is measured
    from the first token and only judged once ``grace_seconds`` have elapsed."""
    if first_token_at is None:
        elapsed = now - started_at
        return (0.0, elapsed) if elapsed >= gate.grace_seconds else None
    window = now - first_token_at
    if window < gate.grace_seconds:
        return None
    rate = out_tokens / window
    return (rate, window) if rate < gate.min_tps else None


__all__ = [
    "DEFAULT_GRACE_SECONDS",
    "SlowStreamError",
    "SpeedGate",
    "estimate_chunk_bytes",
    "estimate_output_tokens",
    "evaluate_speed_gate",
    "resolve_speed_gate",
]
