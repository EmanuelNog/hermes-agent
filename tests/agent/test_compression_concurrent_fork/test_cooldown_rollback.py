
from ._helpers import (
    CooldownSnapshot,
    NewMessage,
    PermanentStoreError,
    ReplaceMode,
    MagicMock,
    Path,
    SimpleNamespace,
    close_storage_handles,
    _build_agent_with_db,
    _count_children,
    _wait_for_touch,
    conversation,
    copy,
    json,
    os,
    patch,
    pytest,
    raw_holder,
    seed_messages,
    seed_session,
    session_row,
    sqlite3,
    storage_handle,
    threading,
    time,
    transcript_rows,
)

@pytest.mark.parametrize("deadline_offset", [-10.0, 0.05, None])
def test_force_cancel_restores_exact_expired_or_expiring_cooldown_row(
    tmp_path: Path,
    deadline_offset: float | None,
) -> None:
    """Cancellation preserves raw cooldown columns even after their deadline."""
    from agent.auxiliary_client import AuxiliaryExplicitCancellation
    from agent.compaction.context_compressor import ContextCompressor

    db = storage_handle(tmp_path)
    session_id = f"RAW_COOLDOWN_{deadline_offset}"
    seed_session(db, session_id, "cli")
    deadline = time.time() + deadline_offset if deadline_offset is not None else None
    db.messages.restore_compression_cooldown(
        session_id,
        CooldownSnapshot(True, deadline, "expired-but-exact"),
    )
    before = db.messages.read_compression_cooldown_snapshot(session_id)

    agent = _build_agent_with_db(db, session_id, stub_compressor=False)
    compressor = agent.context_compressor
    assert isinstance(compressor, ContextCompressor)
    # A stale local persistence-failure marker must not suppress restoration
    # once the raw durable row was captured authoritatively under the lease.
    compressor._cooldown_persist_failed = True
    agent._compression_feasibility_checked = True
    messages = [{"role": "user", "content": f"m{i}"} for i in range(20)]
    real_clear = ContextCompressor._clear_compression_failure_cooldown

    def _mutate_then_cancel() -> None:
        real_clear(compressor)
        if deadline_offset is not None and deadline_offset > 0:
            assert deadline is not None
            while time.time() <= deadline:
                time.sleep(0.005)
        agent._hard_interrupt_requested.set()
        raise AuxiliaryExplicitCancellation()

    compressor._clear_compression_failure_cooldown = _mutate_then_cancel

    compressed, _prompt = agent._compress_context(
        messages,
        "sys",
        approx_tokens=120_000,
        force=True,
    )

    assert compressed is messages
    assert db.messages.read_compression_cooldown_snapshot(session_id) == before
    assert db.coordination.get_compression_lock_holder(session_id=session_id) is None

def test_exact_cooldown_restore_tolerates_a_concurrently_deleted_session(
    tmp_path: Path,
) -> None:
    """A deleted session has no cooldown state left to compensate (#106271)."""
    db = storage_handle(tmp_path)
    session_id = "COOLDOWN_ROLLBACK_DELETED_SESSION"
    seed_session(db, session_id, "cli")
    snapshot = db.messages.read_compression_cooldown_snapshot(session_id)
    assert snapshot.present is True

    assert db.sessions.delete(session_id, media_root=str(tmp_path / "media")) == (session_id,)
    db.messages.restore_compression_cooldown(session_id, snapshot)

    assert db.messages.read_compression_cooldown_snapshot(session_id) == CooldownSnapshot(False)

