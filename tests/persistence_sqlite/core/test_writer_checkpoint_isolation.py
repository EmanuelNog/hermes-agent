"""Writer-mutex stalls from WAL checkpoints: a checkpoint must not run under the writer mutex.

Reproduces the field shape behind ``state.db writer mutex stall``: a millisecond write
(the token writer's ``sessions:_insert_session_row``) appeared to hold the in-process
writer mutex for 36-60 s. The write itself was not slow: ``COMMIT`` crossed SQLite's
``wal_autocheckpoint`` threshold and ran a WAL checkpoint (copy + fsync of main-db pages)
inside the writer-mutex critical section. On slow storage (WSL2 vhdx, full disk, host I/O
stalls) that single commit took tens of seconds; short-patience writers (0.5 s activity
beats) were refused with ``WriterMutexTimeout`` and the transcript flush died as
``session_persistence_failed``.

The fix: the writer connection disables implicit checkpoints (``wal_autocheckpoint=0``)
and the holder's periodic PASSIVE checkpoint runs on a detached connection, without the
writer mutex. These regressions pin:
* the writer connection never auto-checkpoints and a >1000-page commit leaves the main
  file untouched (no checkpoint inside COMMIT);
* a slow checkpoint (injected delay in ``_execute_passive_checkpoint``) runs concurrently
  and doesn't block activity writes or hold the writer mutex;
* write-phase instrumentation records begin/fn/commit timings and names the active phase
  when a waiter is refused.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import pytest

from persistence.sqlite._holder import StoreHolder
from persistence.sqlite._state import checkpointing as _checkpointing
from persistence.sqlite._state.write import WriterMutexTimeout
from persistence.sqlite.conversation._store.sessions import create_session, touch_session_activity
import sqlite_support


@pytest.fixture(autouse=True)
def _force_wal(monkeypatch):
    monkeypatch.setattr(
        sqlite_support, "is_sqlite_wal_reset_vulnerable", lambda version_info=None: False
    )
    monkeypatch.setattr(sqlite_support, "resolve_journal_mode", lambda: "wal")


@pytest.fixture()
def db(tmp_path):
    holder = StoreHolder(tmp_path / "state.db")
    create_session(holder, "s", "test")
    try:
        yield holder
    finally:
        holder.close()


class _SlowCommitConnection:
    """Connection proxy that delays only COMMIT, like a slow device fsync."""

    def __init__(self, inner, delay_s: float):
        self._inner = inner
        self._delay_s = delay_s

    def execute(self, *args, **kwargs):
        return self._inner.execute(*args, **kwargs)

    def commit(self):
        time.sleep(self._delay_s)  # health: allow HX013 -- delay models a slow device fsync under test
        return self._inner.commit()

    def rollback(self):
        return self._inner.rollback()


def test_writer_connection_never_auto_checkpoints_and_large_commit_stays_in_wal(db):
    assert db._wal_active
    assert db._writer_autocheckpoint_pages == 0
    assert db._conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0

    main_before = os.path.getsize(db.db_path)
    payload = "x" * 5_000_000  # > 1000 WAL pages: the old default auto-checkpoint threshold
    db._execute_write(
        lambda conn: conn.execute(
            "INSERT INTO state_meta(key, value) VALUES(?, ?)", ("big-commit", payload)
        )
    )
    main_after = os.path.getsize(db.db_path)

    assert main_after == main_before, (
        "COMMIT checkpointed WAL pages into state.db while holding the writer mutex "
        f"({main_before} -> {main_after} bytes)"
    )
    timing = db._last_write_timing
    assert timing["auto_checkpoint_pages"] == 0
    assert timing["wal_after"] - timing["wal_before"] > 3_000_000
    assert timing["wal_shrank"] is False


def test_slow_checkpoint_runs_detached_without_holding_writer_mutex(db, monkeypatch, caplog):
    entered = threading.Event()
    release_checkpoint = threading.Event()
    checkpoint_errors: list[BaseException] = []
    held_writer_mutex: list[bool] = []
    original_checkpoint = db._execute_passive_checkpoint

    def slow_checkpoint(conn):
        entered.set()
        held_writer_mutex.append(db._lock.locked())
        assert release_checkpoint.wait(5)
        return original_checkpoint(conn)

    monkeypatch.setattr(db, "_execute_passive_checkpoint", slow_checkpoint)
    monkeypatch.setattr(_checkpointing, "_SLOW_CHECKPOINT_LOG_S", 0.0)
    monkeypatch.setattr(_checkpointing, "_SLOW_WRITE_LOG_INTERVAL_S", 0.0)

    def run_checkpoint():
        try:
            db._try_wal_checkpoint()
        except BaseException as exc:  # never raises by contract
            checkpoint_errors.append(exc)

    checkpoint_thread = threading.Thread(target=run_checkpoint, name="slow-checkpoint")
    with caplog.at_level(logging.WARNING, logger="hermes_state"):
        checkpoint_thread.start()
        assert entered.wait(5), "the checkpoint never reached _execute_passive_checkpoint"
        try:
            # The detached connection is a real second connection, not the writer.
            assert db._checkpoint_conn is not None
            assert db._checkpoint_conn is not db._conn
            # A writer while the checkpoint is in flight must not queue behind it.
            started = time.monotonic()
            touch_session_activity(db, "s", 123.0, description="receiving stream response")
            elapsed = time.monotonic() - started
        finally:
            release_checkpoint.set()
            checkpoint_thread.join(5)
    assert not checkpoint_errors
    assert not checkpoint_thread.is_alive()
    assert elapsed < 0.4, f"activity write waited {elapsed:.2f}s on a slow checkpoint"
    assert held_writer_mutex == [False], "the checkpoint held the in-process writer mutex"
    timing = db._last_checkpoint_timing
    assert timing["detached"] is True
    assert timing["slow"] is True
    assert any("slow WAL checkpoint" in r.getMessage() for r in caplog.records)


def test_write_timing_records_commit_phase_and_logs_without_sql(db, monkeypatch, caplog):
    monkeypatch.setattr(_checkpointing, "_SLOW_WRITE_LOG_S", 0.05)
    monkeypatch.setattr(_checkpointing, "_SLOW_WRITE_LOG_INTERVAL_S", 0.0)
    real_conn = db._conn
    db._conn = _SlowCommitConnection(real_conn, delay_s=0.08)
    try:
        with caplog.at_level(logging.WARNING, logger="hermes_state"):
            db._execute_write(
                lambda conn: conn.execute(
                    "INSERT INTO state_meta(key, value) VALUES(?, ?)",
                    ("secret-key", "TOPSECRET-VALUE"),
                )
            )
    finally:
        db._conn = real_conn

    timing = db._last_write_timing
    for key in ("site", "attempts", "wait_s", "begin_s", "fn_s", "commit_s", "total_s",
                "wal_before", "wal_after", "wal_shrank", "auto_checkpoint_pages",
                "checkpoint_active"):
        assert key in timing, f"write timing missing {key}"
    assert timing["attempts"] == 1
    assert timing["commit_s"] >= 0.06, "slow COMMIT was not attributed to the commit phase"
    assert timing["fn_s"] < timing["commit_s"]
    assert timing["wal_before"] is not None and timing["wal_after"] is not None
    lines = [r.getMessage() for r in caplog.records if "slow write" in r.getMessage()]
    assert lines, "a slow write did not emit a WARNING"
    assert "commit=" in lines[0] and "wal_bytes=" in lines[0]
    assert "TOPSECRET-VALUE" not in lines[0] and "INSERT" not in lines[0]
    assert "sessions" not in lines[0].split("slow write", 1)[1].split(":", 1)[0]


def test_writer_owner_log_names_the_active_phase(db, caplog):
    entered = threading.Event()
    release = threading.Event()

    def slow_fn(conn):
        entered.set()
        assert release.wait(5)
        conn.execute("UPDATE sessions SET title = ? WHERE id = ?", ("kept", "s"))

    writer = threading.Thread(target=lambda: db._execute_write(slow_fn), name="slow-writer")
    writer.start()
    assert entered.wait(5), "slow writer never took the writer mutex"
    try:
        with caplog.at_level(logging.WARNING, logger="hermes_state"):
            with pytest.raises(WriterMutexTimeout):
                db._write_sql(
                    "UPDATE sessions SET title = ? WHERE id = ?", ("SECRET-VALUE-REFUSED", "s"),
                    patience_s=0.05,
                )
    finally:
        release.set()
        writer.join(5)

    lines = [r.getMessage() for r in caplog.records if "writer mutex" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "slow-writer" in lines[0]
    assert "in fn for" in lines[0], lines[0]
    assert "SECRET-VALUE-REFUSED" not in lines[0] and "UPDATE" not in lines[0]
