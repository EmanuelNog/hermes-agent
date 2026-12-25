"""display.bell_on_attention: bell only for clarify prompts, errored turns and interrupted turns.

The Oct 23 request: play the notification sound ONLY when Hermes asks for clarification, or a
turn errors / is interrupted; a normal turn end stays silent. `bell_on_attention` is the
attention-only mode; without it the legacy `bell_on_complete` / `bell_on_prompt` flags keep
their old meaning (normal completion and every blocking prompt, respectively).
"""

import queue
from unittest.mock import MagicMock

from cli import HermesCLI
from hermes_cli import terminal_notify
from hermes_cli.cli_chat_turn_mixin import CLIChatTurnMixin, _turn_bell_outcome


def _cli(monkeypatch, **flags):
    written = []
    monkeypatch.setattr(terminal_notify, "write_tty", written.append)
    cli = HermesCLI.__new__(HermesCLI)
    cli.session_id = "sess-1"
    for key, value in flags.items():
        setattr(cli, key, value)
    return cli, written


def _ring(cli, written, **kwargs):
    written.clear()
    cli._ring_bell(**kwargs)
    return "".join(written)


def test_attention_mode_rings_for_clarify_and_silences_other_prompts(monkeypatch):
    cli, written = _cli(monkeypatch, bell_on_attention=True, bell_on_complete=True, bell_on_prompt=True)

    assert _ring(cli, written, prompt=True, clarify=True, context="clarify").startswith("\a")
    assert _ring(cli, written, prompt=True, context="approval") == ""


def test_attention_mode_rings_on_error_and_interrupt_but_not_normal_completion(monkeypatch):
    cli, written = _cli(monkeypatch, bell_on_attention=True, bell_on_complete=True, bell_on_prompt=True)

    assert _ring(cli, written, outcome="complete", context="done") == ""
    assert _ring(cli, written, outcome="error", context="error").startswith("\a")
    assert _ring(cli, written, outcome="interrupted", context="interrupted").startswith("\a")


def test_attention_mode_rings_even_when_legacy_flags_are_off(monkeypatch):
    cli, written = _cli(monkeypatch, bell_on_attention=True, bell_on_complete=False, bell_on_prompt=False)

    assert _ring(cli, written, prompt=True, clarify=True, context="clarify").startswith("\a")
    assert _ring(cli, written, outcome="error", context="error").startswith("\a")
    assert _ring(cli, written, outcome="interrupted", context="interrupted").startswith("\a")
    assert _ring(cli, written, outcome="complete", context="done") == ""


def test_legacy_flags_unchanged_without_attention_mode(monkeypatch):
    cli, written = _cli(monkeypatch, bell_on_attention=False, bell_on_complete=True, bell_on_prompt=False)

    assert _ring(cli, written, outcome="complete", context="done").startswith("\a")
    assert _ring(cli, written, prompt=True, clarify=True, context="clarify") == ""

    cli.bell_on_prompt = True
    assert _ring(cli, written, prompt=True, clarify=True, context="clarify").startswith("\a")
    assert _ring(cli, written, prompt=True, context="approval").startswith("\a")


def test_turn_bell_outcome_classifies_the_turn_result():
    assert _turn_bell_outcome(None) == "complete"
    assert _turn_bell_outcome({"final_response": "ok"}) == "complete"
    assert _turn_bell_outcome({"interrupted": True}) == "interrupted"
    assert _turn_bell_outcome({"failed": True, "error": "boom"}) == "error"
    assert _turn_bell_outcome({"partial": True, "error": "boom"}) == "error"


class _BellRenderStub(CLIChatTurnMixin):
    def __init__(self):
        self._interrupt_queue = queue.Queue()
        self._pending_input = queue.Queue()
        self._voice_tts = None
        self._voice_continuous = False
        self.agent = MagicMock(max_iterations=500)
        self._chat_print_reasoning_box = lambda turn: None
        self._chat_print_response_panel = lambda turn, response: None
        self._chat_note_unsaved = lambda turn: None
        self._emit_focus_recovery_line = lambda: None
        self._sync_program_status = lambda: None
        self.bell_calls = []

    def _ring_bell(self, **kwargs):
        self.bell_calls.append(kwargs)


def _turn(result):
    turn = MagicMock()
    turn.mute_notification_reply = False
    turn.result = result
    turn.use_streaming_tts = False
    turn.box_opened = False
    return turn


def test_chat_render_turn_passes_its_outcome_to_the_bell():
    for result, expected in [
        ({"final_response": "ok", "failed": False}, "complete"),
        ({"final_response": "", "failed": True, "error": "boom"}, "error"),
        ({"final_response": "", "interrupted": True}, "interrupted"),
    ]:
        cli = _BellRenderStub()
        cli._chat_render_turn(_turn(result), MagicMock(), None)
        assert cli.bell_calls, result
        assert cli.bell_calls[-1].get("outcome") == expected
