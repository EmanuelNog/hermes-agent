"""A producer's pending admission carries its display kind to viewers.

``display_kind`` on a pending row is what a viewer reads before painting that row as the user's own
bubble. A viewport submission's kind lives in ``display_v1`` (client-authorable, and only ever
``hidden``), while an automation admission keeps its card in its own descriptor
(``session_automation.snapshot_local_automation`` -> ``local_automation_v1``). Reading
``display_v1`` alone therefore dropped the kind on every producer row: the TUI painted the whole
``[ASYNC DELEGATION BATCH COMPLETE — ...]`` notice as a user bubble even with
``display.tui_async_delegation_notices: false``.
"""

from gateway.session_authority import SessionAuthority


class _Stub:
    """The attributes ``_receipt`` / ``_pending_receipt`` read off the authority."""

    _receipt = SessionAuthority._receipt
    epoch = 1
    profile_id = "default"


def _row(payload, *, status="queued"):
    return {
        "admission_id": "a1",
        "request_id": "r1",
        "target_session_id": "local-s",
        "status": status,
        "outcome": None,
        "seq": 1,
        "owner_epoch": 1,
        "generation": None,
        "payload": payload,
    }


AUTOMATION = {
    "text": "[ASYNC DELEGATION BATCH COMPLETE — deleg_1]\nA background fan-out unit you dispatched finished.",
    "local_automation_v1": {
        "identity": '["async_delegation","deleg_1",""]',
        "owner": "local-s",
        "route": "agent:main:local:dm:local-s",
        "target": "local-s",
        "display_kind": "async_delegation_complete",
        "display_text": "Subagent Tasks Completed: probe (2 tasks)",
    },
}


def test_an_automation_pending_row_carries_its_descriptor_display_kind():
    receipt = SessionAuthority._pending_receipt(_Stub(), _row(AUTOMATION))

    assert receipt.display_kind == "async_delegation_complete"
    assert receipt.automation is True


def test_a_producers_native_envelope_kind_is_read_too():
    """A non-local automation descriptor rides ``native_text_v1.automation``."""
    row = _row(
        {
            "text": "finished",
            "native_text_v1": {"automation": {"display_kind": "process_complete"}},
        }
    )

    assert (
        SessionAuthority._pending_receipt(_Stub(), row).display_kind
        == "process_complete"
    )


def test_a_committed_hidden_kind_wins_over_the_descriptor():
    """A model-facing turn a client asked to hide stays hidden, whatever its producer's card says."""
    payload = {**AUTOMATION, "display_v1": {"kind": "hidden"}}

    assert (
        SessionAuthority._pending_receipt(_Stub(), _row(payload)).display_kind
        == "hidden"
    )


def test_a_viewers_plain_submission_stays_a_user_bubble():
    """Negative case: an ordinary prompt has no kind, so the TUI must still paint its bubble."""
    receipt = SessionAuthority._pending_receipt(
        _Stub(), _row({"text": "typed by the user", "client": {"surface": "tui"}})
    )

    assert receipt.display_kind is None
