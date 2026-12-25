"""A due dow-expression cron job without ``repeat.completed`` must still dispatch.

The alert-channel weekly canary survived a definition/store sync with an incomplete record:
no ``state``/``last_run_at``/``last_status``, ``repeat`` missing ``completed``, and a stray
``last_run_silent: true`` without ``last_run_at``. The due scan must normalize that shape and
dispatch the Monday ``0 9 * * 1`` occurrence (off a weekly cadence), leaving a real output
artifact and terminal execution row.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest


@pytest.fixture
def canary_home(tmp_path, monkeypatch, hermes_home, fake_clock):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    hermes_home.set_timezone("UTC")
    (tmp_path / "cron").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts").mkdir(parents=True, exist_ok=True)
    return tmp_path, fake_clock


def test_dow_expr_job_without_repeat_completed_is_dispatched_when_due(canary_home):
    from cron import executions, jobs, scheduler

    home, clock = canary_home
    clock.freeze(datetime(2026, 11, 23, 9, 0, 20, tzinfo=UTC))  # Monday 09:00 slot
    (home / "scripts" / "weekly-channel-canary.sh").write_text(
        "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    job = {
        "id": "2fe0a5f072ba",
        "name": "alert-channel weekly canary",
        "prompt": "",
        "skills": [],
        "script": "weekly-channel-canary.sh",
        "no_agent": True,
        "schedule": {"kind": "cron", "expr": "0 9 * * 1", "display": "0 9 * * 1"},
        "schedule_display": "0 9 * * 1",
        "repeat": {"times": None},  # no repeat.completed
        "enabled": True,
        "deliver": "local",
        "origin": None,
        "created_at": "2026-10-15T22:40:12.652353+00:00",
        "last_run_silent": True,  # stray marker without last_run_at
        "next_run_at": "2026-11-23T09:00:00+00:00",
    }
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job]}), encoding="utf-8")

    ran = scheduler.tick(verbose=False, sync=True, headless=True)

    assert ran == 1
    stored = jobs.get_job("2fe0a5f072ba")
    assert stored["repeat"]["completed"] == 1
    assert stored["last_run_at"]
    assert stored["last_status"] == "ok"
    assert stored["next_run_at"] == "2026-11-30T09:00:00+00:00"
    assert "last_run_silent" in stored  # rewritten by the completed run, not the stale stray
    assert stored["last_run_silent"] is True
    artifacts = list((home / "cron" / "output" / "2fe0a5f072ba").glob("*.md"))
    assert artifacts
    assert [e["status"] for e in executions.list_executions(job_id="2fe0a5f072ba")] == [
        "completed"
    ]


def test_dow_expr_job_without_repeat_completed_is_due_and_normalized(canary_home):
    """The due scan itself accepts and normalizes the incomplete record shape."""
    from cron import jobs

    home, clock = canary_home
    clock.freeze(datetime(2026, 11, 23, 9, 0, 20, tzinfo=UTC))
    record = {
        "id": "weekly-norepeat",
        "name": "weekly no repeat",
        "prompt": "",
        "schedule": {"kind": "cron", "expr": "0 9 * * 1"},
        "next_run_at": "2026-11-23T09:00:00+00:00",
        "enabled": True,
        "repeat": {"times": None},
        "last_run_silent": True,
        "deliver": "local",
    }
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [record]}), encoding="utf-8")

    due = jobs.get_due_jobs()

    assert [j["id"] for j in due] == ["weekly-norepeat"]
    stored = jobs.get_job("weekly-norepeat")
    assert stored["repeat"]["completed"] == 0
    assert "last_run_silent" not in stored
