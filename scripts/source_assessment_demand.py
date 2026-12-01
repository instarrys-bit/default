#!/usr/bin/env python3
"""Decide whether Watchdog must continue the bounded monolithic source assessment."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse


ACTIVE = {"QUEUED", "CLAIMED", "VERIFYING"}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "DEAD_LETTER"}


def _retryable_assessment_task(task: dict) -> bool:
    """Allow only bounded, known-safe infrastructure/supersession retries."""
    error = task.get("last_error")
    if not isinstance(error, dict):
        return False
    error_type = error.get("type")
    if error_type == "stale_production_input_superseded":
        # No workflow was started; the task was cancelled before claim.
        return task.get("status") == "CANCELLED" and not isinstance(task.get("dispatch_intent"), dict)
    if error_type != "workflow_run_failed":
        # In particular, never replay an unknown dispatch outcome.
        return False
    evidence = error.get("evidence")
    conclusion = evidence.get("conclusion") if isinstance(evidence, dict) else None
    return conclusion in {"timed_out", "startup_failure", "cancelled"}


def assessment_backlog_demand(manifest: dict, queue: dict) -> dict:
    if not isinstance(manifest, dict) or not isinstance(queue, dict):
        raise ValueError("manifest and queue must be JSON objects")
    metadata = manifest.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("source candidate manifest metadata is missing")
    pending = metadata.get("pending_assessment_count")
    if isinstance(pending, bool) or not isinstance(pending, int) or pending < 0:
        raise ValueError("pending_assessment_count must be a non-negative integer")
    if pending == 0:
        return {"action": "clear", "pending_assessment_count": 0}
    latest = metadata.get("latest_assessment")
    if not isinstance(latest, dict):
        return {"action": "blocked", "reason": "assessment cursor metadata is missing",
                "pending_assessment_count": pending}
    cursor = latest.get("next_cursor_url")
    parsed = urlparse(cursor) if isinstance(cursor, str) else None
    if (parsed is None or parsed.scheme != "https"
            or parsed.hostname != "raw.githubusercontent.com"
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or len([part for part in parsed.path.split("/") if part]) < 4):
        return {"action": "blocked", "reason": "assessment cursor is missing or outside the approved raw GitHub origin",
                "pending_assessment_count": pending}
    discovery_fingerprint = metadata.get("discovery_fingerprint")
    if not isinstance(discovery_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", discovery_fingerprint):
        return {"action": "blocked", "reason": "discovery fingerprint is not a SHA-256 digest",
                "pending_assessment_count": pending}
    cursor_sha256 = hashlib.sha256(cursor.encode("utf-8")).hexdigest()
    base_key = f"source-assessment:cursor:{cursor_sha256}:{discovery_fingerprint}"
    tasks = queue.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("task queue tasks must be an array")

    keys = [base_key, base_key + ":recovery:1", base_key + ":recovery:2"]
    matching_by_key = {
        key: next((task for task in tasks
                   if isinstance(task, dict) and task.get("idempotency_key") == key), None)
        for key in keys
    }
    matching = [(key, matching_by_key[key]) for key in keys if matching_by_key[key] is not None]

    # Any still-live attempt owns this exact cursor. Do not create a parallel writer.
    active = [(key, task) for key, task in matching if task.get("status") in ACTIVE]
    if active:
        key, task = active[-1]
        return {"action": "already_queued" if task.get("status") == "QUEUED" else "in_progress",
                "idempotency_key": key, "cursor_sha256": cursor_sha256,
                "discovery_fingerprint": discovery_fingerprint,
                "pending_assessment_count": pending}

    # A successful task without cursor movement is an integrity anomaly, not a retry.
    succeeded = [(key, task) for key, task in matching if task.get("status") == "SUCCEEDED"]
    if succeeded:
        key, task = succeeded[-1]
        return {"action": "stalled",
                "reason": "an assessment task succeeded but the durable cursor did not advance; refusing duplicate processing",
                "task_id": task.get("task_id"), "task_status": "SUCCEEDED",
                "idempotency_key": key, "cursor_sha256": cursor_sha256,
                "discovery_fingerprint": discovery_fingerprint,
                "pending_assessment_count": pending}

    terminal = [(key, task) for key, task in matching if task.get("status") in TERMINAL]
    if terminal:
        latest_key, latest_task = terminal[-1]
        if not _retryable_assessment_task(latest_task):
            return {"action": "stalled",
                    "reason": "the prior cursor task has a non-retryable or ambiguous terminal outcome; diagnosis is required",
                    "task_id": latest_task.get("task_id"), "task_status": latest_task.get("status"),
                    "error_type": (latest_task.get("last_error") or {}).get("type"),
                    "idempotency_key": latest_key, "cursor_sha256": cursor_sha256,
                    "discovery_fingerprint": discovery_fingerprint,
                    "pending_assessment_count": pending}
        if latest_key == base_key + ":recovery:2":
            return {"action": "stalled",
                    "reason": "bounded assessment recovery limit reached; refusing another automatic replay",
                    "task_id": latest_task.get("task_id"), "task_status": latest_task.get("status"),
                    "idempotency_key": latest_key, "cursor_sha256": cursor_sha256,
                    "discovery_fingerprint": discovery_fingerprint,
                    "pending_assessment_count": pending}
        recovery_number = 1 if latest_key == base_key else 2
        recovery_key = base_key + f":recovery:{recovery_number}"
        if matching_by_key.get(recovery_key) is not None:
            prior = matching_by_key[recovery_key]
            return {"action": "stalled",
                    "reason": "the bounded recovery key already exists in a terminal state",
                    "task_id": prior.get("task_id"), "task_status": prior.get("status"),
                    "idempotency_key": recovery_key, "cursor_sha256": cursor_sha256,
                    "discovery_fingerprint": discovery_fingerprint,
                    "pending_assessment_count": pending}
        return {"action": "enqueue", "idempotency_key": recovery_key,
                "cursor_sha256": cursor_sha256,
                "discovery_fingerprint": discovery_fingerprint,
                "pending_assessment_count": pending,
                "recovery_of_task_id": latest_task.get("task_id"),
                "recovery_number": recovery_number,
                "reason": f"bounded recovery {recovery_number}/2 after retryable {latest_task.get('status')} task {latest_task.get('task_id')}"}

    return {"action": "enqueue", "idempotency_key": base_key,
            "cursor_sha256": cursor_sha256,
            "discovery_fingerprint": discovery_fingerprint,
            "pending_assessment_count": pending,
            "reason": "verified source assessment backlog remains after production inputs were already satisfied"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        queue = json.loads(args.queue.read_text(encoding="utf-8"))
        print(json.dumps(assessment_backlog_demand(manifest, queue), sort_keys=True))
        return 0
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        # Return a valid blocked decision to the workflow so it can emit the
        # intended fail-closed diagnostic instead of aborting command substitution.
        print(json.dumps({"action": "blocked", "reason": str(exc)}, sort_keys=True))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
