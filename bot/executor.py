"""Allowlisted deterministic task executor. Task text is never executed as a command."""
from __future__ import annotations

import hmac
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .data_paths import data_path_reference, ensure_data_directory, get_app_data_root
from .diagnostics import diagnose_failure
from .fixes import apply_known_fix
from .local_changes import apply_local_change_plan
from .policy import PolicyError, validate_task
from .process_runner import ProcessRunnerError, run_process
from .project_checks import run_project_check
from .verifier import verify_python_files
from .verification import evaluate_verification_checks

_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "dist", "build"}
MAX_REPORTS = 16


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ActionFailure(RuntimeError):
    def __init__(self, message: str, *, log_text: str = ""):
        super().__init__(message)
        self.log_text = log_text or message


def _confirm_local_installation_human(task: dict[str, Any]) -> str:
    """Require a live typed confirmation that cannot be supplied by a queued task."""
    stream = sys.stdin
    if stream is None or not callable(getattr(stream, "isatty", None)) or not stream.isatty():
        raise PolicyError(
            "Local installation from the task queue requires a human confirmation in an interactive terminal"
        )
    task_id = task.get("id")
    if (
        not isinstance(task_id, str) or not task_id or len(task_id) > 80
        or any(not (char.isascii() and (char.isalnum() or char in "-_.")) for char in task_id)
    ):
        raise PolicyError("Task ID is not safe for the interactive installation confirmation prompt")
    challenge = f"INSTALL {task.get('local_installation_profile')} {task_id}"
    print(
        "A queued task requested a local installation. This is a separate human approval step.\n"
        f"To authorize this one execution, type exactly: {challenge}"
    )
    try:
        entered = input("> ").strip()
    except EOFError as exc:
        raise PolicyError("Human installation approval was not provided") from exc
    if not hmac.compare_digest(entered, challenge):
        raise PolicyError("Human installation approval did not match the one-time confirmation phrase")
    return challenge


