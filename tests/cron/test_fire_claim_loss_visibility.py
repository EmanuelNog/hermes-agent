"""Lost fire claims must be visible on the job record and concurrent claimers must not race.

Regression coverage for chk-j3si.259:
* a discarded run writes ``last_status=failed`` + the error onto the job record, while
  capturing the replacement ``fire_claim`` row observed at the failure instant;
* two would-be claimers for one scheduled occurrence cannot both start: the ledger's
  in-flight attempt for that slot blocks a second claim even after the first claim's
  lease expired or was cleared;
* an unstarted lost claim also lands ``last_status=failed`` on the job record.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest


@pytest.fixture
def claim_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "cron").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts" / "probe.sh").write_text(
        "#!/usr/bin/env bash\necho checked\n", encoding="utf-8")
    return tmp_path


def _due_claimed_job(claim_home):
    """A recurring job whose next slot is due, claimed with its execution row running."""
    from cron import executions, jobs

    job = jobs.create_job(
        prompt=None, schedule="every 5m", name="concurrent claim",
        script="probe.sh", no_agent=True, deliver="local")
    records = jobs.load_jobs()
    records[0]["next_run_at"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    jobs.save_jobs(records)
    due = jobs.get_due_jobs()[0]
    scheduled = due["_scheduled_instant"]
    execution = executions.create_execution(
        job["id"], source="builtin", scheduled_instant=scheduled)
    assert executions.mark_execution_running(execution["id"]) is not None
    claimed = jobs.claim_job_for_fire(
        job["id"], return_job=True, execution_id=execution["id"])
    assert isinstance(claimed, dict)
    claimed["_scheduled_instant"] = scheduled
    claimed["execution_id"] = execution["id"]
    return job, claimed, execution, scheduled


def test_lost_claim_records_failed_status_and_captures_observed_claim(claim_home):
    from cron import scheduler
    from cron.incidents import list_incidents
    from cron.jobs import _hermes_now, get_job, load_jobs, save_jobs

    job, claimed, execution, _scheduled = _due_claimed_job(claim_home)
    replacement = {
        "at": _hermes_now().isoformat(),
        "by": "other-host:1:replacement-token",
    }
    records = load_jobs()
    records[0]["fire_claim"] = dict(replacement)
    save_jobs(records)

    scheduler._record_fire_ownership_lost(claimed, owner, execution["id"])

    stored = get_job(job["id"])
    assert stored["last_status"] == "failed"
    assert "stale result was discarded" in stored["last_error"]
    assert stored["last_run_at"]
    assert stored["last_failure"]["detail"] == stored["last_error"]
    loss = stored["last_claim_loss"]
    assert loss["expected_owner"] == owner
    assert loss["observed_claim"] == replacement
    assert loss["execution_id"] == execution["id"]
    # The replacement claim is evidence and must be left intact, not cleared over it.
    assert stored["fire_claim"] == replacement
    assert any(i["job_id"] == job["id"] and "stale result was discarded" in i["error"]
               for i in list_incidents())


def test_lost_claim_without_replacement_rearms_and_marks_failed(claim_home):
    from cron import scheduler
    from cron.jobs import get_job, load_jobs, save_jobs

    job, _claimed, execution, scheduled = _due_claimed_job(claim_home)
    records = load_jobs()
    records[0]["fire_claim"] = None
    save_jobs(records)

    scheduler._record_fire_ownership_lost(claimed, owner, execution["id"])

    stored = get_job(job["id"])
    assert stored["last_status"] == "failed"
    assert "stale result was discarded" in stored["last_error"]
    assert stored["last_claim_loss"]["observed_claim"] is None
    assert stored["next_run_at"] == scheduled
    assert stored["claim_loss_retry"]["slot"] == scheduled
    assert stored["fire_claim"] is None


def test_concurrent_claimers_for_one_slot_cannot_both_start(claim_home, monkeypatch):
    """A second claimer for the same occurrence loses while the first attempt is live.

    Even after the first claim's lease is aged past its TTL (or cleared), the live
    execution row for that occurrence blocks the second claim; the original owner's
    heartbeat still refreshes its claim and completes its run.
    """
    from cron import executions, jobs

    job, _claimed, execution, scheduled = _due_claimed_job(claim_home)

    # Age the claim past its lease: without the per-slot guard the next claimer would
    # win and the still-running first attempt would have its result discarded.
    later = datetime.now(UTC) + timedelta(seconds=jobs.FIRE_CLAIM_TTL_SECONDS + 60)
    monkeypatch.setattr(jobs, "_hermes_now", lambda: later)

    second_execution = executions.create_execution(
        job["id"], source="builtin", scheduled_instant=scheduled)
    assert jobs.claim_job_for_fire(
        job["id"], return_job=True, execution_id=second_execution["id"]) is False
    assert jobs.get_job(job["id"])["fire_claim"]["by"] == owner
    assert jobs.heartbeat_fire_claim(job["id"], expected_owner=owner) is True

    # The first run keeps ownership and finishes; the refused second row is closed
    # as never started, and no discard incident is opened.
    assert executions.finish_execution(execution["id"], success=True) is not None
    executions.finish_execution(
        second_execution["id"], success=False,
        error="Fire claim lost; execution was not started.")
    assert executions.get_execution(execution["id"])["status"] == "completed"
    from cron.incidents import list_incidents
    assert list_incidents() == []


def test_unstarted_lost_claim_also_marks_job_failed(claim_home):
    from cron import executions, jobs, scheduler
    from cron.jobs import _hermes_now, get_job, load_jobs, save_jobs

    job = jobs.create_job(
        prompt=None, schedule="every 5m", name="unstarted loss",
        script="probe.sh", no_agent=True, deliver="local")
    claimed = jobs.claim_job_for_fire(job["id"], return_job=True)
    assert isinstance(claimed, dict)
    execution = executions.create_execution(job["id"], source="builtin")
    claimed["execution_id"] = execution["id"]

    replacement = {"at": _hermes_now().isoformat(), "by": "replacement:1:token"}
    records = load_jobs()
    records[0]["fire_claim"] = dict(replacement)
    save_jobs(records)

    assert scheduler.run_one_job(claimed, adapters=None, loop=None, verbose=False) is True

    stored = get_job(job["id"])
    assert stored["last_status"] == "failed"
    assert "ownership lost before execution started" in stored["last_error"]
    assert stored["last_claim_loss"]["observed_claim"] == replacement
    assert executions.get_execution(execution["id"])["status"] == "failed"
