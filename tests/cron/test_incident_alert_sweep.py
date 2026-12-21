"""An incident recorded without a per-run notice must still reach the operator.

Fire-claim ownership loss closes the run as lost work and only opens a ``cron_incidents`` row
(``record_discarded_result``) — no failure ping leaves that path, so the row sits in ``detected``
with ``alerted_at`` NULL forever (measured 2026-12-04..2026-12-20: the daily checklist's
claim-loss incident was never announced; only the watchdog's separate timeout message reached the
operator). The tick's sweep delivers the standard failure notice for every detected,
never-announced incident through the job's failure lane and marks it alerted.

These exercise the real jobs/executions/incidents stores under a temp HERMES_HOME (no store
mocks) and stub only the transport (``_deliver_result``) where a real send is not the subject.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

CLAIM_LOSS = "Fire claim ownership lost; stale result was discarded."


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME so jobs.json/executions.db never touch the real stores."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    yield tmp_path


def _age_incident(hermes_home: Path, incident_id: str, seconds: float) -> None:
    """Push an incident's last_seen_at into the past, past the sweep's grace window."""
    from hermes_time import now as hermes_now

    old = (hermes_now() - timedelta(seconds=seconds)).isoformat()
    db = hermes_home / "cron" / "executions.db"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE cron_incidents SET last_seen_at=? WHERE id=?", (old, incident_id))


def _open_incident(job: dict, error: str = CLAIM_LOSS) -> str:
    from cron import scheduler

    withheld, incident_id = scheduler._upsert_incident_for_failure(job, error)
    assert withheld is False and incident_id
    return incident_id


def _new_job(**kwargs) -> dict:
    from cron.jobs import create_job

    kwargs.setdefault("prompt", "x")
    kwargs.setdefault("schedule", "0 7 * * *")
    return create_job(**kwargs)


def test_claim_loss_incident_is_alerted_once_and_marked_alerted(temp_home, monkeypatch):
    """A detected, never-announced incident is delivered once through the failure lane."""
    from cron import scheduler
    from cron.incidents import get_incident

    job = _new_job(name="daily checklist run", deliver="telegram")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 600)

    sent: list[tuple] = []

    def fake_deliver(job_arg, content, adapters=None, loop=None, *, for_failure=False):
        sent.append((job_arg["id"], content, for_failure))

    monkeypatch.setattr(scheduler, "_deliver_result", fake_deliver)

    assert scheduler._alert_unannounced_incidents() == 1
    assert len(sent) == 1
    assert sent[0][0] == job["id"]
    assert sent[0][2] is True  # routed through the FAILURE lane (failure_deliver override)
    assert CLAIM_LOSS in sent[0][1]

    incident = get_incident(incident_id)
    assert incident["state"] == "alerted"
    assert incident["alerted_at"]

    # The next sweep must not repeat the alert for the same incident.
    assert scheduler._alert_unannounced_incidents() == 0
    assert len(sent) == 1


def test_fresh_incident_is_left_to_its_own_run(temp_home, monkeypatch):
    """A just-recorded incident may still be getting its own per-run ping — the sweep waits."""
    from cron import scheduler
    from cron.incidents import get_incident

    job = _new_job(name="fresh-failure", deliver="telegram")
    incident_id = _open_incident(job)

    sent: list = []
    monkeypatch.setattr(
        scheduler, "_deliver_result",
        lambda *a, **k: sent.append(a) or None)

    assert scheduler._alert_unannounced_incidents() == 0
    assert sent == []
    incident = get_incident(incident_id)
    assert incident["state"] == "detected"
    assert incident["alerted_at"] is None


def test_delivery_error_leaves_incident_detected_for_a_retry(temp_home, monkeypatch):
    """A failed send is not an alert: the incident stays detected and is retried later."""
    from cron import scheduler
    from cron.incidents import get_incident

    job = _new_job(name="lane-down", deliver="telegram")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 600)

    calls: list = []

    def failing_deliver(*args, **kwargs):
        calls.append(args)
        return "telegram down"

    monkeypatch.setattr(scheduler, "_deliver_result", failing_deliver)

    assert scheduler._alert_unannounced_incidents() == 0
    assert len(calls) == 1
    incident = get_incident(incident_id)
    assert incident["state"] == "detected"
    assert incident["alerted_at"] is None

    # Inside the retry cooldown the sweep does not hammer the dead lane every tick.
    assert scheduler._alert_unannounced_incidents() == 0
    assert len(calls) == 1

    # Cooldown elapsed (simulated): the same incident is attempted again.
    scheduler._incident_alert_attempts.clear()
    assert scheduler._alert_unannounced_incidents() == 0
    assert len(calls) == 2


def test_local_failure_lane_marks_alerted_without_a_send(temp_home):
    """failure_deliver=local is the structural opt-out: nothing to send, and no retry loop."""
    from cron import scheduler
    from cron.incidents import get_incident

    job = _new_job(name="local-lane", deliver="local")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 600)

    assert scheduler._alert_unannounced_incidents() == 1
    assert get_incident(incident_id)["state"] == "alerted"


def test_ancient_incident_is_not_retro_alerted(temp_home, monkeypatch):
    """A months-old never-announced row is history: the first sweep must not resurrect it."""
    from cron import scheduler
    from cron.incidents import get_incident

    job = _new_job(name="ancient", deliver="telegram")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 8 * 24 * 3600)

    sent: list = []
    monkeypatch.setattr(
        scheduler, "_deliver_result",
        lambda *a, **k: sent.append(a) or None)

    assert scheduler._alert_unannounced_incidents() == 0
    assert sent == []
    assert get_incident(incident_id)["state"] == "detected"


def test_closed_incident_stays_silent(temp_home, monkeypatch):
    """An operator-acked (closed) incident is never re-announced by the sweep."""
    from cron import scheduler
    from cron.incidents import ack_incident, get_incident

    job = _new_job(name="acked", deliver="telegram")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 600)
    assert ack_incident(incident_id) is True

    sent: list = []
    monkeypatch.setattr(
        scheduler, "_deliver_result",
        lambda *a, **k: sent.append(a) or None)

    assert scheduler._alert_unannounced_incidents() == 0
    assert sent == []
    assert get_incident(incident_id)["state"] == "closed"


def test_incident_of_a_removed_job_is_skipped(temp_home, monkeypatch):
    """No job record means no lane to address: the sweep leaves the row alone."""
    from cron import scheduler
    from cron.incidents import get_incident
    from cron.jobs import remove_job

    job = _new_job(name="gone", deliver="telegram")
    incident_id = _open_incident(job)
    _age_incident(temp_home, incident_id, 600)
    remove_job(job["id"])

    sent: list = []
    monkeypatch.setattr(
        scheduler, "_deliver_result",
        lambda *a, **k: sent.append(a) or None)

    assert scheduler._alert_unannounced_incidents() == 0
    assert sent == []
    assert get_incident(incident_id)["state"] == "detected"


def test_idle_tick_runs_the_incident_alert_sweep(temp_home, monkeypatch):
    """The gateway's 60s ticker is the carrier: the sweep runs even when no job is due."""
    import cron.scheduler as scheduler_mod

    calls: list = []

    def fake_sweep(*args, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(scheduler_mod, "_alert_unannounced_incidents", fake_sweep)
    with (
        patch.object(scheduler_mod, "get_due_jobs", return_value=[]),
        patch("tools.mcp.runtime._kill_orphaned_mcp_children", side_effect=lambda *a, **k: None),
    ):
        rc = scheduler_mod.tick(verbose=False)

    assert rc == 0
    assert len(calls) == 1
