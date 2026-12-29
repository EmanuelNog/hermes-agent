"""Regression: prevent transcript fork when two paths compress the same session_id.

Damien's incident (Discord, 2026-05-28): a long Hermes session in a Discord
gateway hit the compression threshold at the end of a turn.  The parent agent
finished delivering the response and ``conversation_loop.py`` fired
``_spawn_background_review(...)`` — which builds a forked ``AIAgent`` that
inherits ``agent.session_id`` (see ``agent/background_review.py``::
``review_agent.session_id = agent.session_id``).  Roughly two seconds later
a synthetic ``Background process proc_… completed`` event arrived and
started a fresh turn on the same parent ``session_id`` (still cached in the
gateway's ``SessionEntry``).  Both paths hit preflight compression on the
same parent transcript and called ``_compress_context`` concurrently.  Each
ended the parent and created its own CHILD session in ``state.db``, both
parented to the same old id.  The gateway's ``SessionEntry`` only caught one
rotation; the other child became an orphan that silently accumulated writes.

Repro shape on Damien's machine:

  parent 20260527_234659_e65f0e  ended_at=set  end_reason='compression'
  child  20260528_113619_fc80e1  parent=20260527_234659_e65f0e  (in SessionEntry)
  child  <orphan>                parent=20260527_234659_e65f0e  (silent writes)

This regression simulates the two concurrent ``compress_context`` calls
against a shared ``state.db`` and asserts that the per-session compression
lock serializes them.  Compaction now always runs in place (same session id),
so neither path may mint a child session and both stay on the shared id.
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from persistence.conversation.messages import CooldownSnapshot, NewMessage, ReplaceMode
from persistence.core.errors import PermanentStoreError
from tests.fixtures.storage_holder import raw_holder
from tests.fixtures.storage_read import conversation, session_row, transcript_rows
from tests.fixtures.storage_seed import seed_messages, seed_session
from tests.gateway.fixtures.storage_handles import close_storage_handles, storage_handle

def _build_agent_with_db(
    db,
    session_id: str,
    *,
    stub_compressor: bool = True,
    engine_spec: bool = False,
):
    """Build an AIAgent that's wired to ``db`` and pinned to ``session_id``. ``engine_spec`` makes the stub a
    ``ContextEngine`` (a plugin engine), which compaction requires before it calls the engine's session hook."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
        from run_agent import AIAgent

        agent = AIAgent(
            api_key="test-key",
            base_url="https://openrouter.ai/api/v1",
            model="test/model",
            quiet_mode=True,
            persistence=db,
            session_id=session_id,
            skip_context_files=True,
            skip_memory=True,
        )

    # Stub the compressor so it returns deterministic output and DOESN'T make
    # an LLM call.  Sleep inside compress() so the two threads' compactions
    # actually overlap — without that the OS could happen to serialize them
    # and hide the bug.
    if not stub_compressor:
        return agent

    if engine_spec:
        from agent.context_engine import ContextEngine

        compressor = MagicMock(spec=ContextEngine)
    else:
        compressor = MagicMock()

    def _compress_with_overlap(*_a, **_kw):
        time.sleep(0.15)
        return [
            {"role": "user", "content": "[CONTEXT COMPACTION] summary"},
            {"role": "user", "content": "tail"},
        ]

    compressor.compress.side_effect = _compress_with_overlap
    compressor.compression_count = 1
    compressor.last_prompt_tokens = 0
    compressor.last_completion_tokens = 0
    compressor._last_summary_error = None
    compressor._last_compress_aborted = False
    compressor._last_aux_model_failure_model = None
    compressor._last_aux_model_failure_error = None
    agent.context_compressor = compressor
    # The compressor is a stub — the one-time compression-model feasibility
    # probe would resolve a REAL auxiliary provider (credential pools, live
    # token exchanges over the network on some dev machines). That makes the
    # first _compress_context call in a test nondeterministically slow (>2s)
    # and flakes event-based timing assertions. Mark it done: these tests
    # exercise locking/fencing, never aux-model feasibility.
    agent._compression_feasibility_checked = True
    return agent

def _count_children(db, parent_sid: str) -> int:
    """Count rows in state.db whose parent_session_id == parent_sid."""
    with raw_holder(db)._read_ctx() as conn:
        rows = conn.execute(
            "SELECT id FROM sessions WHERE parent_session_id = ?",
            (parent_sid,),
        ).fetchall()
    return len(rows)

def _wait_for_touch(touch_calls: list[str], value: str, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value in touch_calls:
            return
        time.sleep(0.01)
    pytest.fail(f"Timed out waiting for touch activity {value!r}; calls={touch_calls!r}")


__all__ = [
    "CooldownSnapshot",
    "MagicMock",
    "NewMessage",
    "Path",
    "PermanentStoreError",
    "ReplaceMode",
    "SimpleNamespace",
    "_build_agent_with_db",
    "_count_children",
    "_wait_for_touch",
    "close_storage_handles",
    "conversation",
    "copy",
    "json",
    "os",
    "patch",
    "pytest",
    "raw_holder",
    "seed_messages",
    "seed_session",
    "session_row",
    "sqlite3",
    "storage_handle",
    "threading",
    "time",
    "transcript_rows",
]
