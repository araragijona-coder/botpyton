from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from bot import resource_manager
from bot.resource_manager import (
    ENV_MEMORY_LIMIT,
    ResourceManagerError,
    apply_environment_resource_limit,
    apply_process_tree_memory_limit,
    get_process_tree_resource_status,
    read_environment_memory_limit,
    validate_memory_limit_mb,
)


class ResourceManagerTests(unittest.TestCase):
    def setUp(self):
        self._saved = (
            resource_manager._ACTIVE_JOB_HANDLE,
            resource_manager._ACTIVE_JOB_KERNEL32,
            resource_manager._ACTIVE_LIMIT_MB,
        )
        resource_manager._ACTIVE_JOB_HANDLE = None
        resource_manager._ACTIVE_JOB_KERNEL32 = None
        resource_manager._ACTIVE_LIMIT_MB = None

    def tearDown(self):
        (
            resource_manager._ACTIVE_JOB_HANDLE,
            resource_manager._ACTIVE_JOB_KERNEL32,
            resource_manager._ACTIVE_LIMIT_MB,
        ) = self._saved

    def test_only_exact_2gb_and_4gb_profiles_are_accepted(self):
        self.assertEqual(validate_memory_limit_mb(2048), 2048)
        self.assertEqual(validate_memory_limit_mb(4096), 4096)
        for value in (None, True, False, 0, 64, 1024, 2047, 4095, 4097, 2048.0, "2048"):
            with self.subTest(value=value):
                with self.assertRaises(ResourceManagerError):
                    validate_memory_limit_mb(value)

    def test_environment_setting_is_optional_and_strict(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(read_environment_memory_limit())
        with mock.patch.dict(os.environ, {ENV_MEMORY_LIMIT: "2048"}, clear=True):
            self.assertEqual(read_environment_memory_limit(), 2048)
        with mock.patch.dict(os.environ, {ENV_MEMORY_LIMIT: "4096"}, clear=True):
            self.assertEqual(read_environment_memory_limit(), 4096)
        for value in ("2gb", "2048.0", "1024", "-1", "4096 MB"):
            with mock.patch.dict(os.environ, {ENV_MEMORY_LIMIT: value}, clear=True):
                with self.subTest(value=value):
                    with self.assertRaises(ResourceManagerError):
                        read_environment_memory_limit()

    def test_adaptive_environment_mode_does_not_create_a_job(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(apply_environment_resource_limit())
        self.assertEqual(get_process_tree_resource_status()["status"], "not_requested")

    def test_non_windows_explicit_cap_fails_closed(self):
        with mock.patch.object(resource_manager.os, "name", "posix"):
            with self.assertRaisesRegex(ResourceManagerError, "only on Windows"):
                apply_process_tree_memory_limit(2048)

    def test_low_memory_guard_blocks_before_creating_job(self):
        with mock.patch.object(resource_manager.os, "name", "nt"), \
             mock.patch.object(resource_manager, "_available_memory_bytes", return_value=2 * 1024**3), \
             mock.patch.object(resource_manager, "_create_windows_job") as create_job:
            with self.assertRaisesRegex(ResourceManagerError, "at least 3072 MB is required"):
                apply_process_tree_memory_limit(2048)
        create_job.assert_not_called()

    def test_unavailable_memory_measurement_fails_closed(self):
        with mock.patch.object(resource_manager.os, "name", "nt"), \
             mock.patch.object(resource_manager, "_available_memory_bytes", return_value=None), \
             mock.patch.object(resource_manager, "_create_windows_job") as create_job:
            with self.assertRaisesRegex(ResourceManagerError, "reliable available-memory"):
                apply_process_tree_memory_limit(2048)
        create_job.assert_not_called()

    def test_successful_cap_is_idempotent_and_cannot_change_without_restart(self):
        fake_kernel = object()
        with mock.patch.object(resource_manager.os, "name", "nt"), \
             mock.patch.object(resource_manager, "_available_memory_bytes", return_value=6 * 1024**3), \
             mock.patch.object(resource_manager, "_create_windows_job", return_value=(123, fake_kernel)) as create_job:
            first = apply_process_tree_memory_limit(2048)
            second = apply_process_tree_memory_limit(2048)
            self.assertEqual(first["status"], "enforced")
            self.assertEqual(second["memory_limit_mb"], 2048)
            self.assertTrue(second["children_terminated_when_botpyton_exits"])
            self.assertEqual(second["limit_kind"], "total_committed_memory_not_physical_ram_reservation")
            with self.assertRaisesRegex(ResourceManagerError, "cannot be changed.*restarting"):
                apply_process_tree_memory_limit(4096)
        create_job.assert_called_once_with(2048)

    def test_windows_job_api_sets_up_the_job_and_assigns_the_current_process(self):
        import ctypes

        kernel32 = mock.MagicMock()
        kernel32.CreateJobObjectW.return_value = 77
        kernel32.SetInformationJobObject.return_value = 1
        kernel32.GetCurrentProcess.return_value = 88
        kernel32.AssignProcessToJobObject.return_value = 1
        with mock.patch.object(ctypes, "WinDLL", return_value=kernel32, create=True):
            handle, used_kernel = resource_manager._create_windows_job(2048)
        self.assertEqual(handle, 77)
        self.assertIs(used_kernel, kernel32)
        kernel32.CreateJobObjectW.assert_called_once_with(None, None)
        kernel32.SetInformationJobObject.assert_called_once()
        self.assertEqual(kernel32.SetInformationJobObject.call_args.args[1], 9)
        kernel32.GetCurrentProcess.assert_called_once_with()
        kernel32.AssignProcessToJobObject.assert_called_once()
        self.assertEqual(kernel32.AssignProcessToJobObject.call_args.args, (77, 88))
        kernel32.CloseHandle.assert_not_called()

    def test_4gb_profile_rejects_a_32bit_size_t_before_creating_windows_job(self):
        import ctypes

        with mock.patch.object(ctypes, "sizeof", return_value=4):
            with self.assertRaisesRegex(ResourceManagerError, "requires a 64-bit Python runtime"):
                resource_manager._create_windows_job(4096)

    def test_windows_job_setup_failure_closes_unassigned_handle(self):
        import ctypes

        kernel32 = mock.MagicMock()
        kernel32.CreateJobObjectW.return_value = 77
        kernel32.SetInformationJobObject.return_value = 0
        with mock.patch.object(ctypes, "WinDLL", return_value=kernel32, create=True), \
             mock.patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(ResourceManagerError, "configure.*winerror 5"):
                resource_manager._create_windows_job(2048)
        kernel32.CloseHandle.assert_called_once_with(77)
        kernel32.AssignProcessToJobObject.assert_not_called()

    def test_cli_explicit_limit_fails_closed_and_reports_the_requested_profile(self):
        from bot.main import main

        output = StringIO()
        with mock.patch.object(os, "name", "posix"), redirect_stdout(output):
            exit_code = main(["--resource-memory-limit-mb", "2048", "--system-profile"])
        self.assertEqual(exit_code, 2)
        import json
        report = json.loads(output.getvalue())
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["requested_memory_limit_mb"], 2048)
        self.assertFalse(report["resource_limit_enforced"])
        self.assertFalse(report["network_used"])

    def test_environment_selected_limit_is_reported_when_platform_rejects_it(self):
        from bot.main import main

        output = StringIO()
        with mock.patch.object(os, "name", "posix"), \
             mock.patch.dict(os.environ, {ENV_MEMORY_LIMIT: "4096"}), \
             redirect_stdout(output):
            exit_code = main(["--system-profile"])
        self.assertEqual(exit_code, 2)
        import json
        report = json.loads(output.getvalue())
        self.assertEqual(report["requested_memory_limit_mb"], 4096)
        self.assertFalse(report["resource_limit_enforced"])

    def test_4gb_profile_requires_5120mb_available_and_is_applied_at_threshold(self):
        fake_kernel = object()
        with mock.patch.object(resource_manager.os, "name", "nt"), \
             mock.patch.object(resource_manager, "_available_memory_bytes", return_value=5 * 1024**3), \
             mock.patch.object(resource_manager, "_create_windows_job", return_value=(456, fake_kernel)) as create_job:
            status = apply_process_tree_memory_limit(4096)
        self.assertEqual(status["status"], "enforced")
        self.assertEqual(status["memory_limit_mb"], 4096)
        create_job.assert_called_once_with(4096)

    def test_windows_job_assignment_failure_closes_unassigned_handle(self):
        import ctypes

        kernel32 = mock.MagicMock()
        kernel32.CreateJobObjectW.return_value = 77
        kernel32.SetInformationJobObject.return_value = 1
        kernel32.GetCurrentProcess.return_value = 88
        kernel32.AssignProcessToJobObject.return_value = 0
        with mock.patch.object(ctypes, "WinDLL", return_value=kernel32, create=True), \
             mock.patch.object(ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaisesRegex(ResourceManagerError, "place BotPyton.*winerror 5"):
                resource_manager._create_windows_job(2048)
        kernel32.CloseHandle.assert_called_once_with(77)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object integration test")
    def test_real_windows_process_tree_job_object_is_applied_in_isolated_process(self):
        available = resource_manager._available_memory_bytes()
        if available is None or available < 3 * 1024**3:
            self.skipTest("Less than 3072 MB of available physical memory for the 2 GB test profile")

        environment = os.environ.copy()
        environment.pop(ENV_MEMORY_LIMIT, None)
        script = (
            "import json; "
            "from bot.resource_manager import apply_process_tree_memory_limit; "
            "print(json.dumps(apply_process_tree_memory_limit(2048), sort_keys=True))"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        status = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(status["status"], "enforced")
        self.assertEqual(status["memory_limit_mb"], 2048)
        self.assertEqual(status["scope"], "botpyton_process_and_descendants")
        self.assertEqual(status["mechanism"], "windows_job_object_job_memory_limit")

    def test_windows_launcher_errorlevel_order_preserves_2gb_and_4gb_choices(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("BOTPYTON.bat", "BOTPYTON-CLI.bat"):
            source = (root / name).read_text(encoding="utf-8")
            two_gb = source.index('if errorlevel 2 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=2048"')
            four_gb = source.index('if errorlevel 3 set "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB=4096"')
            self.assertLess(two_gb, four_gb, f"{name} must process errorlevel 2 before errorlevel 3")
            self.assertIn("memoria comprometida total", source)

    def test_job_creation_failure_does_not_report_an_enforced_limit(self):
        with mock.patch.object(resource_manager.os, "name", "nt"), \
             mock.patch.object(resource_manager, "_available_memory_bytes", return_value=6 * 1024**3), \
             mock.patch.object(resource_manager, "_create_windows_job", side_effect=ResourceManagerError("assignment denied")):
            with self.assertRaisesRegex(ResourceManagerError, "assignment denied"):
                apply_process_tree_memory_limit(2048)
        self.assertEqual(get_process_tree_resource_status()["status"], "not_requested")


if __name__ == "__main__":
    unittest.main()
