"""A deterministic fallback summary must not survive ``abort_on_summary_failure=true``.

The flag's documented contract (``context_compressor.py`` near ``DETERMINISTIC_SUMMARY_ROUTE``) is that
the owner can refuse degraded summaries outright. Two paths reached ``_fallback_summary_for_window``
without consulting it: the pre-LLM feasibility skip and the benched-model streak skip. Both are
"deterministic message dropping" — the static anchor-extraction summary — and an owner who asked for
"abort rather than degrade" must get the transcript back unchanged instead.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from agent.compaction.context_compressor import SUMMARY_PREFIX
from tests.fixtures.storage_seed import seed_session
from tests.gateway.fixtures.storage_handles import storage_handle


def _make_agent(tmp_path):
    db = storage_handle(Path(tmp_path) / "home-abort")
    session_id = "ABORT_REFUSES_DETERMINISTIC"
    seed_session(db, session_id, "cli")
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
        from run_agent import AIAgent

        agent = AIAgent(
            api_key="test-key", base_url="https://openrouter.ai/api/v1", model="test/model", quiet_mode=True,
            persistence=db, session_id=session_id, skip_context_files=True, skip_memory=True,
        )
    agent._compression_feasibility_checked = True
    agent.compression_in_place = True
    agent._cached_system_prompt = "sys"
    return agent


def _transcript():
    """Large transcript, small compactable middle.

    The skip needs ``middle_tokens < 10% of threshold_tokens`` (10 000 of 100 000 here), while the whole
    transcript must stay well above the static fallback's own size or the ``would_grow`` guard fires and
    the flag is never consulted.
    """
    big = "lorem ipsum " * 2_000        # ~8k tokens
    mid = "middle note " * 333          # ~1.3k tokens each: 6 x 1.3k = 8k, under the 10% skip bar
    tail = "lorem ipsum " * 250         # ~1k tokens
    messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": big} for i in range(3)]
    messages += [{"role": "user" if i % 2 == 0 else "assistant", "content": mid} for i in range(6)]
    messages += [{"role": "user" if i % 2 == 0 else "assistant", "content": tail} for i in range(20)]
    return messages


def _summary_rows(messages):
    """The LLM summary uses SUMMARY_PREFIX; the deterministic handoff writes a '[PRIOR CONTEXT' marker."""
    prefixes = (SUMMARY_PREFIX, "[PRIOR CONTEXT")
    return [m for m in messages if isinstance(m.get("content"), str) and m["content"].startswith(prefixes)]


def test_abort_flag_refuses_the_deterministic_fallback(tmp_path):
    agent = _make_agent(tmp_path)
    compressor = agent.context_compressor
    compressor.threshold_tokens = 100_000          # middle of ~6 tokens is far below 10% => feasibility skip
    compressor._ineffective_compression_count = 1   # the skip only arms after an ineffective strike
    compressor.abort_on_summary_failure = True
    live = _transcript()

    with patch("agent.compaction.context_compressor.call_llm", side_effect=AssertionError("no LLM call may be made")), \
            patch.object(type(compressor), "_feasibility_skip", lambda self, *a, **k: True):
        out, _ = agent._compress_context(live, "sys", approx_tokens=400_000)

    assert out is live, "the transcript must come back untouched, not replaced by a deterministic summary"
    assert _summary_rows(out) == [], "no static fallback summary may be committed when the owner refused it"
    assert compressor._last_summary_fallback_used is False


def test_without_the_flag_the_deterministic_fallback_still_commits(tmp_path):
    """The control: same skip, default flag — the static summary commits as the handoff."""
    agent = _make_agent(tmp_path)
    compressor = agent.context_compressor
    compressor.threshold_tokens = 100_000
    compressor._ineffective_compression_count = 1
    compressor.abort_on_summary_failure = False
    live = _transcript()

    with patch("agent.compaction.context_compressor.call_llm", side_effect=AssertionError("no LLM call may be made")), \
            patch.object(type(compressor), "_feasibility_skip", lambda self, *a, **k: True):
        out, _ = agent._compress_context(live, "sys", approx_tokens=400_000)

    assert out is not live and len(_summary_rows(out)) == 1, "default behaviour keeps the deterministic handoff"