def test_exact_cooldown_restore_tolerates_deletion_before_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deletion after the compensating write is still an intentional no-op (#106271)."""
    db = storage_handle(tmp_path)
    session_id = "COOLDOWN_ROLLBACK_DELETE_DURING_VERIFY"
    seed_session(db, session_id, "cli")
    snapshot = db.messages.read_compression_cooldown_snapshot(session_id)
    holder = raw_holder(db)
    real_execute_write = holder._execute_write

    def _restore_then_delete(callback):
        monkeypatch.setattr(holder, "_execute_write", real_execute_write)
        result = real_execute_write(callback)
        assert db.sessions.delete(session_id, media_root=str(tmp_path / "media")) == (session_id,)
        return result

    monkeypatch.setattr(holder, "_execute_write", _restore_then_delete)
    db.messages.restore_compression_cooldown(session_id, snapshot)

    assert db.messages.read_compression_cooldown_snapshot(session_id).present is False

def test_cooldown_rollback_failure_surfaces_and_releases_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed compensating write cannot masquerade as a mutation-free cancel."""
    from agent.auxiliary_client import AuxiliaryExplicitCancellation
    from agent.compaction.context_compressor import ContextCompressor

    db = storage_handle(tmp_path)
    session_id = "COOLDOWN_ROLLBACK_WRITE_FAILURE"
    seed_session(db, session_id, "cli")
    db.messages.record_compression_cooldown(
        session_id,
        time.time() + 120.0,
        "must-restore",
    )
    agent = _build_agent_with_db(db, session_id, stub_compressor=False)
    compressor = agent.context_compressor
    assert isinstance(compressor, ContextCompressor)
    agent._compression_feasibility_checked = True
    messages = [{"role": "user", "content": f"m{i}"} for i in range(20)]
    real_clear = ContextCompressor._clear_compression_failure_cooldown

    def _mutate_then_cancel() -> None:
        real_clear(compressor)
        agent._hard_interrupt_requested.set()
        raise AuxiliaryExplicitCancellation()

    compressor._clear_compression_failure_cooldown = _mutate_then_cancel

    def _rollback_write_fails(_self, _session_id, _snapshot) -> None:
        raise sqlite3.OperationalError("forced rollback write failure")

    monkeypatch.setattr(
        type(db.messages),
        "restore_compression_cooldown",
        _rollback_write_fails,
    )

    with pytest.raises(sqlite3.OperationalError, match="forced rollback write failure"):
        agent._compress_context(
            messages,
            "sys",
            approx_tokens=120_000,
            force=True,
        )

    assert db.coordination.get_compression_lock_holder(session_id=session_id) is None

def test_exact_cooldown_restore_api_propagates_sqlite_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = storage_handle(tmp_path)
    session_id = "RAW_COOLDOWN_WRITE_FAILURE"
    seed_session(db, session_id, "test")

    def _write_fails(_callback) -> None:
        raise sqlite3.OperationalError("forced low-level write failure")

    monkeypatch.setattr(raw_holder(db), "_execute_write", _write_fails)

    with pytest.raises(PermanentStoreError, match="forced low-level write failure") as raised:
        db.messages.restore_compression_cooldown(
            session_id,
            CooldownSnapshot(True, time.time() + 10.0, "must propagate"),
        )
    assert isinstance(raised.value.__cause__, sqlite3.OperationalError)


def test_delayed_contender_adopts_unique_rotated_child(tmp_path: Path) -> None:
    """A stale agent must continue on the winner's compacted child transcript."""
    db = storage_handle(tmp_path)
    parent_sid = "STALE_PARENT"
    child_sid = "CANONICAL_CHILD"
    seed_session(db, parent_sid, "webui")
    db.sessions.end(parent_sid, "compression")
    seed_session(db, child_sid, "webui", parent_session_id=parent_sid)
    compacted = [
        {"role": "user", "content": "[CONTEXT COMPACTION] summary"},
        {"role": "assistant", "content": "compacted tail"},
    ]
    db.messages.replace_transcript(child_sid, [NewMessage.from_live(message) for message in compacted], ReplaceMode.DESTRUCTIVE)

    agent = _build_agent_with_db(db, parent_sid, engine_spec=True)
    stale_messages = [
        {"role": "user", "content": "stale"},
        {"role": "assistant", "content": "x" * 1000},
    ]
    recovered, _system_prompt = agent._compress_context(
        stale_messages, "sys", approx_tokens=120_000
    )

    assert agent.session_id == child_sid
    assert [(m["role"], m["content"]) for m in recovered] == [
        ("user", "[CONTEXT COMPACTION] summary"),
        ("assistant", "compacted tail"),
    ]
    assert agent._session_db_created is True
    assert agent._flushed_db_message_session_id == child_sid
    assert agent._last_flushed_db_idx == len(recovered)
    agent.context_compressor.compress.assert_not_called()
    lifecycle_args, lifecycle_kwargs = agent.context_compressor.on_session_start.call_args
    assert lifecycle_args == (child_sid,)
    assert lifecycle_kwargs["boundary_reason"] == "compression"
    assert lifecycle_kwargs["old_session_id"] == parent_sid
    # A context engine other than the built-in compressor gets the agent's SessionDB over db's profile.
    assert lifecycle_kwargs["session_db"] is agent._context_engine_session_db
    assert lifecycle_kwargs["session_db"].get_session(child_sid) == db.sessions.get(child_sid).as_session_row()
