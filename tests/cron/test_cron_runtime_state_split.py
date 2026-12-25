"""cron/jobs.json holds shared DEFINITIONS only; scheduler run state lives in the
machine-local ``cron/jobs.runtime.json`` sidecar (chk-svqa).

The config repo versions jobs.json across hosts, while next_run_at/last_run_at/claims/streaks
are per-machine. Keeping run state out of jobs.json means a scheduler tick leaves the tracked
file byte-identical (and untouched on disk), and loading transparently merges the sidecar back.
"""
from __future__ import annotations

import json

import pytest

from cron.jobs import create_job, get_job, load_jobs, mark_job_run, save_jobs, update_job

RUNTIME_KEYS = (
    "next_run_at", "last_run_at", "last_status", "last_error", "last_dispatch",
    "failure_streak", "fire_claim", "state", "paused_at", "monitor_state",
)


def _store(hermes_home):
    cron = hermes_home / "cron"
    return cron / "jobs.json", cron / "jobs.runtime.json"


def test_jobs_json_is_definitions_only_and_sidecar_restores_runtime_state(hermes_home):
    job = create_job(prompt="watch", schedule="every 1h", name="watch")
    jobs_file, runtime_file = _store(hermes_home)

    raw = json.loads(jobs_file.read_text(encoding="utf-8"))
    stored = raw["jobs"][0]
    for key in RUNTIME_KEYS:
        assert key not in stored, f"runtime field {key} leaked into tracked jobs.json"
    assert stored["id"] == job["id"]
    assert stored["name"] == "watch"
    assert "completed" not in stored["repeat"]
    assert "updated_at" not in raw

    state = json.loads(runtime_file.read_text(encoding="utf-8"))["jobs"][job["id"]]
    assert state["next_run_at"] == job["next_run_at"]
    assert state["state"] == "scheduled"
    assert state["repeat"]["completed"] == 0

    loaded = get_job(job["id"])
    assert loaded["next_run_at"] == job["next_run_at"]
    assert loaded["last_run_at"] is None
    assert loaded["repeat"]["completed"] == 0


def test_runtime_only_save_leaves_tracked_jobs_json_untouched(hermes_home):
    job = create_job(prompt="watch", schedule="every 1h", name="watch")
    jobs_file, runtime_file = _store(hermes_home)
    before_bytes = jobs_file.read_bytes()
    before_stat = jobs_file.stat()
    before_sidecar = runtime_file.read_text(encoding="utf-8")

    assert mark_job_run(job["id"], success=True) is True

    assert jobs_file.read_bytes() == before_bytes
    assert jobs_file.stat().st_mtime_ns == before_stat.st_mtime_ns
    assert jobs_file.stat().st_ino == before_stat.st_ino
    assert runtime_file.read_text(encoding="utf-8") != before_sidecar

    loaded = get_job(job["id"])
    assert loaded["last_status"] == "ok"
    assert loaded["last_run_at"] is not None
    assert loaded["repeat"]["completed"] == 1


def test_definition_edit_rewrites_jobs_json_and_keeps_run_state(hermes_home):
    job = create_job(prompt="watch", schedule="every 1h", name="watch")
    mark_job_run(job["id"], success=True)
    jobs_file, _runtime_file = _store(hermes_home)

    updated = update_job(job["id"], {"name": "renamed"})
    assert updated["name"] == "renamed"
    raw = json.loads(jobs_file.read_text(encoding="utf-8"))
    assert raw["jobs"][0]["name"] == "renamed"
    assert "last_run_at" not in raw["jobs"][0]

    loaded = get_job(job["id"])
    assert loaded["name"] == "renamed"
    assert loaded["last_run_at"] == updated["last_run_at"]
    assert loaded["repeat"]["completed"] == 1


def test_hand_edited_runtime_field_in_jobs_json_wins_and_migrates(hermes_home):
    job = create_job(prompt="watch", schedule="every 1h", name="watch")
    jobs_file, runtime_file = _store(hermes_home)
    raw = json.loads(jobs_file.read_text(encoding="utf-8"))
    raw["jobs"][0]["next_run_at"] = "2031-01-02T03:04:05+00:00"
    raw["jobs"][0]["repeat"]["completed"] = 7
    jobs_file.write_text(json.dumps(raw), encoding="utf-8")

    loaded = get_job(job["id"])
    assert loaded["next_run_at"] == "2031-01-02T03:04:05+00:00"
    assert loaded["repeat"]["completed"] == 7

    save_jobs(load_jobs())
    cleaned = json.loads(jobs_file.read_text(encoding="utf-8"))
    assert "next_run_at" not in cleaned["jobs"][0]
    assert "completed" not in cleaned["jobs"][0]["repeat"]
    state = json.loads(runtime_file.read_text(encoding="utf-8"))["jobs"][job["id"]]
    assert state["next_run_at"] == "2031-01-02T03:04:05+00:00"
    assert state["repeat"]["completed"] == 7


def test_paused_runtime_state_roundtrips_and_corrupt_sidecar_is_tolerated(hermes_home):
    job = create_job(prompt="watch", schedule="every 1h", name="paused", paused=True)
    jobs_file, runtime_file = _store(hermes_home)
    raw = json.loads(jobs_file.read_text(encoding="utf-8"))
    assert "state" not in raw["jobs"][0]
    assert "paused_at" not in raw["jobs"][0]
    assert raw["jobs"][0]["paused_reason"]
    loaded = load_jobs()[0]
    assert loaded["state"] == "paused"
    assert loaded["paused_at"] is not None

    runtime_file.write_text("{not json", encoding="utf-8")
    after = load_jobs()
    assert [j["id"] for j in after] == [job["id"]]
    # Next save rewrites a valid sidecar and keeps definitions clean.
    save_jobs(after)
    state = json.loads(runtime_file.read_text(encoding="utf-8"))["jobs"][job["id"]]
    assert isinstance(state, dict)
    raw = json.loads(jobs_file.read_text(encoding="utf-8"))
    assert "state" not in raw["jobs"][0]
