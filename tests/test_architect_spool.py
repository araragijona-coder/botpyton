import contextlib
import hashlib
import os
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.architect_spool import ArchitectSpoolError, _response_path, run_order_spool
from bot.architect_order_contract import validate_architect_order
from bot.architect_order_response import ArchitectResponseWriter, build_architect_response
from bot.memory import JsonMemory
from bot.queue import TaskQueue
from bot.main import main


def packet(task_id="SPOOL-TASK-001", *, actions=None, status="ready", questions=None):
    chosen_actions = actions or ["validate_task", "prepare_report"]
    conditions = ["task_validated", "report_created"]
    if "run_tests" in chosen_actions:
        conditions.append("tests_passed")
    return {
        "schema_version": 1,
        "order_id": "SPOOL-ORDER-001",
        "source": {"agent_id": "external-architect", "plan_id": "SPOOL-PLAN-001"},
        "summary": "Inspect one selected project and return verifiable evidence.",
        "status": status,
        "tasks": [{
            "id": task_id,
            "goal": "Validate a bounded task and prepare a report.",
            "depends_on": [],
            "allowed_actions": chosen_actions,
            "success_conditions": conditions,
            "max_attempts": 1,
            "verification_checks": [{"type": "python_syntax"}],
        }] if status == "ready" else [],
        "questions": questions or [],
    }


