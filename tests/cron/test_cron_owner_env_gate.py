"""Scheduler-level machine ownership gate: per-job ``owner_env`` (chk-j3si.176.18).

The config repo's ``cron/jobs.json`` is shared by pc1 and pc2. Wrappers and prompts gate their
own side effects, but the durable second gate is the scheduler itself: a job may declare the
host ``HERMES_ENV`` token(s) allowed to run it, and a scheduler tick on any other host skips the
due occurrence — with a log line — BEFORE a script or prompt is dispatched.

Contract pinned here:
* matching token(s) run; mismatch skips and logs; a job without ``owner_env`` is ungated;
* an unset host ``HERMES_ENV`` fails closed (a typo/missing .env never silently runs a foreign
  job), and the scheduler resolves HERMES_ENV from ``$HERMES_HOME/.env`` like the cron wrappers
  because a gateway/systemd launch does not export it;
* the skipped slot is consumed (recurring advances to its next occurrence, one-shot retires
  locally as completed) so a foreign job does not re-log on every tick and is never deleted;
* ``create_job``/``update_job``/``merge_job_definition`` carry ``owner_env`` as a definition.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest

from cron import jobs as cronjobs
from cron.jobs import create_job, get_due_jobs, get_job, load_jobs, save_jobs, update_job

FIXED_NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
PC1 = "pc1-notebook-linux-native"
PC2 = "pc2-wsl"


@pytest.fixture
def cron_env(tmp_path, monkeypatch):
    """Isolated HERMES_HOME/store + pinned clock, with HERMES_ENV unset."""
    home = tmp_path / "home"
    (home / "cron").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_ENV", raising=False)
    monkeypatch.setattr(cronjobs, "CRON_DIR", home / "cron")
    monkeypatch.setattr(cronjobs, "JOBS_FILE", home / "cron" / "jobs.json")
    monkeypatch.setattr(cronjobs, "OUTPUT_DIR", home / "cron" / "output")
    clock = {"now": FIXED_NOW}
    monkeypatch.setattr(cronjobs, "_hermes_now", lambda: clock["now"])
    return home, clock


def _make_due_job(*, name="owned", owner_env=PC1, schedule="every 5m", kind="recurring"):
    """Create a real stored job whose next_run_at is due at FIXED_NOW."""
    created = create_job(prompt="x", schedule=schedule, name=name)
    records = load_jobs()
    for record in records:
        if record["id"] != created["id"]:
            continue
        if owner_env is not None:
            record["owner_env"] = owner_env
        if kind == "once":
            record["schedule"] = {"kind": "once", "run_at": FIXED_NOW.isoformat(),
                                  "display": "once"}
            record["repeat"] = {"times": 1, "completed": 0}
        record["next_run_at"] = (FIXED_NOW - timedelta(seconds=5)).isoformat()
    save_jobs(records)
    return created["id"]


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


# --- pure gate -----------------------------------------------------------------------------


def test_owner_env_refusal_accepts_matching_token_and_list():
    from cron.occurrences import owner_env_refusal

    assert owner_env_refusal({"id": "j"}, current=PC2) is None  # ungated
    assert owner_env_refusal({"id": "j", "owner_env": PC1}, current=PC1) is None
    assert owner_env_refusal({"id": "j", "owner_env": [PC1, PC2]}, current=PC2) is None
    assert owner_env_refusal({"id": "j", "owner_env": " " + PC1 + " "}, current=PC1) is None


def test_owner_env_refusal_reports_mismatch_unset_and_malformed():
    from cron.occurrences import owner_env_refusal

    mismatch = owner_env_refusal({"id": "j", "owner_env": PC1}, current=PC2)
    assert mismatch and "owner_env" in mismatch and PC1 in mismatch and PC2 in mismatch

    unset = owner_env_refusal({"id": "j", "owner_env": PC1}, current="")
    assert unset and "owner_env" in unset and "unset" in unset

    for bad in ("", "   ", [], [None], {"HERMES_ENV": PC1}, 3):
        refusal = owner_env_refusal({"id": "j", "owner_env": bad}, current=PC1)
        assert refusal, f"malformed owner_env {bad!r} must fail closed"
        assert "owner_env" in refusal

    assert owner_env_refusal({"id": "j", "owner_env": None}, current=PC2) is None


def test_scheduler_reads_hermes_env_from_dotenv_when_process_env_is_unset(cron_env, monkeypatch):
    home, _ = cron_env
    from cron.occurrences import scheduler_owner_env

    assert scheduler_owner_env() == ""
    (home / ".env").write_text(f"HERMES_ENV={PC2}\nOTHER=1\n", encoding="utf-8")
    assert scheduler_owner_env() == PC2

    monkeypatch.setenv("HERMES_ENV", PC1)
    assert scheduler_owner_env() == PC1  # explicit process env wins over the file


# --- due scan / tick -----------------------------------------------------------------------


def test_pc2_tick_skips_pc1_owned_job_before_script_or_prompt_runs(cron_env, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_ENV", PC2)
    job_id = _make_due_job(owner_env=PC1)
    ran = []
    from cron import scheduler

    monkeypatch.setattr(scheduler, "run_one_job", lambda job, **kw: ran.append(job["id"]) or True)
    monkeypatch.setattr(scheduler, "_should_yield_tick_to_fresh_gateway", lambda: None)
    monkeypatch.setattr(scheduler, "_sweep_mcp_orphans", lambda: None)

    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        result = scheduler.tick(verbose=False, sync=True)

    assert result == 0
    assert ran == []
    messages = _warnings(caplog)
    assert any("skipped" in m and "owner_env" in m and job_id in m
               and PC1 in m and PC2 in m for m in messages), messages
    stored = get_job(job_id)
    assert stored["next_run_at"] and stored["next_run_at"] > FIXED_NOW.isoformat()

    # The consumed occurrence is not re-scanned/re-logged on the next tick.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        assert get_due_jobs() == []
    assert _warnings(caplog) == []


def test_matching_owner_job_is_due(cron_env, monkeypatch):
    monkeypatch.setenv("HERMES_ENV", PC1)
    job_id = _make_due_job(owner_env=PC1)
    assert [job["id"] for job in get_due_jobs()] == [job_id]


def test_job_without_owner_env_is_ungated(cron_env, monkeypatch):
    monkeypatch.setenv("HERMES_ENV", PC2)
    job_id = _make_due_job(owner_env=None)
    assert [job["id"] for job in get_due_jobs()] == [job_id]


def test_multi_host_owner_env_runs_on_either_host(cron_env, monkeypatch):
    for host in (PC1, PC2):
        monkeypatch.setenv("HERMES_ENV", host)
        job_id = _make_due_job(name=f"shared-{host}", owner_env=[PC1, PC2])
        assert job_id in [job["id"] for job in get_due_jobs()]


def test_unset_hermes_env_fails_closed_until_dotenv_names_the_host(cron_env, monkeypatch, caplog):
    home, _ = cron_env
    job_id = _make_due_job(owner_env=PC1)
    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        assert get_due_jobs() == []
    assert any("skipped" in m and "HERMES_ENV is unset" in m for m in _warnings(caplog))

    # Next scheduled slot, the host .env names pc1: it runs (the scheduler self-sources like wrappers).
    records = load_jobs()
    for record in records:
        if record["id"] == job_id:
            record["next_run_at"] = (FIXED_NOW - timedelta(seconds=5)).isoformat()
    save_jobs(records)
    (home / ".env").write_text(f"HERMES_ENV={PC1}\n", encoding="utf-8")
    assert [job["id"] for job in get_due_jobs()] == [job_id]


def test_foreign_one_shot_is_consumed_locally_not_left_due(cron_env, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_ENV", PC2)
    job_id = _make_due_job(owner_env=PC1, kind="once")
    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        assert get_due_jobs() == []
    assert get_job(job_id)["state"] == "completed"
    assert get_job(job_id)["next_run_at"] is None
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        assert get_due_jobs() == []
    assert _warnings(caplog) == []


def test_foreign_run_now_trigger_is_skipped_and_restores_the_saved_slot(cron_env, monkeypatch, caplog):
    from cron.jobs import trigger_job

    monkeypatch.setenv("HERMES_ENV", PC2)
    job_id = _make_due_job(owner_env=PC1)
    slot = get_job(job_id)["next_run_at"]
    trigger_job(job_id)
    with caplog.at_level(logging.WARNING, logger="cron.jobs"):
        assert get_due_jobs() == []
    assert any("skipped" in m and "owner_env" in m for m in _warnings(caplog))
    after = get_job(job_id)
    assert after["next_run_at"] == slot
    assert not any(k in after for k in ("manual_run_at", "manual_run_restore_at", "manual_run_prompt"))


# --- definition plumbing -------------------------------------------------------------------


def test_create_update_and_definition_merge_carry_owner_env(cron_env):
    job = create_job(prompt="x", schedule="every 5m", owner_env=f"  {PC1}  ")
    assert job["owner_env"] == PC1
    updated = update_job(job["id"], {"owner_env": [PC1, PC2]})
    assert updated["owner_env"] == [PC1, PC2]
    with pytest.raises(ValueError, match="owner_env"):
        update_job(job["id"], {"owner_env": "  "})
    with pytest.raises(ValueError, match="owner_env"):
        create_job(prompt="x", schedule="every 5m", owner_env=[])

    from cron.job_definition import merge_job_definition

    local = {k: v for k, v in get_job(job["id"]).items() if k != "owner_env"}
    merged = merge_job_definition(local, {**local, "owner_env": [PC1, PC2]})
    assert merged["owner_env"] == [PC1, PC2]
