"""Fire-claim ownership: claimed runs leave terminal rows, lost claims retry, foreign hosts refuse.

Covers the scheduler side of chk-j3si.262: a claimed run books its terminal execution row; a
run whose fire claim is lost records the discard as an incident AND re-arms the occurrence so it
is retried rather than silently dropped; and the claim CAS honors per-job ``owner_env`` so a
second host ticking a shared jobs.json cannot steal/advance a foreign job's claim.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest


PC1 = "pc1-notebook-linux-native"
PC2 = "pc2-wsl"


@pytest.fixture
def claim_home(tmp_path, monkeypatch, hermes_home, fake_clock):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_ENV", raising=False)
    (tmp_path / "cron").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts" / "probe.sh").write_text(
        "#!/usr/bin/env bash\necho checked\n", encoding="utf-8")
    hermes_home.set_timezone("UTC")
    return tmp_path, fake_clock


def test_claimed_run_records_terminal_execution_row(claim_home):
    """A tick-style claimed run ends in a terminal ``completed`` execution row."""
    from cron import executions, jobs, scheduler

    _home, clock = claim_home
    clock.freeze(datetime(2026, 12, 22, 7, 0, 30, tzinfo=UTC))
    job = jobs.create_job(
        prompt=None, schedule="0 7 * * *", name="claimed run",
        script="probe.sh", no_agent=True, deliver="local")
    # Drop next_run_at to the due instant and let the due scan stamp last_dispatch/pending slot.
    records = jobs.load_jobs()
    records[0]["next_run_at"] = "2026-12-22T07:00:00+00:00"
    jobs.save_jobs(records)
    due_job = jobs.get_due_jobs()[0]
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert isinstance(claimed, dict) and claimed.get("fire_claim")
    claimed["_scheduled_instant"] = due_job.get("_scheduled_instant")
    execution = executions.create_execution(
        job["id"], source="builtin", scheduled_instant=claimed.get("_scheduled_instant"))
    claimed["execution_id"] = execution["id"]

    assert scheduler.run_one_job(claimed, adapters=None, loop=None, verbose=False) is True

    done = executions.get_execution(execution["id"])
    assert done is not None and done["status"] == "completed", done
    assert done["finished_at"]
    stored = jobs.get_job(job["id"])
    assert stored["last_status"] == "ok"
    assert stored["last_run_at"]
    assert stored["fire_claim"] is None


def test_lost_fire_claim_is_recorded_as_incident_and_occurrence_is_retried(claim_home):
    """A discarded run leaves a terminal failed row, opens an incident, and re-arms the slot
    so the next tick retries it instead of dropping the occurrence."""
    from cron import executions, jobs, scheduler
    from cron.incidents import list_incidents

    _home, clock = claim_home
    clock.freeze(datetime(2026, 12, 22, 7, 0, 30, tzinfo=UTC))
    job = jobs.create_job(
        prompt=None, schedule="0 7 * * *", name="daily checklist",
        script="probe.sh", no_agent=True, deliver="local")
    records = jobs.load_jobs()
    records[0]["next_run_at"] = "2026-12-22T07:00:00+00:00"
    jobs.save_jobs(records)
    due_job = jobs.get_due_jobs()[0]
    scheduled = due_job["_scheduled_instant"]
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert isinstance(claimed, dict)
    owner = claimed["fire_claim"]["by"]
    claimed["_scheduled_instant"] = scheduled
    execution = executions.create_execution(
        job["id"], source="builtin", scheduled_instant=scheduled)
    claimed["execution_id"] = execution["id"]
    assert executions.mark_execution_running(execution["id"]) is not None

    # The claim is gone from the store when the run finishes (another owner / expiry).
    records = jobs.load_jobs()
    records[0]["fire_claim"] = None
    jobs.save_jobs(records)

    scheduler._record_fire_ownership_lost(claimed, owner, execution["id"])

    discarded = executions.get_execution(execution["id"])
    assert discarded["status"] == "failed"
    assert "stale result was discarded" in discarded["error"]
    incidents = list_incidents()
    assert any(i["job_id"] == job["id"] and "stale result was discarded" in i["error"]
               for i in incidents), incidents

    stored = jobs.get_job(job["id"])
    assert stored["next_run_at"] == scheduled, "the lost occurrence must be due again"
    assert stored["claim_loss_retry"]["slot"] == scheduled
    assert stored["fire_claim"] is None

    # The next tick retries and this time records the terminal completed row.
    assert [j["id"] for j in jobs.get_due_jobs()] == [job["id"]]
    retried = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert isinstance(retried, dict)
    retried["_scheduled_instant"] = scheduled
    exec2 = executions.create_execution(
        job["id"], source="builtin", scheduled_instant=scheduled)
    retried["execution_id"] = exec2["id"]
    assert scheduler.run_one_job(retried, adapters=None, loop=None, verbose=False) is True
    assert executions.get_execution(exec2["id"])["status"] == "completed"
    final = jobs.get_job(job["id"])
    assert final["last_status"] == "ok"
    assert "claim_loss_retry" not in final


def test_claim_refuses_foreign_owner_env(claim_home, monkeypatch):
    """The claim CAS itself refuses a job whose owner_env excludes this host."""
    from cron import jobs

    _home, clock = claim_home
    clock.freeze(datetime(2026, 12, 22, 7, 0, 30, tzinfo=UTC))
    job = jobs.create_job(
        prompt=None, schedule="every 5m", name="pc1 only",
        script="probe.sh", no_agent=True, deliver="local", owner_env=PC1)

    monkeypatch.setenv("HERMES_ENV", PC2)
    assert jobs.claim_job_for_fire(job["id"]) is False
    assert jobs.get_job(job["id"]).get("fire_claim") is None

    monkeypatch.setenv("HERMES_ENV", PC1)
    assert jobs.claim_job_for_fire(job["id"]) is True
    assert jobs.get_job(job["id"]).get("fire_claim")
