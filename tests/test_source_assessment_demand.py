import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from source_assessment_demand import assessment_backlog_demand, main


CURSOR = "https://raw.githubusercontent.com/example/rules/main/list.conf"
DISCOVERY = "a" * 64


def manifest(pending=12, cursor=CURSOR, fingerprint=DISCOVERY):
    return {"metadata": {"pending_assessment_count": pending,
                         "discovery_fingerprint": fingerprint,
                         "latest_assessment": {"next_cursor_url": cursor}}}


def queue(*tasks):
    return {"tasks": list(tasks)}


class AssessmentBacklogDemandTests(unittest.TestCase):
    def test_zero_backlog_is_clear(self):
        self.assertEqual(assessment_backlog_demand(manifest(0), queue())["action"], "clear")

    def test_pending_backlog_creates_cursor_scoped_idempotent_demand(self):
        result = assessment_backlog_demand(manifest(), queue())
        self.assertEqual(result["action"], "enqueue")
        self.assertIn("source-assessment:cursor:", result["idempotency_key"])
        self.assertEqual(result["pending_assessment_count"], 12)

    def test_same_cursor_queued_task_is_not_duplicated(self):
        demand = assessment_backlog_demand(manifest(), queue())
        task = {"idempotency_key": demand["idempotency_key"], "status": "QUEUED"}
        self.assertEqual(assessment_backlog_demand(manifest(), queue(task))["action"], "already_queued")

    def test_same_cursor_terminal_task_stops_infinite_replay(self):
        demand = assessment_backlog_demand(manifest(), queue())
        task = {"task_id": "task-1", "idempotency_key": demand["idempotency_key"], "status": "SUCCEEDED"}
        result = assessment_backlog_demand(manifest(), queue(task))
        self.assertEqual(result["action"], "stalled")
        self.assertEqual(result["task_id"], "task-1")

    def test_stale_input_supersession_gets_one_bounded_recovery(self):
        demand = assessment_backlog_demand(manifest(), queue())
        prior = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "CANCELLED",
                 "last_error": {"type": "stale_production_input_superseded"}}
        result = assessment_backlog_demand(manifest(), queue(prior))
        self.assertEqual(result["action"], "enqueue")
        self.assertTrue(result["idempotency_key"].endswith(":recovery:1"))
        self.assertEqual(result["recovery_of_task_id"], "task-old")

    def test_timeout_failure_gets_bounded_recovery(self):
        demand = assessment_backlog_demand(manifest(), queue())
        prior = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "DEAD_LETTER",
                 "last_error": {"type": "workflow_run_failed",
                                "evidence": {"conclusion": "timed_out"}}}
        result = assessment_backlog_demand(manifest(), queue(prior))
        self.assertEqual(result["action"], "enqueue")
        self.assertTrue(result["idempotency_key"].endswith(":recovery:1"))

    def test_deterministic_workflow_failure_is_not_retried(self):
        demand = assessment_backlog_demand(manifest(), queue())
        prior = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "DEAD_LETTER",
                 "last_error": {"type": "workflow_run_failed",
                                "evidence": {"conclusion": "failure"}}}
        result = assessment_backlog_demand(manifest(), queue(prior))
        self.assertEqual(result["action"], "stalled")
        self.assertEqual(result["task_id"], "task-old")

    def test_unknown_dispatch_outcome_is_never_replayed(self):
        demand = assessment_backlog_demand(manifest(), queue())
        prior = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "DEAD_LETTER",
                 "last_error": {"type": "abandoned_scheduler_run_dispatch_outcome_unknown"}}
        result = assessment_backlog_demand(manifest(), queue(prior))
        self.assertEqual(result["action"], "stalled")

    def test_recovery_one_can_get_only_recovery_two(self):
        demand = assessment_backlog_demand(manifest(), queue())
        first = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "CANCELLED",
                 "last_error": {"type": "stale_production_input_superseded"}}
        recovery = assessment_backlog_demand(manifest(), queue(first))
        second = {"task_id": "task-recovery-1", "idempotency_key": recovery["idempotency_key"],
                  "status": "CANCELLED",
                  "last_error": {"type": "stale_production_input_superseded"}}
        result = assessment_backlog_demand(manifest(), queue(first, second))
        self.assertEqual(result["action"], "enqueue")
        self.assertTrue(result["idempotency_key"].endswith(":recovery:2"))

    def test_recovery_two_exhaustion_fails_closed(self):
        demand = assessment_backlog_demand(manifest(), queue())
        first = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "CANCELLED",
                 "last_error": {"type": "stale_production_input_superseded"}}
        recovery = assessment_backlog_demand(manifest(), queue(first))
        second = {"task_id": "task-recovery-1", "idempotency_key": recovery["idempotency_key"],
                  "status": "CANCELLED",
                  "last_error": {"type": "stale_production_input_superseded"}}
        recovery_two = assessment_backlog_demand(manifest(), queue(first, second))
        third = {"task_id": "task-recovery-2", "idempotency_key": recovery_two["idempotency_key"],
                 "status": "CANCELLED",
                 "last_error": {"type": "stale_production_input_superseded"}}
        result = assessment_backlog_demand(manifest(), queue(first, second, third))
        self.assertEqual(result["action"], "stalled")
        self.assertIn("recovery limit", result["reason"])

    def test_success_without_cursor_advance_fails_closed(self):
        demand = assessment_backlog_demand(manifest(), queue())
        prior = {"task_id": "task-old", "idempotency_key": demand["idempotency_key"],
                 "status": "SUCCEEDED"}
        result = assessment_backlog_demand(manifest(), queue(prior))
        self.assertEqual(result["action"], "stalled")
        self.assertIn("cursor did not advance", result["reason"])

    def test_cursor_advance_creates_new_batch_identity(self):
        first = assessment_backlog_demand(manifest(), queue())
        second = assessment_backlog_demand(manifest(cursor=CURSOR + "?page=2"), queue())
        self.assertNotEqual(first["idempotency_key"], second["idempotency_key"])

    def test_discovery_change_creates_new_batch_identity(self):
        first = assessment_backlog_demand(manifest(), queue())
        second = assessment_backlog_demand(manifest(fingerprint="b" * 64), queue())
        self.assertNotEqual(first["idempotency_key"], second["idempotency_key"])

    def test_invalid_cursor_fails_closed(self):
        result = assessment_backlog_demand(manifest(cursor="https://evil.example/x/y/z"), queue())
        self.assertEqual(result["action"], "blocked")

    def test_invalid_discovery_fingerprint_fails_closed(self):
        result = assessment_backlog_demand(manifest(fingerprint="bad"), queue())
        self.assertEqual(result["action"], "blocked")

    def test_malformed_pending_count_fails_closed(self):
        with self.assertRaises(ValueError):
            assessment_backlog_demand(manifest(pending=True), queue())


    def test_assessment_scheduler_helper_is_not_a_ruleset_input(self):
        from production_intent import classify_paths, load_manifest
        manifest_path = ROOT / "automation/production_inputs.json"
        manifest = load_manifest(manifest_path)
        result = classify_paths(["scripts/source_assessment_demand.py"], manifest)
        self.assertEqual(result["status"], "NO_INPUT_CHANGE")
        self.assertIn("scripts/source_assessment_demand.py", result["non_production_changes"])

    def test_watchdog_integrates_cursor_scoped_recovery_task(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/automation-watchdog.yml").read_text(encoding="utf-8")
        scheduler = (root / "scripts/task_scheduler.py").read_text(encoding="utf-8")
        self.assertIn("scripts/source_assessment_demand.py", workflow)
        self.assertIn("rulesets/source_candidate_registry.json.manifest.json", workflow)
        self.assertIn("source-assessment:cursor:", (root / "scripts/source_assessment_demand.py").read_text(encoding="utf-8"))
        self.assertIn("INPUT_CHANGED|SCHEDULE_DUE|RECOVERY_REQUIRED", workflow)
        self.assertIn('"RECOVERY_REQUIRED"', scheduler)
        self.assertIn("assert_current_production_input", scheduler)

    def test_cli_returns_structured_blocked_state_without_shell_failure(self):
        import contextlib
        import io
        from unittest.mock import patch
        output = io.StringIO()
        with patch("sys.argv", ["source_assessment_demand.py", "--manifest", "/missing/manifest.json", "--queue", "/missing/queue.json"]):
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(), 0)
        import json
        self.assertEqual(json.loads(output.getvalue())["action"], "blocked")

    def test_manifest_backlog_missing_cursor_fails_closed(self):
        result = assessment_backlog_demand(manifest(cursor=None), queue())
        self.assertEqual(result["action"], "blocked")

    def test_changed_cursor_does_not_replay_prior_terminal_batch(self):
        first = assessment_backlog_demand(manifest(), queue())
        prior = {"idempotency_key": first["idempotency_key"], "status": "SUCCEEDED"}
        result = assessment_backlog_demand(manifest(cursor=CURSOR + "?next"), queue(prior))
        self.assertEqual(result["action"], "enqueue")


if __name__ == "__main__":
    unittest.main()
