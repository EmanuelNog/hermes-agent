"""Store-holder WAL checkpoint isolation and write-phase instrumentation.

PASSIVE checkpoints copy and fsync main-database pages (seconds on slow storage: WSL2
vhdx, a full disk, host I/O stalls). Running one on the writer connection while holding
the holder's writer mutex turned that I/O into a global writer stall; waiters with short
patience failed as in-process ``WriterMutexTimeout`` while a millisecond write was named
as the holder. The writer connection therefore never auto-checkpoints, and the periodic
PASSIVE checkpoint runs on a lazily opened detached connection — SQLite explicitly
supports PASSIVE checkpoints concurrently with writers.

This module also holds the write-phase instrumentation (mutex wait / BEGIN / fn / COMMIT
duration, WAL byte delta, checkpoint state) kept on the holder as ``_last_write_timing``
and ``_last_checkpoint_timing`` and logged rate-limited when slow.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import struct
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Optional

from persistence.sqlite._state import lockguard as _lockguard
from persistence.sqlite._state.common import stat_db_file_identity as _stat_db_file_identity
from persistence.sqlite._state.dbfile import _connect_tracked_db
from persistence.sqlite._state.write import describe_site
from sqlite_support import apply_database_pragmas, apply_durability_barriers

logger = logging.getLogger("hermes_state")

_SLOW_WRITE_LOG_S = 1.0
_SLOW_CHECKPOINT_LOG_S = 1.0
_SLOW_WRITE_LOG_INTERVAL_S = 30.0


def wal_header_damage(db_path: Path) -> Optional[str]:
    """Why the -wal header is not one SQLite wrote, or None (absent or empty WAL is fine).

    A handle that never read the damage still trusts its -shm index, so a checkpoint copies whatever
    now sits at those -wal offsets over the main file (#146297 scenario B). O(1): magic, version,
    page size and header checksum. SQLite holds no POSIX locks on -wal (they live on the main file
    and -shm), so this plain open/close cancels none of the process's locks."""
    wal_path = os.fspath(db_path) + "-wal"
    try:
        with open(wal_path, "rb") as fh:
            head = fh.read(32)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"an unreadable WAL header ({exc})"
    if not head:
        return None
    if len(head) < 32:
        return f"a truncated WAL header ({len(head)} bytes)"
    magic, version, page_size = struct.unpack(">III", head[:12])
    if (magic not in (0x377F0682, 0x377F0683) or version != 3007000
            or page_size & (page_size - 1) or not 512 <= page_size <= 65536):
        return "a WAL header SQLite did not write"
    words = struct.unpack(("<", ">")[magic & 1] + "6I", head[:24])
    s0 = s1 = 0
    for i in range(0, 6, 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    if (s0, s1) != struct.unpack(">II", head[24:32]):
        return "a WAL header with a bad checksum"
    return None


def configure_writer_autocheckpoint(holder, conn) -> None:
    """Turn off SQLite's implicit checkpoint inside COMMIT on the writer connection.

    A commit that crosses ``wal_autocheckpoint`` pages otherwise copies and fsyncs the main
    database *while the holder's writer mutex is held*; the holder's periodic PASSIVE
    checkpoint runs on a detached connection instead (see :func:`try_wal_checkpoint`)."""
    if not holder._wal_active:
        holder._writer_autocheckpoint_pages = 0
        return
    with suppress(sqlite3.Error):
        conn.execute("PRAGMA wal_autocheckpoint=0")
    try:
        row = conn.execute("PRAGMA wal_autocheckpoint").fetchone()
        holder._writer_autocheckpoint_pages = int(row[0]) if row and row[0] is not None else -1
    except (sqlite3.Error, TypeError, ValueError):
        holder._writer_autocheckpoint_pages = -1


def wal_file_size(holder) -> Optional[int]:
    """WAL file size in bytes (None when not WAL or absent); cheap instrumentation helper."""
    if not holder._wal_active:
        return None
    try:
        return os.stat(str(holder.db_path) + "-wal").st_size
    except OSError:
        return None


def set_writer_phase(holder, phase: str) -> float:
    """Mark the phase the writer mutex is currently held for (surfaced in owner logs)."""
    now = time.monotonic()
    holder._writer_phase = phase
    holder._writer_phase_since = now
    return now


def record_write_timing(holder, site, *, attempts: int, wait_s: float, begin_s: float,
                        fn_s: float, commit_s: float, total_s: float,
                        wal_before: Optional[int], wal_after: Optional[int]) -> None:
    """Store the last write's phase timings and warn (rate-limited) on a slow one.

    The log carries code locations and timings only — never SQL, bound parameters or
    frame locals. ``wal_shrank``/``auto_checkpoint_pages`` make a checkpoint that ran
    inside COMMIT visible after the fact."""
    wal_shrank = (
        wal_before is not None and wal_after is not None and wal_after < wal_before
    )
    timing = {
        "site": describe_site(site), "attempts": attempts,
        "wait_s": wait_s, "begin_s": begin_s, "fn_s": fn_s, "commit_s": commit_s,
        "total_s": total_s, "wal_before": wal_before, "wal_after": wal_after,
        "wal_shrank": wal_shrank,
        "auto_checkpoint_pages": holder._writer_autocheckpoint_pages,
        "checkpoint_active": holder._checkpoint_active,
    }
    holder._last_write_timing = timing
    if not (
        commit_s >= _SLOW_WRITE_LOG_S or fn_s >= _SLOW_WRITE_LOG_S
        or total_s >= _SLOW_WRITE_LOG_S
    ):
        return
    now = time.monotonic()
    if (holder._slow_write_logged_at
            and now - holder._slow_write_logged_at < _SLOW_WRITE_LOG_INTERVAL_S):
        return
    holder._slow_write_logged_at = now
    logger.warning(
        "state.db slow write %s -> %s: total=%.2fs (mutex_wait=%.2fs begin=%.2fs "
        "fn=%.2fs commit=%.2fs) wal_bytes=%s->%s auto_checkpoint_pages=%s "
        "checkpoint_active=%s attempts=%d",
        holder.db_path, timing["site"], total_s, wait_s, begin_s, fn_s, commit_s,
        wal_before, wal_after, holder._writer_autocheckpoint_pages,
        holder._checkpoint_active, attempts,
    )


def close_checkpoint_conn(holder) -> None:
    """Close the detached checkpoint connection (caller holds ``_checkpoint_lock``)."""
    conn, holder._checkpoint_conn = holder._checkpoint_conn, None
    holder._checkpoint_conn_identity = None
    if conn is not None:
        holder._close_connection_quietly(conn)


def checkpoint_connection_for_current_file(holder) -> Optional[sqlite3.Connection]:
    """Lazily open/reuse the detached PASSIVE-checkpoint connection (caller holds
    ``_checkpoint_lock``). It is never a transaction writer: only SQLite's checkpoint
    runs through it, so it never competes for the in-process writer mutex."""
    ident = holder._db_file_identity
    if ident is None:
        return None
    if holder._checkpoint_conn is not None:
        if holder._checkpoint_conn_identity == ident:
            return holder._checkpoint_conn
        close_checkpoint_conn(holder)
    try:
        conn = _connect_tracked_db(
            str(holder.db_path), tracking_path=holder.db_path,
            check_same_thread=False, timeout=1.0, isolation_level=None,
        )
    except sqlite3.Error as exc:
        logger.warning("WAL checkpoint connection unavailable for %s: %s", holder.db_path, exc)
        return None
    try:
        conn.row_factory = sqlite3.Row
        apply_durability_barriers(conn)
        apply_database_pragmas(conn, db_label="state.db")
        conn.execute("PRAGMA busy_timeout=1000")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    except BaseException:
        holder._close_connection_quietly(conn)
        raise
    holder._checkpoint_conn = conn
    holder._checkpoint_conn_identity = ident
    return conn


def _detached_supported(holder) -> bool:
    return (
        holder._wal_active and not holder.read_only
        and isinstance(holder._conn, sqlite3.Connection)
    )


def _run_detached_checkpoint(holder):
    if holder._wal_lock_guard:
        _lockguard.hold(holder.db_path, holder._wal_lock_guard)  # a -shm minted after open
    current_identity = _stat_db_file_identity(holder.db_path)
    if (holder._db_file_identity is not None
            and current_identity != holder._db_file_identity):
        logger.warning(
            "WAL checkpoint (PASSIVE) skipped for %s: the database file was replaced",
            holder.db_path,
        )
        return None
    conn = checkpoint_connection_for_current_file(holder)
    if conn is None:
        return None
    return holder._execute_passive_checkpoint(conn)


def _run_writer_connection_checkpoint(holder, lock_timeout: float):
    """Legacy/test-double path: serialize on the writer mutex as before."""
    if not holder._lock.acquire(timeout=lock_timeout):
        logger.debug("WAL checkpoint (PASSIVE) skipped: the writer mutex stayed busy")
        return None
    try:
        if holder._conn is None:
            return None
        if holder._wal_lock_guard:
            _lockguard.hold(holder.db_path, holder._wal_lock_guard)
        return holder._execute_passive_checkpoint(holder._conn)
    finally:
        holder._lock.release()


def _finish_checkpoint(holder, started: float, detached: bool, result) -> None:
    elapsed = time.monotonic() - started
    holder._checkpoint_active = False
    holder._last_checkpoint_timing = {
        "seconds": elapsed, "detached": detached,
        "busy": result[0] if result else None,
        "wal_frames": result[1] if result else None,
        "checkpointed_frames": result[2] if result else None,
        "slow": elapsed >= _SLOW_CHECKPOINT_LOG_S,
    }
    if elapsed >= _SLOW_CHECKPOINT_LOG_S:
        now = time.monotonic()
        if (not holder._slow_checkpoint_logged_at
                or now - holder._slow_checkpoint_logged_at >= _SLOW_WRITE_LOG_INTERVAL_S):
            holder._slow_checkpoint_logged_at = now
            logger.warning(
                "state.db slow WAL checkpoint %s: %.2fs detached=%s busy=%s "
                "frames=%s checkpointed=%s",
                holder.db_path, elapsed, detached,
                holder._last_checkpoint_timing["busy"],
                holder._last_checkpoint_timing["wal_frames"],
                holder._last_checkpoint_timing["checkpointed_frames"],
            )
    holder._checkpoint_lock.release()


def try_wal_checkpoint(holder, *, lock_timeout: float) -> None:
    """Best-effort PASSIVE WAL checkpoint; never raises. PASSIVE never blocks writers;
    TRUNCATE corrupted B-trees on 65K+ page databases under exclusive-lock I/O pressure.

    Previous TRUNCATE strategy caused B-tree corruption on large databases (65K+ pages) due to the
    exclusive-lock I/O pressure from checkpointing thousands of frames at once (issue #45383).
    """
    if holder._quarantine_reason() is not None:
        return
    if not holder._checkpoint_lock.acquire(timeout=lock_timeout):
        logger.debug("WAL checkpoint (PASSIVE) skipped: another checkpoint is in flight")
        return
    started = time.monotonic()
    holder._checkpoint_active = True
    detached = False
    result = None
    try:
        if holder._checkpoint_closed or holder._conn is None:
            return  # closed underneath the timer: nothing to checkpoint, nothing to re-guard
        damage = wal_header_damage(holder.db_path)
        if damage is not None:
            logger.warning(
                "WAL checkpoint (PASSIVE) skipped for %s: %s", holder.db_path, damage
            )
            return
        detached = _detached_supported(holder)
        if detached:
            result = _run_detached_checkpoint(holder)
        else:
            result = _run_writer_connection_checkpoint(holder, lock_timeout)
        if result and result[1] > 0:
            logger.debug("WAL checkpoint: %d/%d pages checkpointed", result[2], result[1])
    except Exception as exc:  # health: allow BLE001 -- a failed checkpoint is logged; the write has committed
        logger.warning("WAL checkpoint (PASSIVE) failed: %s", exc)
    finally:
        _finish_checkpoint(holder, started, detached, result)
