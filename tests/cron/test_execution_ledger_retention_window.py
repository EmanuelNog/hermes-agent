"""Execution-ledger retention keeps a deliberate window, not a bare row cap.

The ledger used to keep exactly MAX_TERMINAL_EXECUTIONS terminal rows, so one busy day
evicted the previous day's history.  The window is the larger of the row floor and an
N-day age floor.  Abandoned claimed/running rows are retired by worker liveness rather
than left stuck forever, including when a worker is killed.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest


def _point_ledger(monkeypatch, tmp_path):
    from cron import executions

    monkeypatch.setattr(executions, "EXECUTIONS_FILE", tmp_path / "cron" / "executions.db")
    return executions


def _insert_terminal(executions, row_id, *, finished_at, claimed_at=None):
    claimed_at = claimed_at or finished_at
    with executions._transaction() as conn:
        conn.execute(
            """INSERT INTO executions
               (id, job_id, status, source, process_id, pid, process_started_at,
                claimed_at, started_at, finished_at)
               VALUES (?, 'retention-job', 'completed', 'builtin', 'p', 1, 0, ?, ?, ?)""",
            (row_id, claimed_at, claimed_at, finished_at),
        )


def test_recent_burst_keeps_rows_beyond_row_cap(monkeypatch, tmp_path):
    executions = _point_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(executions, "MAX_TERMINAL_EXECUTIONS", 2)
    now = executions._hermes_now()
    for index in range(5):
        _insert_terminal(executions, f"recent-{index}", finished_at=(now - timedelta(minutes=index)).isoformat())

    with executions._transaction() as conn:
        executions._prune_unlocked(conn)

    ids = {row["id"] for row in executions.list_executions(limit=100)}
    assert ids == {f"recent-{index}" for index in range(5)}


def test_old_rows_keep_row_floor_when_few_recent_rows(monkeypatch, tmp_path):
    executions = _point_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(executions, "MAX_TERMINAL_EXECUTIONS", 2)
    now = executions._hermes_now()
    for index in range(4):
        # All far beyond the age floor; the newest two still survive the row floor.
        _insert_terminal(
            executions,
            f"old-{index}",
            finished_at=(now - timedelta(days=30 + index)).isoformat(),
        )

    with executions._transaction() as conn:
        executions._prune_unlocked(conn)

    ids = {row["id"] for row in executions.list_executions(limit=100)}
    assert ids == {"old-0", "old-1"}


def test_age_floor_and_row_floor_union(monkeypatch, tmp_path):
    executions = _point_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(executions, "MAX_TERMINAL_EXECUTIONS", 2)
    now = executions._hermes_now()
    for index in range(4):
        _insert_terminal(
            executions,
            f"old-{index}",
            finished_at=(now - timedelta(days=30 + index)).isoformat(),
        )
    for index in range(3):
        _insert_terminal(
            executions,
            f"new-{index}",
            finished_at=(now - timedelta(hours=index + 1)).isoformat(),
        )

    with executions._transaction() as conn:
        executions._prune_unlocked(conn)

    ids = {row["id"] for row in executions.list_executions(limit=100)}
    # Three recent rows (the larger N-day window) survive; all old rows are outside it and
    # outside the two-row floor, so they prune.
    assert ids == {"new-0", "new-1", "new-2"}


def test_killed_worker_running_row_is_retired(monkeypatch, tmp_path):
    executions = _point_ledger(monkeypatch, tmp_path)
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "import cron.executions as executions\n"
        f"executions.EXECUTIONS_FILE = Path({str(executions.EXECUTIONS_FILE)!r})\n"
        "record = executions.create_execution('killed-worker', source='direct')\n"
        "assert executions.mark_execution_running(record['id']) is not None\n"
        "sys.stdout.write(record['id'] + '\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        execution_id = worker.stdout.readline().strip()
        assert execution_id
        assert executions.get_execution(execution_id)["status"] == "running"
        worker.kill()
        worker.wait(timeout=30)
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=30)

    assert executions.recover_interrupted_executions() == 1
    row = executions.get_execution(execution_id)
    assert row["status"] == "unknown"
    assert row["finished_at"]


def test_killed_worker_row_retired_by_ledger_maintenance(monkeypatch, tmp_path):
    executions = _point_ledger(monkeypatch, tmp_path)
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=30)
    dead_pid = dead_proc.pid
    now = executions._hermes_now().isoformat()
    with executions._transaction() as conn:
        conn.execute(
            """INSERT INTO executions
               (id, job_id, status, source, process_id, pid, process_started_at,
                claimed_at, started_at)
               VALUES ('orphan-running', 'killed-worker', 'running', 'direct',
                       'dead-worker', ?, 1, ?, ?)""",
            (dead_pid, now, now),
        )
    executions.retire_abandoned_executions()
    row = executions.get_execution("orphan-running")
    assert row["status"] == "unknown"
    assert row["finished_at"]
