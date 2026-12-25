"""Missing ``next_run_at`` recovery must anchor on the last known run, not on *now*.

A weekly ``0 9 * * 1`` job whose persisted ``next_run_at`` is deleted used to recover by
recomputing from now: on Monday 09:00 that lands on NEXT Monday and silently skips the due
slot. Recovery now computes the next occurrence after the last known run/dispatch (or the due
slot itself while still in grace), logs the slot picked, and names the skipped slot when
catch-up is off.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest


def _write_job(home, *, job_id="weekly-canary", last_run_at=None, extra=None, drop=()):
    base = {
        "id": job_id,
        "name": "weekly canary",
        "prompt": "",
        "skills": [],
        "script": "canary.sh",
        "no_agent": True,
        "schedule": {"kind": "cron", "expr": "0 9 * * 1", "display": "0 9 * * 1"},
        "schedule_display": "0 9 * * 1",
        "repeat": {"times": None, "completed": 0},
        "enabled": True,
        "deliver": "local",
        "origin": None,
        "created_at": "2026-10-15T22:40:12+00:00",
        "state": "scheduled",
    }
    if last_run_at is not None:
        base["last_run_at"] = last_run_at
    if extra:
        base.update(extra)
    for key in drop:
        base.pop(key, None)
    (home / "cron").mkdir(parents=True, exist_ok=True)
    (home / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [base]}), encoding="utf-8")
    (home / "scripts").mkdir(parents=True, exist_ok=True)
    (home / "scripts" / "canary.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")


@pytest.fixture
def weekly_home(tmp_path, monkeypatch, hermes_home, fake_clock):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    hermes_home.set_timezone("UTC")
    return tmp_path, fake_clock


def test_weekly_missing_next_run_recovers_same_week_and_fires_with_output_artifact(
    weekly_home, caplog,
):
    """A weekly job whose next_run_at was deleted fires in the SAME week (cron/output proof)."""
    from cron import executions, jobs, scheduler

    home, clock = weekly_home
    clock.freeze(datetime(2026, 11, 23, 9, 0, 30, tzinfo=UTC))  # Monday, slot 30s ago
    _write_job(home, last_run_at="2026-11-16T09:00:05+00:00",
               extra={"catch_up": False})  # no next_run_at at all

    with caplog.at_level(logging.INFO, logger="cron.jobs"):
        ran = scheduler.tick(verbose=False, sync=True, headless=True)

    assert ran == 1, "the recovered weekly occurrence must fire in its own week"
    out_dir = home / "cron" / "output" / "weekly-canary"
    artifacts = sorted(out_dir.glob("*.md"))
    assert artifacts, "the run must leave a cron/output artifact"
    assert "silent" in artifacts[0].read_text(encoding="utf-8").lower()

    stored = jobs.get_job("weekly-canary")
    assert stored["last_run_at"]
    assert stored["last_status"] == "ok"
    assert stored["next_run_at"] == "2026-11-30T09:00:00+00:00"
    assert [e["status"] for e in executions.list_executions(job_id="weekly-canary")] == ["completed"]

    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "had no next_run_at; recovering cron run at 2026-11-23T09:00:00+00:00" in m
        and "picked 2026-11-23T09:00:00+00:00" in m
        for m in messages
    ), messages


def test_stale_recovery_with_catch_up_off_logs_skipped_slot_and_books_missed(
    weekly_home, caplog,
):
    """Beyond grace with catch-up off: pick the next future slot, name the skipped slot."""
    from cron import executions, jobs

    home, clock = weekly_home
    clock.freeze(datetime(2026, 11, 23, 9, 30, 0, tzinfo=UTC))
    _write_job(home, last_run_at="2026-11-02T09:00:00+00:00",
               extra={"catch_up": False})  # no next_run_at

    with caplog.at_level(logging.INFO, logger="cron.jobs"):
        assert jobs.get_due_jobs() == []

    stored = jobs.get_job("weekly-canary")
    assert stored["next_run_at"] == "2026-11-30T09:00:00+00:00"
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "skipped stale slot 2026-11-09T09:00:00+00:00" in m
        and "picked 2026-11-30T09:00:00+00:00" in m
        for m in messages
    ), messages
    missed = executions.latest_execution("weekly-canary")
    assert missed["status"] == "missed"
    assert "missed ×3" in missed["error"]


def test_recovery_anchors_on_last_dispatch_slot_when_last_run_is_absent(weekly_home):
    """A record that only has last_dispatch history still recovers its due slot."""
    from cron import jobs

    home, clock = weekly_home
    clock.freeze(datetime(2026, 11, 23, 9, 1, 0, tzinfo=UTC))
    _write_job(
        home,
        extra={
            "catch_up": False,
            "last_dispatch": {
                "scheduled_at": "2026-11-16T09:00:00+00:00",
                "dispatched_at": "2026-11-16T09:00:04+00:00",
                "lateness_seconds": 4.0,
                "kind": "on_time",
            },
        },
    )

    due = jobs.get_due_jobs()

    assert [j["id"] for j in due] == ["weekly-canary"]
    assert jobs.get_job("weekly-canary")["next_run_at"] == "2026-11-23T09:00:00+00:00"
