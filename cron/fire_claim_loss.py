"""Fire-claim loss: a restart-safe worker keeps its claim across a gateway restart, and a
discarded result is visible as an incident (#136188).

``claim_job_for_fire`` stamps ``fire_claim.by`` with the dispatching gateway's ``host:pid``. The
restart-safe worker outlives that gateway by design, so once the gateway restarts,
``_claim_owner_is_dead`` would see a dead pid and let the replacement gateway re-fire the job
while the worker is still running it (the worker's result is then discarded). The adopting worker
therefore records itself in ``fire_claim.adopted_by``: liveness follows the worker, while ``by``,
the CAS token every heartbeat, fence and owner-fenced terminal write keys on, stays unchanged.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Optional

from cron.cancellation import finish_lost_execution
from cron.jobs import _hermes_now, _machine_id, _under_fire_fence, _with_job, save_jobs

logger = logging.getLogger(__name__)


def capture_fire_claim(job_id: str) -> Any:
    """Snapshot the stored ``fire_claim`` row for *job_id* (the evidence for a loss).

    Read under the jobs lock via ``get_job``; returns a deep copy so callers can log or
    store the exact claim row (owner token, adoption stamp, slot) seen at the failure
    instant, or ``None`` when the job/claim is absent.
    """
    from cron.jobs import get_job

    try:
        job = get_job(str(job_id))
    except Exception:
        logger.debug("Job '%s': could not read fire_claim row for diagnostics", job_id,
                     exc_info=True)
        return None
    if not isinstance(job, dict):
        return None
    claim = job.get("fire_claim")
    return copy.deepcopy(claim) if isinstance(claim, dict) else None


def record_lost_claim_status(
    job: dict[str, Any], error: str, *, expected_owner: Optional[str] = None,
    execution_id: Optional[str] = None,
) -> Any:
    """Record a lost fire claim on the job's own record, even when another owner holds it.

    A discarded run used to leave only an executions row and an incident; ``jobs.json``
    still showed the previous ``last_status=ok``/``last_run_at``, so a silently skipped
    scheduled occurrence was invisible to status readers. The owner-fenced terminal
    write (``mark_job_run(expected_fire_owner=...)``) cannot land after the claim moves,
    so this narrow bookkeeping write records ``last_status=failed`` + the error and
    captures the observed ``fire_claim`` row at the failure instant. It deliberately
    does not clear or replace that claim (a replacement run may own it), re-arm the
    schedule (``_rearm_discarded_occurrence`` does that), or touch repeat counters.
    """
    from cron.jobs_error_text import sanitize_persisted_error

    job_id = str(job.get("id") or "")
    if not job_id:
        return None
    detail = sanitize_persisted_error(error) or str(error or "Fire claim ownership lost")
    now = _hermes_now().isoformat()

    def apply(_jobs, _i, stored):
        claim = stored.get("fire_claim")
        observed = copy.deepcopy(claim) if isinstance(claim, dict) else None
        stored["last_run_at"] = now
        stored["last_status"] = "failed"
        stored["last_error"] = detail
        stored["last_failure"] = {"at": now, "detail": detail}
        stored["failure_streak"] = int(stored.get("failure_streak") or 0) + 1
        stored["last_claim_loss"] = {
            "at": now,
            "error": detail,
            "expected_owner": expected_owner,
            "observed_claim": observed,
            "execution_id": execution_id,
        }
        save_jobs(_jobs)
        return observed

    try:
        return _with_job(job_id, apply, None)
    except Exception:
        logger.warning("Job '%s': could not record lost fire claim on the job record", job_id,
                       exc_info=True)
        return None


def adopt_fire_claim_owner(job_id: str, *, expected_owner: str) -> bool:
    """Stamp this worker's machine id into the claim; True iff *expected_owner* still holds it.

    A claim a replacement gateway already re-took fails the CAS and is never adopted back
    (fail closed: at-most-once wins). Adoption also refreshes ``at``."""
    def apply(jobs, _i, job):
        claim = job.get("fire_claim")
        if not isinstance(claim, dict) or claim.get("by") != expected_owner:
            return False
        claim["at"] = _hermes_now().isoformat()
        claim["adopted_by"] = _machine_id()
        save_jobs(jobs)
        return True

    return _under_fire_fence(job_id, lambda: _with_job(job_id, apply, False))


def adopt_worker_fire_claim(job: dict[str, Any], execution_id: str) -> bool:
    """Carry the dispatched fire claim into this worker before any side effect.

    False (and the adopted execution closed as a claim loss) when the claim moved to another
    owner between dispatch and adoption; the worker must not run then. A job without a fire
    claim has nothing to adopt."""
    claim = job.get("fire_claim")
    gateway_owner = str(claim.get("by") or "") if isinstance(claim, dict) else ""
    if not gateway_owner or adopt_fire_claim_owner(str(job["id"]), expected_owner=gateway_owner):
        return True
    error = "Fire claim ownership lost before the worker started."
    observed = capture_fire_claim(str(job.get("id") or ""))
    logger.error(
        "Cron external worker refused execution %s: fire claim ownership could not be "
        "adopted from %s; observed fire_claim=%r",
        execution_id, gateway_owner, observed)
    record_lost_claim_status(job, error, expected_owner=gateway_owner, execution_id=execution_id)
    finish_lost_execution(execution_id, error)
    return False


def _rearm_discarded_occurrence(
    job: dict[str, Any], execution_id: str, fire_owner: Optional[str],
) -> bool:
    """Make the occurrence whose result was discarded due again so the scheduler retries it.

    Called after a genuine claim loss (not an operator cancel). Absent a retry, the tick had
    already advanced ``next_run_at`` past the lost occurrence, so the result was simply dropped.
    Bounded to ONE retry per occurrence (marker survives until a terminal run books the job) and
    skipped while another live owner holds the job's fire claim, so a replacement run is never
    duplicated."""
    from cron.constants import FIRE_CLAIM_TTL_SECONDS
    from cron.jobs import _claim_is_live, _parse_aware, _with_job, save_jobs

    job_id = str(job.get("id") or "")
    if not job_id:
        return False
    now = _hermes_now()
    slot = job.get("_scheduled_instant")
    if not isinstance(slot, str) or _parse_aware(slot) is None:
        dispatch = job.get("last_dispatch")
        slot = dispatch.get("scheduled_at") if isinstance(dispatch, dict) else None
    if not isinstance(slot, str) or _parse_aware(slot) is None:
        if job.get("manual_run_at"):
            return False  # an off-tick manual fire has no scheduled occurrence to retry
        slot = now.isoformat()

    def apply(jobs, _i, stored):
        if stored.get("schedule", {}).get("kind") not in {"cron", "interval"}:
            return False
        if not stored.get("enabled", True) or stored.get("state") in {
            "completed", "error", "paused",
        } or stored.get("paused_at"):
            return False
        repeat = stored.get("repeat") or {}
        times = repeat.get("times")
        if times is not None and times > 0 and int(repeat.get("completed") or 0) >= times:
            return False
        claim = stored.get("fire_claim")
        if isinstance(claim, dict) and claim.get("by"):
            if fire_owner and str(claim.get("by")) == str(fire_owner):
                stored["fire_claim"] = None
            elif _claim_is_live(claim, now, FIRE_CLAIM_TTL_SECONDS):
                logger.warning(
                    "Job '%s': discarded occurrence %s has another live fire claim (%s); "
                    "leaving its outcome to the replacement owner",
                    job_id, slot, claim.get("by"))
                return False
        elif claim is not None:
            stored["fire_claim"] = None
        marker = stored.get("claim_loss_retry")
        if isinstance(marker, dict) and marker.get("slot") == slot:
            logger.warning(
                "Job '%s': occurrence %s lost its fire claim again; not retrying it twice",
                job_id, slot)
            return False
        current_next = stored.get("next_run_at")
        current_dt = _parse_aware(current_next) if isinstance(current_next, str) else None
        retry_dt = _parse_aware(slot)
        if current_dt is not None and retry_dt is not None and current_dt <= retry_dt:
            return False  # already at/before the discarded slot (a retry is pending)
        stored["next_run_at"] = slot
        stored["claim_loss_retry"] = {"slot": slot, "at": now.isoformat()}
        save_jobs(jobs)
        logger.warning(
            "Job '%s': re-armed next_run_at to %s so the fire-claim-lost occurrence is retried",
            job_id, slot)
        return True

    return bool(_with_job(job_id, apply, False))


def record_discarded_result(
    job: dict[str, Any], execution_id: str, *, fire_owner: Optional[str] = None,
) -> None:
    """Close a finished run whose claim moved to another owner, so its result was thrown away.

    Lost completed work opens an incident (it auto-resolves on the next success); otherwise the
    loss shows only in the executions ledger. An operator cancel (job removed mid-run, which
    also drops the claim) is booked as ``cancelled`` and is not a loss. A genuine loss also
    re-arms the occurrence so the scheduler retries it instead of silently dropping the slot."""
    from cron import scheduler

    error = "Fire claim ownership lost; stale result was discarded."
    record = finish_lost_execution(execution_id, error)
    if not (record and record.get("status") == "cancelled"):
        observed = capture_fire_claim(str(job.get("id") or ""))
        logger.warning(
            "Job '%s': fire claim ownership lost (expected owner=%r, observed fire_claim=%r); "
            "stale result was discarded",
            job.get("id"), fire_owner, observed)
        record_lost_claim_status(
            job, error, expected_owner=fire_owner, execution_id=execution_id)
        scheduler._upsert_incident_for_failure(job, error)
        try:
            _rearm_discarded_occurrence(job, execution_id, fire_owner)
        except Exception:
            logger.warning(
                "Job '%s': failed to re-arm occurrence for retry after claim loss",
                job.get("id"), exc_info=True)
