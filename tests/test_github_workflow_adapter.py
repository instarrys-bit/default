import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from github_workflow_adapter import (
    AmbiguousWorkflowRun, WorkflowAPIError, find_correlated_run,
    inspect_correlated_run, prepare_dispatch, submit_dispatch,
    validate_dispatch_request,
)


class FakeGitHub:
    def __init__(self):
        self.dispatched = []
        self.cancelled = []
        self.runs = []
        self.run_pages = {}
        self.list_pages_requested = []
        self.list_created_since = []
        self.all_runs = []
        self.all_run_pages = {}
        self.all_list_pages_requested = []
        self.run_detail = {}
        self.commits = {}
        self.workflow = {"id": 1234, "path": ".github/workflows/test-dispatch.yml", "state": "active"}
        self.ref = {"object": {"sha": "a" * 40}}

    def get_workflow(self, path):
        self.requested_workflow_path = path
        return self.workflow

    def get_ref(self, ref):
        self.requested_ref = ref
        return self.ref

    def dispatch(self, workflow_id, ref, inputs):
        self.dispatched.append((workflow_id, ref, inputs))
        return None

    def list_runs(self, workflow_id, ref, page=1, created_since=None):
        self.list_request = (workflow_id, ref)
        self.list_pages_requested.append(page)
        self.list_created_since.append(created_since)
        if self.run_pages:
            return {"workflow_runs": self.run_pages.get(page, [])}
        return {"workflow_runs": self.runs if page == 1 else []}

    def list_all_runs(self, ref, page=1, created_since=None):
        self.all_list_pages_requested.append(page)
        if self.all_run_pages:
            return {"workflow_runs": self.all_run_pages.get(page, [])}
        return {"workflow_runs": self.all_runs if page == 1 else []}

    def get_run(self, run_id):
        return self.run_detail[run_id]

    def get_commit(self, commit_sha):
        return self.commits[commit_sha]

    def cancel_run(self, run_id):
        self.cancelled.append(run_id)


class WorkflowAdapterTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeGitHub()
        self.adapter = {
            "adapter_type": "github_actions_workflow",
            "enabled": True,
            "interface_status": "workflow_dispatch_reviewed",
            "allowed_callers": ["workflow_automation_watchdog"],
            "workflow": {
                "path": ".github/workflows/test-dispatch.yml",
                "dispatchable": True,
                "allowed_refs": ["main"],
                "inputs": [
                    {"name": "domains", "type": "string", "required": True},
                    {"name": "automation_task_id", "type": "string", "required": False},
                ],
            },
        }
        self.task = {
            "task_id": "task_0123456789abcdef01234567",
            "requester_program_id": "workflow_automation_watchdog",
            "attempts": 1,
            "input": {"domains": "example.com"},
        }

    def prepare(self):
        return prepare_dispatch(self.client, self.adapter, self.task, now=None)

    def test_validates_and_injects_reserved_correlation_input(self):
        inputs = validate_dispatch_request(self.adapter, self.task, "main")
        self.assertEqual(inputs, {
            "domains": "example.com",
            "automation_task_id": self.task["task_id"] + "-a1",
        })

    def test_rejects_disabled_adapter_unapproved_caller_and_ref(self):
        disabled = dict(self.adapter, enabled=False)
        with self.assertRaisesRegex(ValueError, "disabled"):
            validate_dispatch_request(disabled, self.task, "main")
        unauthorized = dict(self.task, requester_program_id="workflow_unregistered_caller")
        with self.assertRaisesRegex(ValueError, "caller allowlist"):
            validate_dispatch_request(self.adapter, unauthorized, "main")
        with self.assertRaisesRegex(ValueError, "not allowlisted"):
            validate_dispatch_request(self.adapter, self.task, "feature")

    def test_task_metadata_is_retained_in_queue_but_not_sent_to_workflow(self):
        self.adapter["workflow"]["task_metadata_fields"] = [
            "source_assessment_cursor_sha256",
            "source_assessment_discovery_fingerprint",
            "source_assessment_pending_count",
        ]
        task = dict(self.task, input={
            "domains": "example.com",
            "source_assessment_cursor_sha256": "b" * 64,
            "source_assessment_discovery_fingerprint": "c" * 64,
            "source_assessment_pending_count": 47987,
        })
        inputs = validate_dispatch_request(self.adapter, task, "main")
        self.assertEqual(inputs["domains"], "example.com")
        self.assertNotIn("source_assessment_cursor_sha256", inputs)
        self.assertNotIn("source_assessment_discovery_fingerprint", inputs)
        self.assertNotIn("source_assessment_pending_count", inputs)
        self.assertIn("source_assessment_cursor_sha256", task["input"])

    def test_rejects_duplicate_or_dispatch_overlapping_task_metadata_fields(self):
        self.adapter["workflow"]["task_metadata_fields"] = ["domains", "domains"]
        with self.assertRaisesRegex(ValueError, "unique array"):
            validate_dispatch_request(self.adapter, self.task, "main")
        self.adapter["workflow"]["task_metadata_fields"] = ["domains"]
        with self.assertRaisesRegex(ValueError, "cannot also be dispatch inputs"):
            validate_dispatch_request(self.adapter, self.task, "main")

    def test_rejects_missing_required_unknown_and_reserved_inputs(self):
        with self.assertRaisesRegex(ValueError, "required workflow input"):
            validate_dispatch_request(self.adapter, dict(self.task, input={}), "main")
        with self.assertRaisesRegex(ValueError, "unsupported workflow input"):
            validate_dispatch_request(self.adapter, dict(self.task, input={"domains": "x", "extra": "y"}), "main")
        with self.assertRaisesRegex(ValueError, "reserved"):
            validate_dispatch_request(
                self.adapter,
                dict(self.task, input={"domains": "x", "automation_task_id": "forged"}),
                "main",
            )
        with self.assertRaisesRegex(ValueError, "must be a string"):
            validate_dispatch_request(self.adapter, dict(self.task, input={"domains": 123}), "main")

    def test_prepare_checks_live_workflow_identity_and_ref_sha(self):
        intent = self.prepare()
        self.assertEqual(intent["workflow_id"], 1234)
        self.assertEqual(intent["requested_head_sha"], "a" * 40)
        self.assertEqual(intent["correlation_title"], "Automation task " + self.task["task_id"] + "-a1")
        self.client.workflow["state"] = "disabled_manually"
        with self.assertRaisesRegex(WorkflowAPIError, "identity or active state"):
            self.prepare()

    def test_submit_dispatch_sends_only_reviewed_inputs(self):
        intent = self.prepare()
        result = submit_dispatch(self.client, intent)
        self.assertEqual(self.client.dispatched, [(
            1234, "main",
            {"domains": "example.com", "automation_task_id": self.task["task_id"] + "-a1"},
        )])
        self.assertEqual(result["dispatch_state"], "submitted")
        self.assertEqual(result["task_id"], self.task["task_id"])
        self.assertEqual(result["correlation_id"], self.task["task_id"] + "-a1")
        self.assertNotIn("inputs", result)

    def test_find_run_requires_exact_correlation_and_rejects_ambiguity(self):
        intent = self.prepare()
        matching = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"], "status": "queued",
        }
        self.client.runs = [
            dict(matching, id=87, display_title="Automation task another"),
            matching,
        ]
        self.assertEqual(find_correlated_run(self.client, intent), matching)
        self.client.runs.append(dict(matching, id=89))
        with self.assertRaises(AmbiguousWorkflowRun):
            find_correlated_run(self.client, intent)

    def test_find_correlated_run_accepts_name_when_list_omits_display_title(self):
        intent = self.prepare()
        matching = {
            "id": 902, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "name": intent["correlation_title"], "status": "completed",
        }
        self.client.runs = [matching]
        self.assertEqual(find_correlated_run(self.client, intent), matching)

    def test_watchdog_run_id_title_correlates_by_dispatch_identity(self):
        self.adapter["workflow"]["path"] = ".github/workflows/automation-watchdog.yml"
        self.client.workflow["path"] = ".github/workflows/automation-watchdog.yml"
        intent = self.prepare()
        run = {
            "id": 88,
            "workflow_id": intent["workflow_id"],
            "event": "workflow_dispatch",
            "head_branch": intent["ref"],
            "head_sha": intent["requested_head_sha"],
            "display_title": "Automation watchdog / 88",
            "created_at": intent["prepared_at"],
            "status": "in_progress",
            "html_url": "https://github.com/example/repo/actions/runs/88",
        }
        self.client.runs = [run]
        self.client.run_detail[88] = dict(run)
        self.assertEqual(find_correlated_run(self.client, intent), run)
        self.assertEqual(inspect_correlated_run(self.client, intent)["state"], "pending")
    def test_find_and_inspect_accept_exact_legacy_source_discovery_title(self):
        intent = self.prepare()
        intent["workflow_path"] = ".github/workflows/source-discovery.yml"
        correlation_id = intent["correlation_id"]
        matching = {
            "id": 889, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": f"Source discovery {correlation_id}", "status": "completed",
            "conclusion": "success",
        }
        self.client.runs = [matching]
        self.client.run_detail[889] = dict(matching, html_url="https://example.invalid/run/889")
        self.assertEqual(find_correlated_run(self.client, intent), matching)
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "success")
        self.assertEqual(result["evidence"]["run_id"], 889)

    def test_find_correlated_run_paginates_past_newer_workflow_runs(self):
        intent = self.prepare()
        decoys = [
            {
                "id": index, "workflow_id": 1234, "event": "workflow_dispatch",
                "head_branch": "main", "head_sha": "a" * 40,
                "display_title": f"Automation task unrelated-{index}", "status": "completed",
            }
            for index in range(100)
        ]
        matching = {
            "id": 888, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"], "status": "completed",
        }
        self.client.run_pages = {1: decoys, 2: [matching]}
        self.assertEqual(find_correlated_run(self.client, intent), matching)
        self.assertEqual(self.client.list_pages_requested, [1, 2])
        self.assertEqual(self.client.list_created_since, [intent["prepared_at"][:10]] * 2)

    def test_find_correlated_run_falls_back_when_workflow_scoped_listing_lags(self):
        intent = self.prepare()
        matching = {
            "id": 901, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"], "status": "completed",
        }
        self.client.runs = []
        self.client.all_runs = [
            dict(matching, id=900, workflow_id=9999),
            matching,
        ]
        self.assertEqual(find_correlated_run(self.client, intent), matching)
        self.assertEqual(self.client.list_pages_requested, [1])
        self.assertEqual(self.client.all_list_pages_requested, [1])

    def test_inspection_does_not_assume_dispatch_acceptance_means_success(self):
        intent = self.prepare()
        self.assertEqual(inspect_correlated_run(self.client, intent)["state"], "pending")
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="in_progress", conclusion=None, html_url="https://example.invalid/run/88")
        self.assertEqual(inspect_correlated_run(self.client, intent)["state"], "pending")
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="success", html_url="https://example.invalid/run/88")
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "success")
        self.assertEqual(result["evidence"]["run_id"], 88)

    def test_persisted_run_id_bypasses_eventually_consistent_run_list(self):
        intent = self.prepare()
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"],
        }
        self.client.runs = []
        self.client.run_detail[88] = dict(
            listed, status="completed", conclusion="success",
            html_url="https://example.invalid/run/88",
        )
        result = inspect_correlated_run(self.client, intent, known_run_id=88)
        self.assertEqual(result["state"], "success")
        self.assertEqual(result["evidence"]["run_id"], 88)
        self.assertEqual(self.client.runs, [])

    def test_persisted_run_id_still_requires_exact_run_identity(self):
        intent = self.prepare()
        self.client.run_detail[88] = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": "Automation task forged", "status": "completed",
            "conclusion": "success",
        }
        with self.assertRaisesRegex(WorkflowAPIError, "identity"):
            inspect_correlated_run(self.client, intent, known_run_id=88)

    def test_failed_run_is_not_success_and_identity_mismatch_fails_closed(self):
        intent = self.prepare()
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": "a" * 40,
            "display_title": intent["correlation_title"],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="failure")
        self.assertEqual(inspect_correlated_run(self.client, intent)["state"], "failure")
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="success", head_sha="b" * 40)
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "stale")
        self.assertEqual(result["stale_identity"]["head_sha"], "b" * 40)
        self.assertFalse(result["stale_identity"]["cancel_requested"])
        self.assertEqual(result["evidence"]["head_sha_relationship"], "rejected")


    def test_stale_in_progress_run_is_cancelled_and_keeps_fence_pending(self):
        intent = self.prepare()
        actual_sha = "b" * 40
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": actual_sha,
            "display_title": intent["correlation_title"],
        }
        self.client.commits[actual_sha] = {
            "commit": {"message": "unrelated main update"},
            "parents": [{"sha": intent["requested_head_sha"]}],
            "files": [{"filename": "README.md", "status": "modified"}],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="in_progress", conclusion=None)
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["run_id"], 88)
        self.assertEqual(self.client.cancelled, [88])
        self.assertTrue(result["stale_identity"]["cancel_requested"])

    def test_allows_only_single_queue_intent_commit_after_prepared_ref(self):
        intent = self.prepare()
        actual_sha = "b" * 40
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": actual_sha,
            "display_title": intent["correlation_title"],
        }
        self.client.commits[actual_sha] = {
            "commit": {"message": "Update durable automation task queue"},
            "parents": [{"sha": intent["requested_head_sha"]}],
            "files": [{"filename": "automation/task_queue.json", "status": "modified"}],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="success")
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "success")
        self.assertEqual(result["evidence"]["head_sha_relationship"], "queue_intent_commit_only")
        self.assertEqual(result["evidence"]["requested_head_sha"], intent["requested_head_sha"])

    def test_rejects_queue_intent_commit_that_also_changes_code(self):
        intent = self.prepare()
        actual_sha = "b" * 40
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": actual_sha,
            "display_title": intent["correlation_title"],
        }
        self.client.commits[actual_sha] = {
            "commit": {"message": "Update durable automation task queue"},
            "parents": [{"sha": intent["requested_head_sha"]}],
            "files": [
                {"filename": "automation/task_queue.json", "status": "modified"},
                {"filename": "scripts/task_scheduler.py", "status": "modified"},
            ],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="success")
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "stale")

    def test_rejects_queue_commit_with_unexpected_parent(self):
        intent = self.prepare()
        actual_sha = "b" * 40
        listed = {
            "id": 88, "workflow_id": 1234, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": actual_sha,
            "display_title": intent["correlation_title"],
        }
        self.client.commits[actual_sha] = {
            "commit": {"message": "Update durable automation task queue"},
            "parents": [{"sha": "c" * 40}],
            "files": [{"filename": "automation/task_queue.json", "status": "modified"}],
        }
        self.client.runs = [listed]
        self.client.run_detail[88] = dict(listed, status="completed", conclusion="success")
        result = inspect_correlated_run(self.client, intent)
        self.assertEqual(result["state"], "stale")

if __name__ == "__main__":
    unittest.main(verbosity=2)
