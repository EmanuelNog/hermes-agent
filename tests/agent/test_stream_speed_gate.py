"""``agent.stream_min_tps``: a stream slower than the configured floor (or silent past the grace
window before its first token) is aborted so the next provider in the fallback chain takes over,
instead of waiting out the 180-300s stale timeout on a stalled provider."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import run_agent
from agent.chat_completion_helpers import interruptible_streaming_api_call
from agent.error_classifier import ClassifiedError, FailoverReason, classify_api_error
from agent.stream_speed import SlowStreamError, resolve_speed_gate
from hermes_cli.config_defaults import DEFAULT_CONFIG


class _SpeedWire:
    """OpenAI-wire SSE server whose cadence the prompt names:

    - ``fast``: a chunk every 20 ms, finishes quickly.
    - ``stall``: headers now, 5 s of silence before the first chunk.
    - ``slow``: first chunk now, then one chunk every 250 ms (~4 tok/s) for 12 chunks.
    - ``slow_short``: first chunk now, 4 chunks at 250 ms (~3 s total).
    - ``text_then_pause``: one visible text chunk, 1.5 s pause, then finish.
    """

    def __init__(self, override: str | None = None):
        self.modes: list = []
        self.override = override
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def _send(self, payload):
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                mode = outer.override or (body.get("messages") or [{}])[-1].get("content")
                outer.modes.append(mode)
                if not self.path.endswith("/chat/completions"):
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                base = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m"}

                def chunk(text):
                    return {**base, "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}

                def reasoning_chunk(text):
                    return {**base, "choices": [{"index": 0, "delta": {"reasoning_content": text}, "finish_reason": None}]}

                fin = {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                try:
                    if mode == "stall":
                        time.sleep(5.0)  # health: allow HX013 -- the pre-first-token silence is the behaviour under test
                    if mode == "text_then_pause":
                        self._send(chunk("visible answer "))
                        time.sleep(1.5)  # health: allow HX013 -- the pause after visible text is the behaviour under test
                        self._send(fin)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                        return
                    if mode == "fast":
                        for _ in range(20):
                            self._send(chunk("x"))
                            time.sleep(0.02)  # health: allow HX013 -- the fast cadence is a control, not a delay to remove
                        self._send(fin)
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                        return
                    rounds = 4 if mode == "slow_short" else 12
                    for i in range(rounds):
                        if i:
                            time.sleep(0.25)  # health: allow HX013 -- the slow drip cadence is the behaviour under test
                        # "slow" drips reasoning tokens (no visible answer text yet, so the gate may cut);
                        # "slow_short" sends content, for the cases that must complete regardless.
                        self._send(reasoning_chunk("x") if mode == "slow" else chunk("x"))
                    self._send(fin)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def speed_wire():
    w = _SpeedWire()
    yield w
    w.server.shutdown()
    w.server.server_close()


@pytest.fixture
def fallback_speed_wire():
    w = _SpeedWire(override="fast")
    yield w
    w.server.shutdown()
    w.server.server_close()


def _set_floor(monkeypatch, tmp_path, min_tps, grace=None):
    """``agent.stream_min_tps`` (+ grace) in a temp HERMES_HOME config.yaml read by the real loader."""
    lines = ["agent:", f"  stream_min_tps: {min_tps}"]
    if grace is not None:
        lines.append(f"  stream_min_tps_grace_seconds: {grace}")
    (tmp_path / "config.yaml").write_text("\n".join(lines) + "\n")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))


def _agent(speed_wire, *, pending_fallback=True):
    agent = run_agent.AIAgent(
        api_key="test-key", base_url=speed_wire.base_url, model="m", provider="custom",
        platform="cli", quiet_mode=True, skip_context_files=True, skip_memory=True,
        enabled_toolsets=[], max_iterations=1,
    )
    if pending_fallback:
        agent._has_pending_fallback = lambda: True  # type: ignore[method-assign]
    return agent


def _call(agent, prompt):
    return interruptible_streaming_api_call(
        agent, {"model": "m", "messages": [{"role": "user", "content": prompt}]})


def test_slow_start_is_cut_after_grace_and_not_retried_on_the_same_provider(speed_wire, monkeypatch, tmp_path):
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = _agent(speed_wire)
    started = time.time()
    with pytest.raises(SlowStreamError, match="agent.stream_min_tps"):
        _call(agent, "stall")
    assert time.time() - started < 4.0
    # The next provider takes over: the slow attempt is not replayed on the same one.
    assert speed_wire.modes.count("stall") == 1, speed_wire.modes


def test_slow_steady_rate_is_cut(speed_wire, monkeypatch, tmp_path):
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = _agent(speed_wire)
    started = time.time()
    with pytest.raises(SlowStreamError, match="agent.stream_min_tps"):
        _call(agent, "slow")
    assert time.time() - started < 5.0
    assert speed_wire.modes.count("slow") == 1, speed_wire.modes


def test_fast_stream_is_left_alone(speed_wire, monkeypatch, tmp_path):
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = _agent(speed_wire)
    response = _call(agent, "fast")
    assert response.choices[0].message.content == "x" * 20


def test_gate_is_off_by_default(speed_wire):
    assert DEFAULT_CONFIG["agent"]["stream_min_tps"] == 0
    assert resolve_speed_gate() is None
    agent = _agent(speed_wire)
    response = _call(agent, "slow_short")
    assert response.choices[0].message.content == "xxxx"


def test_no_pending_fallback_means_no_cut(speed_wire, monkeypatch, tmp_path):
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = _agent(speed_wire, pending_fallback=False)
    response = _call(agent, "slow_short")
    assert response.choices[0].message.content == "xxxx"


def test_visible_text_already_delivered_is_never_cut(speed_wire, monkeypatch, tmp_path):
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = _agent(speed_wire)
    response = _call(agent, "text_then_pause")
    assert "visible answer" in (response.choices[0].message.content or "")


def test_config_resolves_floor_and_grace(monkeypatch, tmp_path):
    assert DEFAULT_CONFIG["agent"]["stream_min_tps_grace_seconds"] == 15
    _set_floor(monkeypatch, tmp_path, 40, grace=12)
    gate = resolve_speed_gate()
    assert gate is not None and gate.min_tps == 40 and gate.grace_seconds == 12
    _set_floor(monkeypatch, tmp_path, 40)  # grace omitted -> default
    assert resolve_speed_gate().grace_seconds == 15
    _set_floor(monkeypatch, tmp_path, 0)
    assert resolve_speed_gate() is None


def test_classifier_gives_slow_stream_an_immediate_fallback_verdict():
    err = SlowStreamError(rate=3.0, floor=40.0, elapsed=16.0)
    classified = classify_api_error(err, provider="opencode-go", model="m")
    assert classified.reason == FailoverReason.slow_stream
    assert classified.retryable is False
    assert classified.should_fallback is True


def test_slow_primary_turn_is_answered_by_the_fallback_provider(speed_wire, fallback_speed_wire, monkeypatch, tmp_path):
    """End-to-end through AIAgent: a stalled primary hands the turn to the configured fallback."""
    _set_floor(monkeypatch, tmp_path, 40, grace=1)
    agent = run_agent.AIAgent(
        api_key="test-key", base_url=speed_wire.base_url, model="m", provider="custom",
        fallback_model={"provider": "custom", "model": "fb", "base_url": fallback_speed_wire.base_url},
        platform="cli", quiet_mode=True, skip_context_files=True, skip_memory=True,
        enabled_toolsets=[], max_iterations=1,
    )
    assert "xxxx" in agent.chat("stall")
    assert speed_wire.modes.count("stall") == 1
    assert "fast" in fallback_speed_wire.modes


class _FakeAgent:
    log_prefix = ""
    verbose = False
    provider = "opencode-go"
    model = "m"
    base_url = "http://relay.example/v1"
    _fallback_chain = [object()]
    _fallback_index = 0
    _credential_pool = None

    def __init__(self):
        self.activated: list[object] = []

    def _has_pending_fallback(self):
        return True

    def _try_activate_fallback(self, **kwargs):
        self.activated.append(kwargs.get("reason"))
        return True

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def test_slow_stream_error_activates_the_fallback_chain_immediately():
    from agent.turn_api_error import settle_unrecovered_error

    agent = _FakeAgent()
    err = SlowStreamError(rate=3.0, floor=40.0, elapsed=16.0)
    classified = classify_api_error(err, provider=agent.provider, model=agent.model)
    retry = SimpleNamespace(
        image_shrink_retry_attempted=True, reasoning_mandatory_retry_visit=None,
        provider_stale_refresh_attempted=True, primary_recovery_attempted=False,
        restart_with_redirected_messages=False,
    )
    with patch("agent.conversation_loop._credential_refresh_profile", lambda a: None), patch(
        "agent.conversation_loop._arm_fallback_restart", lambda agent, msgs, prompt, retry: prompt
    ), patch("agent.turn_api_error.settle_delivered_partial", lambda *a, **k: False):
        verdict = settle_unrecovered_error(
            agent, api_error=err, classified=classified, _retry=retry, status_code=None, error_msg=str(err),
            is_context_length_error=False, is_rate_limited=False, _is_zai_coding_overload=False,
            _provider=agent.provider, _base=agent.base_url, _model=agent.model, messages=[],
            api_messages=[], api_kwargs={}, active_system_prompt="", conversation_history=None,
            approx_tokens=10, retry_count=1, max_retries=3, compression_attempts=0, api_call_count=1,
        )
    assert agent.activated == [FailoverReason.slow_stream]
    assert verdict.action == "break"