class ArchitectSpoolTests(unittest.TestCase):
    def invoke(self, inbox, outbox, *extra):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main([
                "--architect-inbox", str(inbox),
                "--architect-outbox", str(outbox),
                "--project-root", str(inbox),
                "--memory", str(outbox / "queue.json"),
                *extra,
            ])
        return code, json.loads(output.getvalue())

    def test_processes_only_one_order_and_skips_its_immutable_response(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            (inbox / "01.json").write_text(json.dumps(packet("SPOOL-TASK-001")), encoding="utf-8")
            (inbox / "02.json").write_text(json.dumps(packet("SPOOL-TASK-002")), encoding="utf-8")

            code, first = self.invoke(inbox, outbox)
            self.assertEqual(code, 0, first)
            self.assertEqual(first["spool_status"], "processed")
            self.assertEqual(first["input_file"], "01.json")
            self.assertEqual(first["status"], "validated_for_review")
            self.assertTrue((outbox / first["response_file"]).is_file())
            self.assertFalse((outbox / "queue.json").exists())

            code, second = self.invoke(inbox, outbox)
            self.assertEqual(code, 0, second)
            self.assertEqual(second["spool_status"], "processed")
            self.assertEqual(second["input_file"], "02.json")

            response_files_before = sorted(p.name for p in outbox.glob("*.response.json"))
            code, third = self.invoke(inbox, outbox)
            self.assertEqual(code, 0, third)
            self.assertEqual(third["spool_status"], "idle")
            self.assertEqual(third["already_responded_skipped"], ["01.json", "02.json"])
            self.assertEqual(sorted(p.name for p in outbox.glob("*.response.json")), response_files_before)

    def test_invalid_json_is_returned_as_durable_rejection_not_executed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            (inbox / "broken.json").write_text('{"schema_version": 1, "shell": "whoami"', encoding="utf-8")
            code, result = self.invoke(inbox, outbox)
            self.assertEqual(code, 2, result)
            self.assertEqual(result["status"], "rejected_invalid_order")
            self.assertFalse(result["response"]["execution_started"])
            self.assertFalse(result["response"]["queue_mutated"])
            self.assertEqual(result["response"]["next_action"]["action"], "repair_order_packet")
            saved = json.loads((outbox / result["response_file"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["request_sha256"], result["request_sha256"])
            self.assertEqual(saved["status"], "rejected_invalid_order")

    def test_required_authorization_creates_reviewable_blocker_then_new_profile_is_eligible(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            (inbox / "run-tests.json").write_text(json.dumps(packet(actions=["validate_task", "run_tests"])), encoding="utf-8")

            code, blocked = self.invoke(inbox, outbox, "--execute-architect-order")
            self.assertEqual(code, 2, blocked)
            self.assertEqual(blocked["status"], "authorization_required")
            self.assertFalse(blocked["response"]["execution_started"])
            self.assertFalse(blocked["response"]["queue_mutated"])
            self.assertIn("project_code_execution", blocked["response"]["missing_local_approvals"])

            # The profile now differs, so the previously blocked packet can be
            # deliberately re-considered after the operator grants this capability.
            def accepted_runner(snapshot, response_path, flags):
                raw = snapshot.read_bytes()
                order = validate_architect_order(json.loads(raw.decode("utf-8")))
                response = build_architect_response(
                    order, hashlib.sha256(raw).hexdigest(), status="succeeded",
                    execution_started=True, queue_mutated=True,
                    operator_flags=flags,
                    execution={
                        "status": "succeeded", "tasks": [{"id": "SPOOL-TASK-001", "status": "succeeded", "attempts": 1}],
                        "attempt_results": [], "attempts_executed": 1,
                    },
                )
                with ArchitectResponseWriter(response_path) as writer:
                    writer.write(response)
                return {"exit_code": 0, "stdout": "", "stderr": ""}

            permitted = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=True,
                project_root=str(inbox), memory_path=str(outbox / "queue.json"),
                check_timeout=10, run_order=accepted_runner,
            )
            self.assertEqual(permitted["spool_status"], "processed")
            self.assertNotEqual(blocked["response_file"], permitted["response_file"])
            self.assertEqual(permitted["status"], "succeeded")

    def test_spool_propagates_workspace_parent_for_authorized_file_write(self):
        if not shutil.which("git"):
            self.skipTest("Git is required for isolated architect workspace tests")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            inbox, outbox = root / "inbox", root / "outbox"
            workspace_parent = root / "workspaces"
            project.mkdir()
            inbox.mkdir()
            outbox.mkdir()

            def git(*args):
                subprocess.run(
                    ["git", *args], cwd=project, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
                )

            git("init", "-b", "main")
            git("config", "user.email", "botpyton-test@example.invalid")
            git("config", "user.name", "BotPyton Tests")
            (project / "sample.py").write_text("VALUE = 1\\n", encoding="utf-8")
            git("add", "sample.py")
            git("commit", "-m", "baseline")

            write_task = {
                "id": "SPOOL-WRITE-001",
                "goal": "Create one reviewed source file in an isolated workspace.",
                "depends_on": [],
                "allowed_actions": ["apply_local_plan", "prepare_report"],
                "success_conditions": ["local_plan_applied", "file_exists"],
                "max_attempts": 1,
                "verification_checks": [
                    {"type": "local_plan_applied"},
                    {"type": "file_exists", "path": "generated.py"},
                ],
                "local_change_plan": {
                    "schema_version": 1,
                    "task_id": "SPOOL-WRITE-001",
                    "changes": [{"path": "generated.py", "content": "VALUE = 9\\n"}],
                },
            }
            packet_value = packet("SPOOL-WRITE-001", actions=["apply_local_plan", "prepare_report"])
            packet_value["tasks"] = [write_task]
            (inbox / "write.json").write_text(json.dumps(packet_value), encoding="utf-8")

            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = main([
                    "--architect-inbox", str(inbox),
                    "--architect-outbox", str(outbox),
                    "--project-root", str(project),
                    "--memory", str(outbox / "queue.json"),
                    "--architect-workspace-parent", str(workspace_parent),
                    "--execute-architect-order", "--authorize-local-writes",
                ])
            result = json.loads(output.getvalue())
            self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["response"]["workspace"]["status"], "inspection_complete")
            workspace = Path(result["response"]["workspace"]["workspace_path"])
            self.assertTrue(workspace.is_relative_to(workspace_parent.resolve()))
            self.assertTrue((workspace / "generated.py").is_file())
            self.assertFalse((project / "generated.py").exists())
            self.assertFalse(result["response"]["workspace"]["merge_performed"])
            self.assertFalse(result["response"]["workspace"]["push_performed"])

    def test_interrupted_execution_creates_recovery_evidence_without_replaying(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            packet_path = inbox / "interrupted.json"
            raw = json.dumps(packet(), indent=2).encode("utf-8")
            packet_path.write_bytes(raw)
            request_hash = hashlib.sha256(raw).hexdigest()
            flags = {
                "execute_architect_order": True,
                "authorize_local_writes": False,
                "execute_project_code": False,
            }
            order = validate_architect_order(json.loads(raw.decode("utf-8")))
            existing_response_path = _response_path(outbox, request_hash, "execute-w0-c0")
            pending = build_architect_response(
                order, request_hash, status="execution_in_progress",
                execution_started=True, queue_mutated=None, operator_flags=flags,
            )
            pending["validation"] = {
                key: value for key, value in order.items() if key != "normalized_tasks"
            }
            pending["summary"] = order["summary"]
            with ArchitectResponseWriter(existing_response_path) as writer:
                writer.write(pending)

            queue_path = outbox / "queue.json"
            queue = TaskQueue(JsonMemory(queue_path))
            queue.enqueue_many(order["normalized_tasks"])
            queue.claim_next(allowed_task_ids=set(order["task_ids"]))

            def no_replay(*_args):
                self.fail("an interrupted execution must never be replayed automatically")

            result = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=no_replay,
            )
            self.assertEqual(result["spool_status"], "recovery_required")
            self.assertEqual(result["status"], "recovery_required")
            self.assertFalse(result["processed"])
            self.assertFalse(result["execution_replayed"])
            self.assertEqual(result["response"]["evidence"]["queue_snapshot"]["tasks"][0]["status"], "running")
            self.assertEqual(result["next_action"]["action"], "inspect_running_task")
            self.assertTrue((outbox / result["recovery_report_file"]).is_file())
            saved_original = json.loads(existing_response_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_original["status"], "execution_in_progress")
            saved_recovery = json.loads((outbox / result["recovery_report_file"]).read_text(encoding="utf-8"))
            self.assertEqual(saved_recovery["status"], "recovery_required")
            self.assertEqual(saved_recovery["request_sha256"], request_hash)

            repeated = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=no_replay,
            )
            self.assertEqual(repeated["recovery_report_file"], result["recovery_report_file"])
            self.assertFalse(repeated["execution_replayed"])

    def test_interrupted_execution_with_completed_queue_tasks_still_requires_report_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            raw = json.dumps(packet(), indent=2).encode("utf-8")
            (inbox / "interrupted.json").write_bytes(raw)
            request_hash = hashlib.sha256(raw).hexdigest()
            flags = {
                "execute_architect_order": True,
                "authorize_local_writes": False,
                "execute_project_code": False,
            }
            order = validate_architect_order(json.loads(raw.decode("utf-8")))
            existing_response_path = _response_path(outbox, request_hash, "execute-w0-c0")
            pending = build_architect_response(
                order, request_hash, status="execution_in_progress",
                execution_started=True, queue_mutated=None, operator_flags=flags,
            )
            pending["validation"] = {
                key: value for key, value in order.items() if key != "normalized_tasks"
            }
            with ArchitectResponseWriter(existing_response_path) as writer:
                writer.write(pending)

            queue_path = outbox / "queue.json"
            queue = TaskQueue(JsonMemory(queue_path))
            queue.enqueue_many(order["normalized_tasks"])
            queue.claim_next(allowed_task_ids=set(order["task_ids"]))
            task_id = order["task_ids"][0]
            safe_id = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:16]
            report_path = f".cerebro/reports/{safe_id}.json"
            report_file = inbox / report_path
            report_file.parent.mkdir(parents=True, exist_ok=True)
            report_value = {
                "task_id": task_id,
                "status": "succeeded",
                "ok": True,
                "failed_action": None,
                "error": None,
                "verification": {
                    "status": "passed",
                    "all_passed": True,
                    "checks": [{"type": "python_syntax", "ok": True, "reason": "no syntax errors"}],
                },
            }
            report_file.write_text(json.dumps(report_value), encoding="utf-8")
            queue.complete(task_id, {
                "report_path": report_path,
                "verification": report_value["verification"],
            })

            result = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=lambda *_: self.fail("completed queue work must not be replayed"),
            )
            self.assertEqual(result["status"], "recovery_required")
            self.assertEqual(
                result["response"]["next_action"]["action"],
                "verify_reports_and_close_interrupted_run",
            )
            record = result["response"]["evidence"]["queue_snapshot"]["tasks"][0]
            self.assertEqual(record["status"], "succeeded")
            self.assertEqual(record["report_path"], report_path)
            self.assertEqual(record["report_evidence"]["status"], "verified_success")
            self.assertTrue(record["report_evidence"]["verified_success"])
            self.assertRegex(record["report_evidence"]["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(result["response"]["evidence"]["queue_snapshot"]["all_reports_verified"])
    def test_succeeded_queue_with_missing_report_does_not_claim_verified_success(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            raw = json.dumps(packet(), indent=2).encode("utf-8")
            (inbox / "interrupted.json").write_bytes(raw)
            request_hash = hashlib.sha256(raw).hexdigest()
            flags = {
                "execute_architect_order": True,
                "authorize_local_writes": False,
                "execute_project_code": False,
            }
            order = validate_architect_order(json.loads(raw.decode("utf-8")))
            response_path = _response_path(outbox, request_hash, "execute-w0-c0")
            pending = build_architect_response(
                order, request_hash, status="execution_in_progress",
                execution_started=True, queue_mutated=None, operator_flags=flags,
            )
            pending["validation"] = {
                key: value for key, value in order.items() if key != "normalized_tasks"
            }
            with ArchitectResponseWriter(response_path) as writer:
                writer.write(pending)

            queue_path = outbox / "queue.json"
            queue = TaskQueue(JsonMemory(queue_path))
            queue.enqueue_many(order["normalized_tasks"])
            queue.claim_next(allowed_task_ids=set(order["task_ids"]))
            task_id = order["task_ids"][0]
            safe_id = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:16]
            queue.complete(task_id, {
                "report_path": f".cerebro/reports/{safe_id}.json",
                "verification": {"all_passed": True, "checks": [{"ok": True}]},
            })

            result = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=lambda *_: self.fail("recovery must not rerun the succeeded task"),
            )
            record = result["response"]["evidence"]["queue_snapshot"]["tasks"][0]
            self.assertEqual(record["status"], "succeeded")
            self.assertEqual(record["report_evidence"]["status"], "report_missing")
            self.assertFalse(record["report_evidence"]["verified_success"])
            self.assertFalse(result["response"]["evidence"]["queue_snapshot"]["all_reports_verified"])
            self.assertEqual(result["next_action"]["action"], "inspect_task_report_evidence")
            self.assertFalse(result["execution_replayed"])

    def test_failed_queue_task_recommends_revised_order_not_blind_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            raw = json.dumps(packet(), indent=2).encode("utf-8")
            (inbox / "failed.json").write_bytes(raw)
            request_hash = hashlib.sha256(raw).hexdigest()
            flags = {
                "execute_architect_order": True,
                "authorize_local_writes": False,
                "execute_project_code": False,
            }
            order = validate_architect_order(json.loads(raw.decode("utf-8")))
            response_path = _response_path(outbox, request_hash, "execute-w0-c0")
            pending = build_architect_response(
                order, request_hash, status="execution_in_progress",
                execution_started=True, queue_mutated=None, operator_flags=flags,
            )
            pending["validation"] = {
                key: value for key, value in order.items() if key != "normalized_tasks"
            }
            with ArchitectResponseWriter(response_path) as writer:
                writer.write(pending)

            queue_path = outbox / "queue.json"
            queue = TaskQueue(JsonMemory(queue_path))
            queue.enqueue_many(order["normalized_tasks"])
            record = queue.claim_next(allowed_task_ids=set(order["task_ids"]))
            queue.fail(record["id"], "test failure", retryable=False)

            result = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=lambda *_: self.fail("recovery must not rerun a failed task"),
            )
            self.assertEqual(result["next_action"]["action"], "create_revised_order_from_failure_evidence")
            self.assertFalse(result["execution_replayed"])
            queue_task = result["response"]["evidence"]["queue_snapshot"]["tasks"][0]
            evidence = queue_task["report_evidence"]
            self.assertEqual(evidence["status"], "report_path_missing")
            revision = result["response"]["evidence"]["revision_context"]
            self.assertEqual(revision["context_type"], "botpyton.architect_revision_context")
            self.assertEqual(revision["source_order"]["order_id"], order["order_id"])
            self.assertEqual(revision["tasks"][0]["task_id"], record["id"])
            self.assertEqual(revision["tasks"][0]["task_payload_sha256"], record["idempotency_key"])
            self.assertTrue(revision["revision_requirements"]["new_order_id_required"])
            self.assertTrue(revision["revision_requirements"]["changed_task_payload_required"])
            self.assertFalse(revision["revision_requirements"]["local_approvals_inherited"])
            self.assertFalse(revision["execution_policy"]["may_execute"])

    def test_direct_module_rejects_overlapping_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            nested_outbox = root / "outbox"
            nested_outbox.mkdir()
            with self.assertRaisesRegex(ArchitectSpoolError, "must not contain one another"):
                run_order_spool(
                    inbox_path=root,
                    outbox_path=nested_outbox,
                    execute=False,
                    authorize_local_writes=False,
                    execute_project_code=False,
                    project_root=str(root),
                    memory_path=str(root / "state.json"),
                    check_timeout=10,
                    run_order=lambda *_: self.fail("runner must not be called"),
                )

    def test_only_json_inputs_are_considered(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            (inbox / "not-an-order.txt").write_text(json.dumps(packet()), encoding="utf-8")
            code, result = self.invoke(inbox, outbox)
            self.assertEqual(code, 0, result)
            self.assertEqual(result["spool_status"], "idle")
            self.assertEqual(list(outbox.glob("*.response.json")), [])

    def test_extra_permission_flag_is_not_silently_carried_into_review_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = main([
                    "--architect-inbox", str(inbox),
                    "--architect-outbox", str(outbox),
                    "--authorize-local-writes",
                ])
            self.assertEqual(code, 2)


    def test_recovery_uses_original_order_not_tampered_response_task_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inbox, outbox = root / "inbox", root / "outbox"
            inbox.mkdir()
            outbox.mkdir()
            raw = json.dumps(packet(), indent=2).encode("utf-8")
            (inbox / "interrupted.json").write_bytes(raw)
            request_hash = hashlib.sha256(raw).hexdigest()
            order = validate_architect_order(json.loads(raw.decode("utf-8")))
            queue_path = outbox / "queue.json"
            queue = TaskQueue(JsonMemory(queue_path))
            queue.enqueue_many(order["normalized_tasks"])

            flags = {
                "execute_architect_order": True,
                "authorize_local_writes": False,
                "execute_project_code": False,
            }
            response_path = _response_path(outbox, request_hash, "execute-w0-c0")
            pending = build_architect_response(
                order, request_hash, status="execution_in_progress",
                execution_started=True, queue_mutated=None, operator_flags=flags,
            )
            pending["validation"] = {
                key: value for key, value in order.items() if key != "normalized_tasks"
            }
            pending["validation"]["task_ids"] = ["FORGED-TASK-ID"]
            pending["queue_mutated"] = True
            pending["summary"] = order["summary"]
            with ArchitectResponseWriter(response_path) as writer:
                writer.write(pending)

            def no_replay(*_args):
                self.fail("response-integrity mismatch must not replay project tasks")

            result = run_order_spool(
                inbox_path=inbox, outbox_path=outbox,
                execute=True, authorize_local_writes=False, execute_project_code=False,
                project_root=str(inbox), memory_path=str(queue_path), check_timeout=10,
                run_order=no_replay,
            )
            self.assertEqual(result["status"], "recovery_required")
            self.assertFalse(result["execution_replayed"])
            response = result["response"]
            evidence = response["evidence"]
            self.assertEqual(evidence["response_binding_status"], "mismatch")
            self.assertIn("validation.task_ids", evidence["response_binding_mismatches"])
            self.assertIn("queue_mutated", evidence["response_binding_mismatches"])
            self.assertIsNone(response["queue_mutated"])
            self.assertEqual(evidence["task_ids_from_order"], ["SPOOL-TASK-001"])
            self.assertEqual(evidence["queue_snapshot"]["tasks"][0]["task_id"], "SPOOL-TASK-001")
            self.assertEqual(evidence["queue_snapshot"]["tasks"][0]["status"], "pending")
            self.assertEqual(response["next_action"]["action"], "inspect_response_integrity")
            saved_original = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_original["validation"]["task_ids"], ["FORGED-TASK-ID"])


    def test_portable_report_reference_is_verified_from_separate_data_root(self):
        from bot.architect_spool import _inspect_task_report

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            project = base / "project"
            project.mkdir()
            data_root = base / "PortableData" / ".cerebro"
            reports = data_root / "reports"
            reports.mkdir(parents=True)
            task_id = "PORTABLE-SPOOL-REPORT"
            safe_id = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:16]
            report = {
                "task_id": task_id,
                "status": "succeeded",
                "ok": True,
                "verification": {
                    "all_passed": True,
                    "checks": [{"type": "python_syntax", "ok": True}],
                },
            }
            (reports / f"{safe_id}.json").write_text(json.dumps(report), encoding="utf-8")
            report_ref = f"@botpyton-data/reports/{safe_id}.json"
            with patch.dict(os.environ, {"BOTPYTON_DATA_DIR": str(data_root)}, clear=False):
                evidence = _inspect_task_report(project, task_id, report_ref)
            self.assertEqual(evidence["status"], "verified_success")
            self.assertTrue(evidence["verified_success"])

    def test_portable_report_reference_is_rejected_without_portable_mode(self):
        from bot.architect_spool import _inspect_task_report

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            report_root = Path(temp)
            evidence = _inspect_task_report(
                report_root, "TASK-REPORT",
                "@botpyton-data/reports/0123456789abcdef.json",
            )
        self.assertEqual(evidence["status"], "portable_data_reference_without_portable_mode")
        self.assertFalse(evidence["verified_success"])


if __name__ == "__main__":
    unittest.main()