class TaskExecutor:
    """Execute only fixed, source-controlled operations in a repository root."""

    def __init__(self, root: str | Path, *, test_timeout_seconds: int = 120):
        self.root = Path(root).resolve()
        self.data_root = get_app_data_root(self.root)
        self.test_timeout_seconds = max(1, min(int(test_timeout_seconds), 300))
        if not self.root.is_dir():
            raise ValueError(f"Repository root is not a directory: {self.root}")

    def execute(self, queue_record: dict[str, Any]) -> dict[str, Any]:
        task = queue_record.get("payload", queue_record)
        validate_task(task)
        action_results: list[dict[str, Any]] = []
        diagnostic = None
        failed_action = None
        error = None

        for action in task["allowed_actions"]:
            try:
                details = self._dispatch(action, task, queue_record)
                action_results.append({"action": action, "ok": True, "details": details})
            except ActionFailure as exc:
                failed_action = action
                error = str(exc)
                diagnostic = diagnose_failure(
                    exc.log_text, self.root,
                    attempt=queue_record.get("attempts", 1),
                    max_attempts=task.get("max_attempts", 3),
                )
                action_results.append({
                    "action": action, "ok": False, "error": error, "diagnostic": diagnostic
                })
                break
            except (OSError, ValueError, PolicyError) as exc:
                failed_action = action
                error = f"{type(exc).__name__}: {exc}"
                diagnostic = diagnose_failure(
                    error, self.root,
                    attempt=queue_record.get("attempts", 1),
                    max_attempts=task.get("max_attempts", 3),
                )
                action_results.append({
                    "action": action, "ok": False, "error": error, "diagnostic": diagnostic
                })
                break

        successful = failed_action is None
        report = {
            "schema_version": 1,
            "task_id": task["id"],
            "goal": task["goal"],
            "status": "succeeded" if successful else ("retryable_failure" if diagnostic and diagnostic["retryable"] else "failed"),
            "attempt": queue_record.get("attempts", 1),
            "max_attempts": task.get("max_attempts", 3),
            "failed_action": failed_action,
            "error": error,
            "diagnostic": diagnostic,
            "actions": action_results,
            "created_at": _now(),
            "ai_enabled": False,
            "external_ai_apis_enabled": False,
        }
        # Write a non-success provisional report so a crash during verification
        # cannot leave a false "succeeded" status on disk.
        if task.get("verification_checks"):
            report["status"] = "verification_pending"
            report["ok"] = False
        report_path = self._write_report(report)
        report["report_path"] = report_path
        verification = evaluate_verification_checks(
            task.get("verification_checks"), self.root,
            action_results=action_results, report_path=report_path,
        )
        report["verification"] = verification
        if verification["all_passed"] is True and successful:
            report["status"] = "succeeded"
        if verification["all_passed"] is False and successful:
            successful = False
            failed_action = "verify_success_conditions"
            failed_checks = [item for item in verification["checks"] if not item["ok"]]
            error = f"{len(failed_checks)} verification check(s) failed"
            diagnostic = diagnose_failure(error, self.root)
            report.update({
                "status": "failed",
                "failed_action": failed_action,
                "error": error,
                "diagnostic": diagnostic,
            })
        report["ok"] = successful
        self._write_report(report)
        return report

    def _dispatch(self, action: str, task: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        if action == "inspect_repository":
            return self._inspect_repository()
        if action == "validate_task":
            validate_task(task)
            return {"task_id": task["id"], "valid": True}
        if action == "run_tests":
            return self._run_tests()
        if action == "run_local_installation":
            if task.get("allow_local_installation") is not True:
                raise PolicyError("Local installation was not explicitly requested")
            confirmation = _confirm_local_installation_human(task)
            from .local_project_installation import run_local_project_installation
            result = run_local_project_installation(
                task.get("local_installation_profile", ""),
                task.get("local_installation_destination", r"%USERPROFILE%\source\botimagen-referencias-privadas"),
                execute=True,
            )
            result["human_approval"] = {
                "method": "interactive_typed_confirmation",
                "confirmed": True,
                "task_id": task["id"],
                "profile_id": task["local_installation_profile"],
                "confirmation_phrase": confirmation,
            }
            if result.get("status") != "succeeded":
                raise ActionFailure(
                    f"Local installation stopped with status {result.get('status', 'unknown')}",
                    log_text=json.dumps(result, ensure_ascii=False, sort_keys=True)[-50_000:],
                )
            return result
        if action == "run_project_check":
            check_id = task.get("project_check_id")
            if task.get("allow_project_code_execution") is not True:
                raise PolicyError("Project-code execution was not explicitly approved")
            result = run_project_check(
                check_id, self.root, execute_project_code=True,
                timeout_seconds=task.get("check_timeout_seconds", self.test_timeout_seconds),
                memory_limit_mb=task.get("child_memory_limit_mb"),
            )
            if not result["ok"]:
                raise ActionFailure(
                    f"Project check {check_id} failed with exit code {result['exit_code']}",
                    log_text=(result.get("stdout", "") + "\\n" + result.get("stderr", ""))[-50_000:],
                )
            return result
        if action == "apply_local_plan":
            plan = task.get("local_change_plan")
            if not isinstance(plan, dict):
                raise PolicyError("apply_local_plan requires a local_change_plan object")
            return apply_local_change_plan(plan, self.root)
        if action == "apply_reviewed_patch":
            from .patch_cycle import PatchCycleError, apply_patch_to_workspace
            try:
                result = apply_patch_to_workspace(task.get("reviewed_patch"), self.root)
            except PatchCycleError as exc:
                raise ActionFailure(
                    f"Reviewed patch failed: {exc}",
                    log_text=str(exc)[-50_000:],
                ) from exc
            if result.get("patch_applied") is not True:
                raise ActionFailure(
                    "Reviewed patch did not produce a verified change",
                    log_text=str(result)[-50_000:],
                )
            return result
        if action == "apply_known_fix":
            previous_error = record.get("last_error") or task.get("failure_context")
            if not previous_error:
                return {
                    "status": "no_previous_failure",
                    "automatic_source_edit_applied": False,
                    "message": "There is no recorded failure to recover from."
                }
            result = apply_known_fix(str(previous_error), self.root)
            if not result["applied"]:
                raise ActionFailure(
                    f"No safe deterministic fix was applied: {result['reason']}",
                    log_text="NO_SAFE_FIX_APPLIED without an actionable failure signature",
                )
            return result
        if action == "prepare_report":
            # The final report is always written after all actions; this marker records intent.
            return {"status": "final_report_will_be_written", "format": "json"}
        raise PolicyError(f"Action is not implemented: {action}")

    def _inspect_repository(self) -> dict[str, Any]:
        files: list[str] = []
        top_level: set[str] = set()
        suffix_counts: dict[str, int] = {}
        for directory, names, filenames in os.walk(self.root, topdown=True, followlinks=False):
            names[:] = sorted(name for name in names if name not in _SKIP_DIRS)
            for name in sorted(filenames):
                path = Path(directory) / name
                if path.is_symlink():
                    continue
                try:
                    relative = path.resolve().relative_to(self.root).as_posix()
                except ValueError:
                    continue
                files.append(relative)
                top_level.add(relative.split("/", 1)[0])
                suffix = path.suffix.lower() or "[no extension]"
                suffix_counts[suffix] = suffix_counts.get(suffix, 0) + 1
                if len(files) >= 10000:
                    break
            if len(files) >= 10000:
                break
        return {
            "root": str(self.root),
            "files_count": len(files),
            "truncated": len(files) >= 10000,
            "top_level_entries": sorted(top_level),
            "file_type_counts": dict(sorted(suffix_counts.items())),
            "python_syntax_errors": verify_python_files(self.root),
        }

    def _run_tests(self) -> dict[str, Any]:
        # Fixed argv only; the process runner strips credentials, caps output and
        # applies a Windows memory Job Object limit when available.
        argv = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
        try:
            completed = run_process(
                argv,
                cwd=self.root,
                allowed_root=self.root,
                approved_executables=[sys.executable],
                timeout_seconds=self.test_timeout_seconds,
                output_limit_bytes=12_000,
            )
        except ProcessRunnerError as exc:
            raise ActionFailure(
                f"Controlled test process could not run: {exc}",
                log_text=f"ProcessRunnerError: {exc}",
            ) from exc
        output = (completed["stdout"] + "\\n" + completed["stderr"]).strip()
        result = {
            "command_id": "python_unittest_discovery",
            "exit_code": completed["exit_code"],
            "stdout_tail": completed["stdout"],
            "stderr_tail": completed["stderr"],
            "stdout_truncated": completed["stdout_truncated"],
            "stderr_truncated": completed["stderr_truncated"],
            "timed_out": completed["timed_out"],
            "timeout_seconds": completed["timeout_seconds"],
            "process_memory_limit_mb": completed["process_memory_limit_mb"],
            "process_memory_limit_enforced": completed["process_memory_limit_enforced"],
        }
        if completed["timed_out"]:
            raise ActionFailure(
                f"Fixed unit-test command timed out after {self.test_timeout_seconds}s",
                log_text=output + "\\nTimeoutExpired",
            )
        if completed["exit_code"] != 0:
            raise ActionFailure(
                f"Fixed unit-test command failed with exit code {completed['exit_code']}",
                log_text=output,
            )
        return result

    def _write_report(self, report: dict[str, Any]) -> str:
        report_dir = ensure_data_directory("reports", data_root=self.data_root)
        # Hash the task ID to prevent separators or traversal in user-provided IDs.
        import hashlib
        safe_id = hashlib.sha256(str(report["task_id"]).encode("utf-8")).hexdigest()[:16]
        path = report_dir / f"{safe_id}.json"
        # A fixed sibling name lets concurrent/retried executions clobber each
        # other's staging file. Create a unique file in the same directory so
        # os.replace stays on-volume and each writer publishes only its own bytes.
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=report_dir
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            # Failed serialization, flush, or replacement must not leave stale
            # staging files. Do not mask the original publication exception if
            # the filesystem also refuses best-effort cleanup.
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        return data_path_reference(path, project_root=self.root, data_root=self.data_root)
