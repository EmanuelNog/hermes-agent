"""Machine-local scheduler run state kept OUT of the tracked cron/jobs.json.

The config repo versions ``cron/jobs.json`` so every host shares one job-definition set, but a
job's scheduler-owned fields (``next_run_at``, ``last_run_at``, claims, streaks, counters...) are
machine-local runtime state. The scheduler writes them on every tick; keeping them in jobs.json
dirtied the committed file and forced config-sync to strip/re-attach state around every commit
and pull (chk-svqa / chk-n5va.14).

This module names the split explicitly:
  * ``jobs.json`` holds only authored/definition fields (byte-stable between edits), and
  * ``cron/jobs.runtime.json`` holds each job's runtime fields, keyed by job id.

``RUNTIME_FIELDS`` is the complement of the authored-definition schema plus structural metadata
(id, created_at, paused_reason, ...). Unknown future authored fields stay in jobs.json; runtime
fields never leak into it. Transient underscore-prefixed keys set by a single tick are runtime
too.
"""
from __future__ import annotations

import copy
from typing import Any

# Fields advanced by the scheduler / one host's runs. Mirrors scripts/cron-store-state.py STATE
# (the config-sync strip set) plus the newer retry/quota/manual-run markers.
RUNTIME_FIELDS = frozenset({
    "state",
    "next_run_at",
    "last_run_at",
    "last_status",
    "last_error",
    "last_delivery_error",
    "last_delivery_unverified",
    "last_delivery_queued",
    "last_delivery_reached_none",
    "last_delivery_reached_none_execution_id",
    "last_fire_error",
    "last_dispatch",
    "last_failure",
    "last_claim_loss",
    "failure_streak",
    "last_run_silent",
    "last_delivery",
    "fire_claim",
    "run_claim",
    "monitor_state",
    "pending_slot",
    "execution_id",
    "dispatched_at",
    "scheduled_at",
    "lateness_seconds",
    "last_output_hash",
    "last_changed_at",
    "preflight_alerted",
    "canonical_completions",
    "paused_at",
    "skip_missed_on_resume",
    "skip_missed_resumed_at",
    "manual_run_at",
    "manual_run_restore_at",
    "manual_run_prompt",
    "quota_hold_until",
    "quota_hold_cron_expr",
    "next_run_set_at",
    "claim_loss_retry",
    "unreachable_retry",
})


def _is_runtime(key: str) -> bool:
    return key in RUNTIME_FIELDS or key.startswith("_")


def split_job(job: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(definition, run_state)`` for one stored job record (deep-copied, input untouched)."""
    definition: dict[str, Any] = {}
    state: dict[str, Any] = {}
    for key, value in job.items():
        if key == "repeat":
            if isinstance(value, dict):
                definition["repeat"] = {
                    k: copy.deepcopy(v) for k, v in value.items() if k != "completed"
                }
                if "completed" in value:
                    state["repeat"] = {"completed": copy.deepcopy(value["completed"])}
            else:
                definition["repeat"] = copy.deepcopy(value)
            continue
        target = state if _is_runtime(key) else definition
        target[key] = copy.deepcopy(value)
    return definition, state


def split_jobs(jobs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Split a job list into the jobs.json definitions list and a ``{job_id: state}`` map.

    Jobs without an id keep a synthetic key so their state is still not written into jobs.json.
    """
    definitions: list[dict[str, Any]] = []
    states: dict[str, dict[str, Any]] = {}
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            definitions.append(copy.deepcopy(job))
            continue
        definition, state = split_job(job)
        definitions.append(definition)
        job_id = definition.get("id")
        key = str(job_id) if job_id not in (None, "") else f"__index_{index}"
        states[key] = state
    return definitions, states


def merge_job(definition: dict[str, Any], state: Any) -> dict[str, Any]:
    """Merge a job's runtime state into its definition.

    A runtime field explicitly present in the definition (a pre-split legacy store or a direct
    ``jobs.json`` hand edit) wins over the sidecar; the split on the next save migrates it.
    """
    merged = copy.deepcopy(definition)
    if not isinstance(state, dict):
        return merged
    for key, value in state.items():
        if key == "repeat":
            if isinstance(value, dict) and isinstance(merged.get("repeat"), dict):
                if "completed" in value and "completed" not in merged["repeat"]:
                    merged["repeat"]["completed"] = copy.deepcopy(value["completed"])
            continue
        if key not in merged:
            merged[key] = copy.deepcopy(value)
    return merged


def merge_jobs(definitions: Any, states: dict[str, dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Merge ``states`` by job id into a definitions list (non-dict entries pass through)."""
    states = states or {}
    out: list[dict[str, Any]] = []
    for index, job in enumerate(definitions if isinstance(definitions, list) else []):
        if not isinstance(job, dict):
            out.append(job)
            continue
        job_id = job.get("id")
        key = str(job_id) if job_id not in (None, "") else f"__index_{index}"
        out.append(merge_job(job, states.get(key)))
    return out
