import os
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch, Mock

from bot.pc_care import get_cleanup_preview, get_pc_care_report, read_installed_applications, read_startup_entries, read_top_processes, scan_stale_files


class PcCareTests(unittest.TestCase):
    def test_stale_file_estimate_includes_only_files_older_than_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_file = root / "old.tmp"
            new_file = root / "new.tmp"
            old_file.write_bytes(b"old-data")
            new_file.write_bytes(b"new-data")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 9 * 86400, now - 9 * 86400))
            os.utime(new_file, (now - 2 * 86400, now - 2 * 86400))

            result = scan_stale_files(root, now=now)

            self.assertEqual(result["status"], "scan_complete")
            self.assertEqual(result["candidate_files"], 1)
            self.assertEqual(result["candidate_bytes"], len(b"old-data"))

    def test_scan_is_bounded_and_marks_a_partial_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(5):
                (root / f"{index}.tmp").write_text("x", encoding="utf-8")
            now = 1_700_000_000.0
            for item in root.iterdir():
                os.utime(item, (now - 9 * 86400, now - 9 * 86400))

            result = scan_stale_files(root, now=now, max_entries=2)

            self.assertEqual(result["status"], "scan_partial")
            self.assertTrue(result["scan_limited"])
            self.assertLessEqual(result["entries_examined"], 2)

    def test_non_windows_startup_inventory_is_explicitly_unsupported(self):
        result = read_startup_entries(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertEqual(result["items_count"], 0)

    def test_cleanup_preview_lists_old_temp_files_without_deleting_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_file = root / "old.tmp"
            old_file.write_bytes(b"temporary")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            result = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            self.assertEqual(result["status"], "preview_complete")
            self.assertEqual(result["candidate_count"], 1)
            self.assertEqual(result["candidates"][0]["path"], str(old_file.resolve()))
            self.assertEqual(result["files_deleted"], 0)
            self.assertTrue(old_file.exists())

    def test_cleanup_preview_excludes_browser_cache_and_personal_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_file = root / "old.tmp"
            old_file.write_bytes(b"not eligible")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            result = get_cleanup_preview(
                scan_roots=[("Chrome default-profile cache", root), ("downloads", root)],
                now=now,
            )
        self.assertEqual(result["candidate_count"], 0)
        self.assertEqual(len(result["skipped_roots"]), 2)

    def test_cleanup_preview_enforces_candidate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = 1_700_000_000.0
            for index in range(4):
                item = root / f"{index}.tmp"
                item.write_bytes(b"x")
                os.utime(item, (now - 12 * 86400, now - 12 * 86400))
            result = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now, max_candidates=2)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["status"], "preview_partial")

    def test_non_windows_application_inventory_is_explicitly_unsupported(self):
        result = read_installed_applications(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertEqual(result["items_count"], 0)

    def test_application_inventory_limit_is_validated(self):
        with self.assertRaises(ValueError):
            read_installed_applications(windows=False, limit=0)

    def test_non_windows_process_inventory_is_explicitly_unsupported(self):
        result = read_top_processes(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertEqual(result["items_count"], 0)

    @patch("bot.pc_care.subprocess.run")
    def test_process_inventory_sorts_by_memory_and_limits_output(self, run):
        run.return_value = Mock(
            returncode=0,
            stdout='"small.exe","21","Console","1","1,024 K"\n"large.exe","42","Console","1","20,480 K"\n',
        )
        result = read_top_processes(windows=True, limit=1)
        self.assertEqual(result["status"], "collected")
        self.assertEqual(result["items_count"], 2)
        self.assertEqual(result["returned_count"], 1)
        self.assertEqual(result["items"][0]["name"], "large.exe")
        self.assertEqual(result["items"][0]["pid"], 42)
        run.assert_called_once()
        self.assertFalse(run.call_args.kwargs["shell"])

    @patch("bot.pc_care.subprocess.run")
    def test_process_inventory_handles_timeout_without_modifying_processes(self, run):
        import subprocess
        run.side_effect = subprocess.TimeoutExpired(cmd="tasklist", timeout=5)
        result = read_top_processes(windows=True)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["items"], [])

    def test_report_never_claims_to_have_modified_the_pc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = get_pc_care_report(
                scan_roots=[("test folder", root)],
                startup_items={"status": "collected", "items": [], "items_count": 0},
                windows=False,
                now=1_700_000_000.0,
            )
        self.assertTrue(report["read_only"])
        self.assertFalse(report["network_used"])
        self.assertFalse(report["ai_enabled"])
        self.assertEqual(report["files_deleted"], 0)
        self.assertFalse(report["settings_changed"])
        self.assertFalse(report["drivers_updated"])
        self.assertFalse(report["applications_updated"])
        self.assertEqual(report["status"], "unsupported_platform")
        self.assertEqual(report["driver_updates"]["status"], "not_checked_non_windows")

    def test_missing_directory_is_not_reported_as_reclaimable(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing"
            result = scan_stale_files(missing)
        self.assertEqual(result["status"], "not_present")
        self.assertEqual(result["candidate_files"], 0)
        self.assertEqual(result["candidate_bytes"], 0)


    def test_quarantine_requires_exact_confirmation_and_does_not_move_on_mismatch(self):
        from bot.pc_care import quarantine_cleanup_candidates, QUARANTINE_CONFIRMATION
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / "temporary"
            temp_root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            old_file = temp_root / "old.tmp"
            old_file.write_bytes(b"old data")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)
            with self.assertRaises(ValueError):
                quarantine_cleanup_candidates(
                    preview, confirmation="yes", scan_roots=[("temporary files", temp_root)],
                    quarantine_root=quarantine_root, now=now, audit_dir=Path(tmp) / "audit",
                )
            self.assertTrue(old_file.exists())
            self.assertFalse(quarantine_root.exists())
            self.assertEqual(QUARANTINE_CONFIRMATION, "QUARANTINE OLD TEMP FILES")

    def test_quarantine_and_restore_round_trip_with_manifest(self):
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, RESTORE_CONFIRMATION,
            quarantine_cleanup_candidates, restore_quarantined_files,
        )
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / "temporary"
            temp_root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            old_file = temp_root / "old.tmp"
            old_file.write_bytes(b"old data to restore")
            now = 1_700_000_000.0
            old_mtime = now - 12 * 86400
            os.utime(old_file, (old_mtime, old_mtime))
            original_bytes = old_file.read_bytes()
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)
            result = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", temp_root)],
                quarantine_root=quarantine_root, now=now, audit_dir=Path(tmp) / "audit",
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["files_quarantined"], 1)
            self.assertFalse(old_file.exists())
            manifest_path = Path(result["manifest_path"])
            self.assertTrue(manifest_path.is_file())
            self.assertTrue((manifest_path.parent / "0001-old.tmp").is_file())
            restored = restore_quarantined_files(
                manifest_path, confirmation=RESTORE_CONFIRMATION,
                scan_roots=[("temporary files", temp_root)], audit_dir=Path(tmp) / "audit",
            )
            self.assertEqual(restored["status"], "restored")
            self.assertEqual(restored["files_restored"], 1)
            self.assertTrue(old_file.is_file())
            self.assertEqual(old_file.read_bytes(), original_bytes)
            self.assertFalse((manifest_path.parent / "0001-old.tmp").exists())

    def test_restore_manifest_failure_after_move_is_reported_and_reconciled(self):
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, RESTORE_CONFIRMATION,
            _write_quarantine_manifest, quarantine_cleanup_candidates,
            preview_quarantined_restore, restore_quarantined_files,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            temp_root = base / "temporary"
            temp_root.mkdir()
            quarantine_root = base / "Quarantine"
            old_file = temp_root / "old.tmp"
            old_file.write_bytes(b"recover me after manifest failure")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", temp_root)],
                quarantine_root=quarantine_root, now=now, audit_dir=base / "audit",
            )
            self.assertEqual(moved["status"], "completed")
            manifest_path = Path(moved["manifest_path"])
            manifest = __import__("json").loads(manifest_path.read_text(encoding="utf-8"))
            quarantined = manifest_path.parent / manifest["items"][0]["quarantine_name"]
            self.assertTrue(quarantined.is_file())

            calls = 0
            real_write = _write_quarantine_manifest

            def fail_after_move(path, data):
                nonlocal calls
                calls += 1
                # Save "restoring" before the move, then fail the post-move
                # update and final status update, simulating a full/unavailable disk.
                if calls >= 2:
                    raise OSError("injected manifest disk failure")
                return real_write(path, data)

            with patch("bot.pc_care._write_quarantine_manifest", side_effect=fail_after_move):
                failed = restore_quarantined_files(
                    manifest_path, confirmation=RESTORE_CONFIRMATION,
                    scan_roots=[("temporary files", temp_root)], audit_dir=base / "audit",
                )

            self.assertEqual(calls, 3)
            self.assertEqual(failed["status"], "manifest_write_failed", failed)
            self.assertEqual(failed["files_restored"], 1)
            self.assertEqual(failed["files_reconciled"], 0)
            self.assertTrue(old_file.is_file())
            self.assertEqual(old_file.read_bytes(), b"recover me after manifest failure")
            self.assertFalse(quarantined.exists())

            durable = __import__("json").loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(durable["items"][0]["status"], "restoring")
            restore_preview = preview_quarantined_restore(
                manifest_path, scan_roots=[("temporary files", temp_root)]
            )
            self.assertEqual(restore_preview["status"], "preview_complete")
            self.assertEqual(restore_preview["ready_count"], 0)
            self.assertEqual(restore_preview["reconcile_count"], 1)
            self.assertEqual(restore_preview["items"][0]["status"], "reconcile_manifest_state")

            reconciled = restore_quarantined_files(
                manifest_path, confirmation=RESTORE_CONFIRMATION,
                scan_roots=[("temporary files", temp_root)], audit_dir=base / "audit",
            )
            self.assertEqual(reconciled["status"], "reconciled", reconciled)
            self.assertEqual(reconciled["files_restored"], 0)
            self.assertEqual(reconciled["files_reconciled"], 1)
            self.assertEqual(old_file.read_bytes(), b"recover me after manifest failure")
            self.assertFalse(quarantined.exists())
            final_manifest = __import__("json").loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(final_manifest["items"][0]["status"], "restored")
            self.assertEqual(final_manifest["status"], "restored")

    def test_manifest_temporary_file_is_cleaned_when_atomic_publication_fails(self):
        from bot.pc_care import _write_quarantine_manifest
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            manifest_path = directory / "manifest.json"
            manifest_path.write_text('{"previous": true}\n', encoding="utf-8")
            with patch("bot.pc_care.os.replace", side_effect=OSError("injected replace failure")):
                with self.assertRaises(OSError):
                    _write_quarantine_manifest(manifest_path, {"status": "new"})
            self.assertEqual(manifest_path.read_text(encoding="utf-8"), '{"previous": true}\n')
            self.assertEqual([path.name for path in directory.iterdir()], ["manifest.json"])

    def test_quarantine_initial_manifest_failure_does_not_move_files_or_leave_empty_session(self):
        from bot.pc_care import QUARANTINE_CONFIRMATION, quarantine_cleanup_candidates
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            temp_root = base / "temporary"
            temp_root.mkdir()
            quarantine_root = base / "Quarantine"
            first = temp_root / "first.tmp"
            first.write_bytes(b"keep first")
            now = 1_700_000_000.0
            os.utime(first, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)

            with patch("bot.pc_care._write_quarantine_manifest", side_effect=OSError("injected disk full")):
                result = quarantine_cleanup_candidates(
                    preview, confirmation=QUARANTINE_CONFIRMATION,
                    scan_roots=[("temporary files", temp_root)],
                    quarantine_root=quarantine_root, now=now, audit_dir=base / "audit",
                )

            self.assertEqual(result["status"], "manifest_write_failed")
            self.assertEqual(result["files_quarantined"], 0)
            self.assertEqual(result["files_skipped"], 1)
            self.assertIsNone(result["manifest_path"])
            self.assertTrue(first.is_file())
            self.assertEqual(first.read_bytes(), b"keep first")
            self.assertEqual(list(quarantine_root.iterdir()), [])

    def test_quarantine_post_move_manifest_value_error_stops_later_moves_and_reports_counts(self):
        import json
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, _write_quarantine_manifest,
            quarantine_cleanup_candidates, preview_quarantined_restore,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            temp_root = base / "temporary"
            temp_root.mkdir()
            quarantine_root = base / "Quarantine"
            first = temp_root / "first.tmp"
            second = temp_root / "second.tmp"
            for path, payload in ((first, b"first original"), (second, b"second original")):
                path.write_bytes(payload)
                old = 1_700_000_000.0 - 12 * 86400
                os.utime(path, (old, old))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=1_700_000_000.0)
            preview["candidates"] = sorted(preview["candidates"], key=lambda item: item["path"])
            real_write = _write_quarantine_manifest
            calls = 0

            def fail_post_move(path, manifest):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise ValueError("injected manifest validation failure")
                return real_write(path, manifest)

            with patch("bot.pc_care._write_quarantine_manifest", side_effect=fail_post_move):
                result = quarantine_cleanup_candidates(
                    preview, confirmation=QUARANTINE_CONFIRMATION,
                    scan_roots=[("temporary files", temp_root)],
                    quarantine_root=quarantine_root, now=1_700_000_000.0,
                    audit_dir=base / "audit",
                )

            self.assertEqual(calls, 3, "stop after the failing item, then save one final partial manifest")
            self.assertEqual(result["status"], "manifest_write_failed", result)
            self.assertEqual(result["files_quarantined"], 1)
            self.assertEqual(result["manifest_status"], "partial")
            self.assertEqual(result["manifest_error_type"], "ValueError")
            self.assertFalse(first.exists())
            self.assertTrue(second.is_file(), "later candidates must not be moved after persistence fails")
            self.assertEqual(second.read_bytes(), b"second original")

            manifest_path = Path(result["manifest_path"])
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "partial")
            self.assertEqual(
                sorted(item["status"] for item in manifest["items"]),
                ["pending", "quarantined"],
            )
            restore_preview = preview_quarantined_restore(
                manifest_path, scan_roots=[("temporary files", temp_root)]
            )
            self.assertEqual(restore_preview["ready_count"], 1)
            self.assertGreaterEqual(restore_preview["files_skipped"], 1)
            quarantined = manifest_path.parent / next(
                item["quarantine_name"] for item in manifest["items"]
                if Path(item["original_path"]).name == first.name
            )
            self.assertTrue(quarantined.is_file())
            self.assertEqual(quarantined.read_bytes(), b"first original")

    def test_quarantine_stops_after_skip_state_manifest_failure_before_any_move(self):
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, _safe_regular_file_info,
            _write_quarantine_manifest, quarantine_cleanup_candidates,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            temp_root = base / "temporary"
            temp_root.mkdir()
            quarantine_root = base / "Quarantine"
            changed = temp_root / "a-changed.tmp"
            untouched = temp_root / "b-untouched.tmp"
            now = 1_700_000_000.0
            for path in (changed, untouched):
                path.write_bytes(b"old bytes")
                os.utime(path, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)
            preview["candidates"] = sorted(preview["candidates"], key=lambda item: item["path"])
            real_info = _safe_regular_file_info
            info_calls = 0

            def change_after_prevalidation(path, root):
                nonlocal info_calls
                info_calls += 1
                # Each candidate is checked once before hashing and once after.
                # The first loop-time check is call 5; mutate the first file then,
                # so the source changes after selection but before the atomic move.
                if info_calls == 5:
                    changed.write_bytes(b"changed after validation")
                    os.utime(changed, (now, now))
                return real_info(path, root)

            real_write = _write_quarantine_manifest
            writes = 0

            def fail_skip_transition(path, manifest):
                nonlocal writes
                writes += 1
                if writes == 2:
                    raise OSError("injected access denied")
                return real_write(path, manifest)

            with (
                patch("bot.pc_care._safe_regular_file_info", side_effect=change_after_prevalidation),
                patch("bot.pc_care._write_quarantine_manifest", side_effect=fail_skip_transition),
            ):
                result = quarantine_cleanup_candidates(
                    preview, confirmation=QUARANTINE_CONFIRMATION,
                    scan_roots=[("temporary files", temp_root)],
                    quarantine_root=quarantine_root, now=now, audit_dir=base / "audit",
                )

            self.assertEqual(result["status"], "manifest_write_failed", result)
            self.assertEqual(result["files_quarantined"], 0)
            self.assertEqual(result["files_skipped"], 1)
            self.assertEqual(writes, 3, "initial manifest, failed skip transition, final partial manifest")
            self.assertTrue(changed.is_file())
            self.assertEqual(changed.read_bytes(), b"changed after validation")
            self.assertTrue(untouched.is_file(), "no later candidate should move after state persistence fails")
            self.assertEqual(untouched.read_bytes(), b"old bytes")

    def test_restore_preview_rejects_embedded_nul_in_quarantine_name(self):
        import json
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, _quarantine_manifest_digest,
            quarantine_cleanup_candidates, preview_quarantined_restore,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            temp_root = base / "temporary"
            temp_root.mkdir()
            original = temp_root / "old.tmp"
            original.write_bytes(b"preserve during malformed-manifest check")
            now = 1_700_000_000.0
            os.utime(original, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", temp_root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", temp_root)],
                quarantine_root=base / "Quarantine", now=now, audit_dir=base / "audit",
            )
            self.assertEqual(moved["status"], "completed")
            manifest_path = Path(moved["manifest_path"])
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            real_quarantine_name = manifest["items"][0]["quarantine_name"]
            self.assertTrue((manifest_path.parent / real_quarantine_name).is_file())

            # A valid checksummed manifest may still contain an impossible path.
            # Preview must skip that entry rather than crash or touch file data.
            manifest["items"][0]["quarantine_name"] = "invalid" + chr(0) + "-name.tmp"
            manifest["manifest_sha256"] = _quarantine_manifest_digest(manifest)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

            result = preview_quarantined_restore(
                manifest_path, scan_roots=[("temporary files", temp_root)]
            )

            self.assertEqual(result["status"], "preview_partial")
            self.assertEqual(result["ready_count"], 0)
            self.assertEqual(result["items"][0]["status"], "skipped_unapproved_manifest_path")
            self.assertFalse(original.exists())
            self.assertTrue((manifest_path.parent / real_quarantine_name).is_file())

    def test_quarantine_rejects_partial_preview(self):
        from bot.pc_care import quarantine_cleanup_candidates, QUARANTINE_CONFIRMATION
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            old_file = root / "old.tmp"
            old_file.write_bytes(b"x")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now, max_candidates=1)
            preview["status"] = "preview_partial"
            with self.assertRaises(ValueError):
                quarantine_cleanup_candidates(
                    preview, confirmation=QUARANTINE_CONFIRMATION,
                    scan_roots=[("temporary files", root)],
                    quarantine_root=Path(tmp) / "Quarantine", now=now, audit_dir=Path(tmp) / "audit",
                )
            self.assertTrue(old_file.exists())

    def test_quarantine_skips_file_changed_since_preview(self):
        from bot.pc_care import quarantine_cleanup_candidates, QUARANTINE_CONFIRMATION
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            old_file = root / "old.tmp"
            old_file.write_bytes(b"x")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            old_file.write_bytes(b"changed size after preview")
            result = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)],
                quarantine_root=Path(tmp) / "Quarantine", now=now, audit_dir=Path(tmp) / "audit",
            )
            self.assertEqual(result["files_quarantined"], 0)
            self.assertTrue(old_file.exists())
            self.assertEqual(result["files_skipped"], 1)

    def test_restore_never_overwrites_an_existing_original_path(self):
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, RESTORE_CONFIRMATION,
            quarantine_cleanup_candidates, restore_quarantined_files,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            old_file = root / "old.tmp"
            old_file.write_bytes(b"original")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)],
                quarantine_root=quarantine_root, now=now, audit_dir=Path(tmp) / "audit",
            )
            self.assertEqual(moved["files_quarantined"], 1)
            old_file.write_bytes(b"user's new file")
            restored = restore_quarantined_files(
                moved["manifest_path"], confirmation=RESTORE_CONFIRMATION,
                scan_roots=[("temporary files", root)], audit_dir=Path(tmp) / "audit",
            )
            self.assertEqual(restored["files_restored"], 0)
            self.assertEqual(old_file.read_bytes(), b"user's new file")
            self.assertEqual(restored["files_skipped"], 1)


    def test_cleanup_execution_root_must_be_canonical_windows_user_temp(self):
        from bot.pc_care import _is_conventional_temp_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_app_data = root / "AppData" / "Local"
            canonical_temp = local_app_data / "Temp"
            personal_documents = root / "Documents"
            canonical_temp.mkdir(parents=True)
            personal_documents.mkdir()
            env = {"LOCALAPPDATA": str(local_app_data), "TEMP": str(personal_documents)}
            self.assertTrue(_is_conventional_temp_path(canonical_temp, env=env, windows=True))
            self.assertFalse(_is_conventional_temp_path(personal_documents, env=env, windows=True))
            self.assertFalse(_is_conventional_temp_path(canonical_temp, env=env, windows=False))


    def test_update_check_is_unsupported_off_windows_and_does_not_start_process(self):
        from bot.pc_care import check_application_updates
        with patch("bot.pc_care.subprocess.run") as run:
            with patch("bot.pc_care.shutil.which") as which:
                result = check_application_updates(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertEqual(result["updates_installed"], 0)
        run.assert_not_called()
        which.assert_not_called()

    def test_update_check_verifies_trusted_source_and_runs_listing_only(self):
        import json
        from bot.pc_care import check_application_updates
        with tempfile.TemporaryDirectory() as tmp:
            alias = Path(tmp) / "Microsoft" / "WindowsApps" / "winget.exe"
            source_json = json.dumps({
                "Name": "winget",
                "Arg": "https://cdn.winget.microsoft.com/cache",
                "Type": "Microsoft.PreIndexed.Package",
                "TrustLevel": ["Trusted", "StoreOrigin"],
            })
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                with patch("bot.pc_care.shutil.which", return_value=str(alias)):
                    with patch("bot.pc_care.subprocess.run") as run:
                        run.side_effect = [
                            Mock(returncode=0, stdout=source_json, stderr=""),
                            Mock(returncode=0, stdout="Name  Id  Version  Available  Source\nExample App  Example.App  1.0  1.1  winget", stderr=""),
                        ]
                        result = check_application_updates(windows=True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["network_access_requested"])
        self.assertFalse(result["software_changes_made"])
        self.assertEqual(result["updates_installed"], 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0][1:4], ["source", "export", "winget"])
        listing_command = run.call_args_list[1].args[0]
        self.assertIn("list", listing_command)
        self.assertIn("--upgrade-available", listing_command)
        self.assertIn("--source", listing_command)
        self.assertNotIn("install", listing_command)
        self.assertNotIn("upgrade", listing_command)
        self.assertNotIn("--all", listing_command)
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_update_check_refuses_untrusted_or_custom_source(self):
        import json
        from bot.pc_care import check_application_updates
        with tempfile.TemporaryDirectory() as tmp:
            alias = Path(tmp) / "Microsoft" / "WindowsApps" / "winget.exe"
            source_json = json.dumps({
                "Name": "winget",
                "Arg": "https://example.invalid/cache",
                "Type": "Microsoft.PreIndexed.Package",
                "TrustLevel": ["Trusted"],
            })
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                with patch("bot.pc_care.shutil.which", return_value=str(alias)):
                    with patch("bot.pc_care.subprocess.run") as run:
                        run.return_value = Mock(returncode=0, stdout=source_json, stderr="")
                        result = check_application_updates(windows=True)
        self.assertEqual(result["status"], "source_untrusted")
        self.assertEqual(run.call_count, 1)
        self.assertFalse(result["network_access_requested"])

    def test_update_check_timeout_is_bounded_and_never_installs(self):
        import json
        import subprocess
        from bot.pc_care import check_application_updates
        with tempfile.TemporaryDirectory() as tmp:
            alias = Path(tmp) / "Microsoft" / "WindowsApps" / "winget.exe"
            source_json = json.dumps({
                "Name": "winget",
                "Arg": "https://cdn.winget.microsoft.com/cache",
                "Type": "Microsoft.PreIndexed.Package",
                "TrustLevel": ["Trusted"],
            })
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                with patch("bot.pc_care.shutil.which", return_value=str(alias)):
                    with patch("bot.pc_care.subprocess.run") as run:
                        run.side_effect = [
                            Mock(returncode=0, stdout=source_json, stderr=""),
                            subprocess.TimeoutExpired(cmd="winget", timeout=30),
                        ]
                        result = check_application_updates(windows=True)
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["network_access_requested"])
        self.assertEqual(result["updates_installed"], 0)

    def test_quarantine_manifest_contains_sha256_and_audit_is_verified(self):
        import hashlib
        import json
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, _persist_pc_care_audit_event, read_pc_care_audit,
            quarantine_cleanup_candidates,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            audit_dir = Path(tmp) / "audit"
            old_file = root / "old.tmp"
            content = b"recoverable payload"
            old_file.write_bytes(content)
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            result = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)], quarantine_root=quarantine_root,
                now=now, audit_dir=audit_dir,
            )
            self.assertEqual(result["status"], "completed")
            manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["items"][0]["sha256"], hashlib.sha256(content).hexdigest())
            event = _persist_pc_care_audit_event(
                "restore", "started", "test-only", item_count=1, audit_dir=audit_dir,
            )
            self.assertEqual(event["integrity"], "written")
            audit = read_pc_care_audit(audit_dir=audit_dir)
            self.assertEqual(audit["integrity_status"], "verified")
            self.assertGreaterEqual(audit["records_returned"], 3)
            self.assertTrue(all("path" not in item for item in audit["items"]))

    def test_restore_rejects_tampered_quarantine_content_by_sha256(self):
        from bot.pc_care import (
            QUARANTINE_CONFIRMATION, RESTORE_CONFIRMATION,
            quarantine_cleanup_candidates, restore_quarantined_files,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            audit_dir = Path(tmp) / "audit"
            original = root / "tamper.tmp"
            original.write_bytes(b"original")
            now = 1_700_000_000.0
            os.utime(original, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)], quarantine_root=quarantine_root,
                now=now, audit_dir=audit_dir,
            )
            self.assertEqual(moved["files_quarantined"], 1)
            stored = Path(moved["manifest_path"]).parent / "0001-tamper.tmp"
            stored.write_bytes(b"tampered")
            result = restore_quarantined_files(
                moved["manifest_path"], confirmation=RESTORE_CONFIRMATION,
                scan_roots=[("temporary files", root)], audit_dir=audit_dir,
            )
            self.assertEqual(result["files_restored"], 0)
            self.assertEqual(result["files_skipped"], 1)
            self.assertIn(result["items"][0]["status"], {"skipped_integrity_mismatch", "skipped_quarantine_file_changed"})
            self.assertFalse(original.exists())
            self.assertTrue(stored.exists())

    def test_restore_preview_is_read_only_and_detects_destination_conflict(self):
        from bot.pc_care import QUARANTINE_CONFIRMATION, quarantine_cleanup_candidates, preview_quarantined_restore
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            quarantine_root = Path(tmp) / "Quarantine"
            old_file = root / "conflict.tmp"
            old_file.write_bytes(b"original")
            now = 1_700_000_000.0
            os.utime(old_file, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)], quarantine_root=quarantine_root,
                now=now, audit_dir=Path(tmp) / "audit",
            )
            stored = Path(moved["manifest_path"]).parent / "0001-conflict.tmp"
            old_file.write_bytes(b"new file created after quarantine")
            before = old_file.read_bytes()
            dry_run = preview_quarantined_restore(
                moved["manifest_path"], scan_roots=[("temporary files", root)],
            )
            self.assertTrue(dry_run["read_only"])
            self.assertEqual(dry_run["ready_count"], 0)
            self.assertEqual(dry_run["files_restored"], 0)
            self.assertEqual(dry_run["items"][0]["status"], "skipped_destination_exists_or_unsafe")
            self.assertEqual(old_file.read_bytes(), before)
            self.assertTrue(stored.exists())

    def test_audit_event_never_overwrites_destination_created_during_write(self):
        from bot.pc_care import _persist_pc_care_audit_event

        with tempfile.TemporaryDirectory() as tmp:
            audit_dir = Path(tmp) / "audit"
            audit_dir.mkdir()
            final_path = audit_dir / f"event-{__import__('time').time_ns()}-quarantine-started.json"
            # The event id is generated inside the function, so inject the collision
            # at the exclusive-link step after the initial existence check.
            sentinel = b"keep existing audit data"
            real_link = os.link

            def create_collision_then_link(source, destination, *args, **kwargs):
                Path(destination).write_bytes(sentinel)
                return real_link(source, destination, *args, **kwargs)

            with patch("bot.pc_care.os.link", side_effect=create_collision_then_link):
                with self.assertRaises(FileExistsError):
                    _persist_pc_care_audit_event(
                        "quarantine", "started", "test-only", audit_dir=audit_dir
                    )

            event_files = list(audit_dir.glob("event-*.json"))
            self.assertEqual(len(event_files), 1)
            self.assertEqual(event_files[0].read_bytes(), sentinel)
            self.assertEqual(list(audit_dir.glob(".event-*.tmp")), [])

    def test_audit_detects_modified_event_checksum(self):
        import json
        from bot.pc_care import _persist_pc_care_audit_event, read_pc_care_audit
        with tempfile.TemporaryDirectory() as tmp:
            audit_dir = Path(tmp) / "audit"
            _persist_pc_care_audit_event("quarantine", "started", "in_progress", audit_dir=audit_dir)
            event_path = next(audit_dir.glob("event-*.json"))
            data = json.loads(event_path.read_text(encoding="utf-8"))
            data["status"] = "altered"
            event_path.write_text(json.dumps(data), encoding="utf-8")
            result = read_pc_care_audit(audit_dir=audit_dir)
            self.assertEqual(result["status"], "integrity_error")
            self.assertEqual(result["integrity_status"], "error")
            self.assertEqual(result["items"][0]["integrity"], "failed")


    def test_no_replace_move_preserves_an_existing_destination(self):
        from bot.pc_care import _move_no_replace
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.tmp"
            destination = Path(tmp) / "destination.tmp"
            source.write_bytes(b"source content")
            destination.write_bytes(b"keep existing content")
            with self.assertRaises(FileExistsError):
                _move_no_replace(source, destination)
            self.assertEqual(source.read_bytes(), b"source content")
            self.assertEqual(destination.read_bytes(), b"keep existing content")


    def test_restore_preview_rejects_manifest_checksum_tampering(self):
        import json
        from bot.pc_care import QUARANTINE_CONFIRMATION, quarantine_cleanup_candidates, preview_quarantined_restore
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary"
            root.mkdir()
            original = root / "manifest-tamper.tmp"
            original.write_bytes(b"manifest payload")
            now = 1_700_000_000.0
            os.utime(original, (now - 12 * 86400, now - 12 * 86400))
            preview = get_cleanup_preview(scan_roots=[("temporary files", root)], now=now)
            moved = quarantine_cleanup_candidates(
                preview, confirmation=QUARANTINE_CONFIRMATION,
                scan_roots=[("temporary files", root)],
                quarantine_root=Path(tmp) / "Quarantine", now=now,
                audit_dir=Path(tmp) / "audit",
            )
            manifest_path = Path(moved["manifest_path"])
            stored = manifest_path.parent / "0001-manifest-tamper.tmp"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["items"][0]["sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "manifest integrity checksum"):
                preview_quarantined_restore(
                    manifest_path, scan_roots=[("temporary files", root)],
                )
            self.assertTrue(stored.exists())
            self.assertFalse(original.exists())


    def test_pc_resource_benchmark_is_read_only_bounded_and_reports_timings(self):
        from bot.pc_care import get_pc_care_benchmark
        result = get_pc_care_benchmark(windows=False, scan_roots=[])
        self.assertIn(result["status"], {"measured", "partial_measurement"})
        self.assertTrue(result["read_only"])
        self.assertFalse(result["network_used"])
        self.assertFalse(result["ai_enabled"])
        self.assertEqual(result["files_deleted"], 0)
        self.assertFalse(result["settings_changed"])
        self.assertEqual(len(result["measurements"]["operations"]), 6)
        operation_names = [item["name"] for item in result["measurements"]["operations"]]
        self.assertIn("desktop_app_cache_preview", operation_names)
        desktop_scan = next(item for item in result["measurements"]["operations"]
                            if item["name"] == "desktop_app_cache_preview")
        self.assertEqual(desktop_scan["status"], "unsupported_platform")
        self.assertGreaterEqual(result["measurements"]["total_elapsed_wall_ms"], 0)
        self.assertGreaterEqual(result["measurements"]["total_elapsed_cpu_ms"], 0)
        for operation in result["measurements"]["operations"]:
            self.assertGreaterEqual(operation["elapsed_wall_ms"], 0)
            self.assertGreaterEqual(operation["item_count"], 0)


    def test_storage_analyzer_reports_bytes_extensions_and_largest_files(self):
        from bot.pc_care import analyze_storage_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "subfolder"
            sub.mkdir()
            (root / "small.txt").write_bytes(b"x" * 5)
            (sub / "large.bin").write_bytes(b"b" * 120)
            (sub / "medium.txt").write_bytes(b"t" * 40)
            result = analyze_storage_path(root, max_entries=100, max_depth=4, top_n=2, timeout_seconds=5)
            self.assertEqual(result["status"], "scan_complete", result)
            self.assertTrue(result["read_only"])
            self.assertFalse(result["file_contents_read"])
            self.assertFalse(result["network_used"])
            self.assertEqual(result["files_deleted"], 0)
            self.assertEqual(result["files_examined"], 3)
            self.assertEqual(result["file_bytes_examined"], 165)
            self.assertEqual([Path(item["path"]).name for item in result["largest_files"]], ["large.bin", "medium.txt"])
            extensions = {item["extension"]: item["bytes"] for item in result["extensions"]}
            self.assertEqual(extensions[".txt"], 45)
            self.assertEqual(extensions[".bin"], 120)
            self.assertTrue((root / "small.txt").exists())

    def test_storage_analyzer_marks_entry_limit_as_partial(self):
        from bot.pc_care import analyze_storage_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(6):
                (root / f"{index}.dat").write_bytes(b"payload")
            result = analyze_storage_path(root, max_entries=2, max_depth=1, timeout_seconds=5)
            self.assertEqual(result["status"], "scan_partial")
            self.assertTrue(result["scan_limited"])
            self.assertLessEqual(result["entries_examined"], 2)
            self.assertTrue(all(Path(item["path"]).is_file() for item in result["largest_files"]))

    def test_storage_analyzer_respects_recursion_depth_and_result_caps(self):
        from bot.pc_care import analyze_storage_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root
            for index in range(4):
                current = current / f"d{index}"
                current.mkdir()
                (current / f"{index}.dat").write_bytes(b"x" * (index + 1))
            result = analyze_storage_path(root, max_entries=100, max_depth=1, top_n=1)
            self.assertEqual(result["status"], "scan_partial")
            self.assertTrue(result["scan_limited"])
            self.assertLessEqual(len(result["largest_files"]), 1)

    def test_storage_analyzer_validates_limits_and_refuses_file_roots(self):
        from bot.pc_care import analyze_storage_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file_path = root / "one.txt"
            file_path.write_text("one", encoding="utf-8")
            with self.assertRaises(ValueError):
                analyze_storage_path(root, max_entries=0)
            with self.assertRaises(ValueError):
                analyze_storage_path(root, timeout_seconds=100)
            result = analyze_storage_path(file_path)
            self.assertEqual(result["status"], "not_a_directory")
            self.assertEqual(result["files_examined"], 0)

    def test_storage_analyzer_refuses_symlink_root_when_supported(self):
        from bot.pc_care import analyze_storage_path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_root = root / "real"
            real_root.mkdir()
            link_path = root / "link"
            try:
                link_path.symlink_to(real_root, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is not permitted in this test environment")
            result = analyze_storage_path(link_path)
            self.assertEqual(result["status"], "unsafe_root")


    def test_duplicate_finder_detects_identical_files_not_merely_same_size(self):
        from bot.pc_care import find_duplicate_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "copy-a.bin"
            second = root / "copy-b.bin"
            different = root / "different.bin"
            first.write_bytes(b"identical payload")
            second.write_bytes(b"identical payload")
            different.write_bytes(b"unrelated content")
            result = find_duplicate_files(root, max_entries=100, max_depth=4, timeout_seconds=5)
            self.assertEqual(result["status"], "scan_complete")
            self.assertTrue(result["read_only"])
            self.assertTrue(result["file_contents_read_for_sha256"])
            self.assertFalse(result["network_used"])
            self.assertEqual(result["files_deleted"], 0)
            self.assertEqual(result["files_hashed"], 3)
            self.assertEqual(result["duplicate_group_count"], 1)
            group = result["duplicate_groups"][0]
            self.assertEqual(group["file_count"], 2)
            self.assertEqual({Path(path).resolve() for path in group["paths"]}, {first.resolve(), second.resolve()})
            self.assertEqual(group["potential_duplicate_bytes"], len(b"identical payload"))
            self.assertTrue(first.exists() and second.exists() and different.exists())

    def test_duplicate_finder_respects_hash_budget_and_reports_partial(self):
        from bot.pc_care import find_duplicate_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = b"larger than test budget"
            (root / "a.bin").write_bytes(content)
            (root / "b.bin").write_bytes(content)
            result = find_duplicate_files(
                root, max_entries=100, max_hash_bytes=5, max_file_bytes=100, timeout_seconds=5
            )
            self.assertEqual(result["status"], "scan_partial")
            self.assertTrue(result["scan_limited"])
            self.assertEqual(result["files_hashed"], 0)
            self.assertGreater(result["hash_budget_skipped_files"], 0)
            self.assertEqual(result["duplicate_group_count"], 0)

    def test_duplicate_finder_skips_oversized_files(self):
        from bot.pc_care import find_duplicate_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = b"too big for this pass"
            (root / "a.bin").write_bytes(content)
            (root / "b.bin").write_bytes(content)
            result = find_duplicate_files(
                root, max_entries=100, max_file_bytes=5, max_hash_bytes=100, timeout_seconds=5
            )
            self.assertEqual(result["status"], "scan_partial")
            self.assertEqual(result["files_hashed"], 0)
            self.assertEqual(result["oversize_candidate_files_skipped"], 2)

    def test_duplicate_finder_validates_limits_and_never_follows_symlink_root(self):
        from bot.pc_care import find_duplicate_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actual = root / "actual"
            actual.mkdir()
            (actual / "a.txt").write_text("same", encoding="utf-8")
            with self.assertRaises(ValueError):
                find_duplicate_files(actual, max_entries=0)
            with self.assertRaises(ValueError):
                find_duplicate_files(actual, max_groups=100)
            link = root / "link"
            try:
                link.symlink_to(actual, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is not permitted in this test environment")
            result = find_duplicate_files(link)
            self.assertEqual(result["status"], "unsafe_root")


    def test_duplicate_finder_reports_exact_hash_budget_skips_and_deadline(self):
        from bot.pc_care import find_duplicate_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a-small.bin").write_bytes(b"x")
            (root / "b-small.bin").write_bytes(b"x")
            (root / "c-large.bin").write_bytes(b"yy")
            (root / "d-large.bin").write_bytes(b"yy")
            budget = find_duplicate_files(
                root, max_entries=100, max_hash_bytes=1, max_file_bytes=100, timeout_seconds=5
            )
            self.assertEqual(budget["files_hashed"], 1, budget)
            self.assertEqual(budget["hash_budget_skipped_files"], 3, budget)
            with patch("bot.pc_care._sha256_file", side_effect=TimeoutError("deadline")):
                timed = find_duplicate_files(root, max_entries=100, timeout_seconds=5)
            self.assertEqual(timed["status"], "scan_partial")
            self.assertTrue(timed["timeout_hit"])
            self.assertEqual(timed["files_hashed"], 0)

    def test_driver_inventory_is_unsupported_off_windows_without_process(self):
        from bot.pc_care import read_device_driver_inventory
        with patch("bot.pc_care.subprocess.run") as run:
            result = read_device_driver_inventory(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertFalse(result["network_used"])
        self.assertEqual(result["drivers_updated"], 0)
        run.assert_not_called()

    def test_driver_inventory_uses_fixed_local_powershell_query_and_bounds_output(self):
        import json
        from bot.pc_care import read_device_driver_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            payload = json.dumps({
                "device_name": "Example Adapter",
                "device_class": "Net",
                "manufacturer": "Example Vendor",
                "driver_provider": "Example Vendor",
                "driver_version": "1.2.3.4",
                "driver_date": "2025-01-02",
                "is_signed": "True",
                "inf_name": "oem42.inf",
            })
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout=payload, stderr="")) as run:
                    result = read_device_driver_inventory(windows=True)
        self.assertEqual(result["status"], "collected")
        self.assertEqual(result["items_count"], 1)
        self.assertEqual(result["items"][0]["device_name"], "Example Adapter")
        self.assertTrue(result["items"][0]["is_signed"])
        self.assertFalse(result["network_used"])
        self.assertEqual(result["drivers_updated"], 0)
        command = run.call_args.args[0]
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertIn("Get-CimInstance -ClassName Win32_PnPSignedDriver", command[-1])
        self.assertIn("Select-Object -First 201", command[-1])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_driver_inventory_timeout_and_invalid_output_fail_closed(self):
        import subprocess
        from bot.pc_care import read_device_driver_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="powershell.exe", timeout=15)):
                    timeout_result = read_device_driver_inventory(windows=True)
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout="not json", stderr="")):
                    invalid_result = read_device_driver_inventory(windows=True)
        self.assertEqual(timeout_result["status"], "timeout")
        self.assertEqual(invalid_result["status"], "invalid_output")
        self.assertEqual(timeout_result["drivers_updated"], 0)
        self.assertEqual(invalid_result["drivers_updated"], 0)

    def test_driver_inventory_caps_records_at_requested_limit(self):
        import json
        from bot.pc_care import read_device_driver_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            payload = json.dumps([
                {"device_name": f"Device {i}", "is_signed": "False"} for i in range(4)
            ])
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout=payload, stderr="")):
                    result = read_device_driver_inventory(windows=True, limit=2)
        self.assertEqual(result["status"], "partial_limit")
        self.assertEqual(result["items_count"], 2)
        self.assertFalse(result["items"][0]["is_signed"])


    def test_disk_health_inventory_is_unsupported_off_windows_without_process(self):
        from bot.pc_care import read_disk_health_inventory
        with patch("bot.pc_care.subprocess.run") as run:
            result = read_disk_health_inventory(windows=False)
        self.assertEqual(result["status"], "unsupported_platform")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["network_used"])
        self.assertEqual(result["disks_modified"], 0)
        run.assert_not_called()

    def test_disk_health_inventory_uses_fixed_local_powershell_query(self):
        import json
        from bot.pc_care import read_disk_health_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            payload = json.dumps({
                "physical_disks": [{
                    "name": "NVMe Example",
                    "health_status": "Healthy",
                    "operational_status": "OK",
                    "media_type": "SSD",
                    "bus_type": "NVMe",
                    "size_bytes": "1000000000",
                }],
                "windows_disks": [{
                    "name": "NVMe Example",
                    "status": "OK",
                    "media_type": "Fixed hard disk media",
                    "interface_type": "SCSI",
                    "size_bytes": "1000000000",
                    "partitions": "3",
                }],
                "physical_query_error": "",
            })
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout=payload, stderr="")) as run:
                    result = read_disk_health_inventory(windows=True)
        self.assertEqual(result["status"], "collected")
        self.assertTrue(result["physical_health_available"])
        self.assertEqual(result["physical_disks"][0]["health_status"], "Healthy")
        self.assertEqual(result["windows_disks"][0]["reported_status"], "OK")
        self.assertEqual(result["windows_disks"][0]["size_bytes"], 1_000_000_000)
        self.assertEqual(result["windows_disks"][0]["partitions"], 3)
        self.assertFalse(result["network_used"])
        self.assertEqual(result["disks_modified"], 0)
        command = run.call_args.args[0]
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertIn("Get-PhysicalDisk", command[-1])
        self.assertIn("Get-CimInstance -ClassName Win32_DiskDrive", command[-1])
        self.assertIn("Select-Object -First 101", command[-1])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_disk_health_inventory_timeout_and_invalid_output_fail_closed(self):
        import subprocess
        from bot.pc_care import read_disk_health_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="powershell.exe", timeout=15)):
                    timeout_result = read_disk_health_inventory(windows=True)
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout="not json", stderr="")):
                    invalid_result = read_disk_health_inventory(windows=True)
        self.assertEqual(timeout_result["status"], "timeout")
        self.assertEqual(invalid_result["status"], "invalid_output")
        self.assertEqual(timeout_result["disks_modified"], 0)
        self.assertEqual(invalid_result["disks_modified"], 0)

    def test_disk_health_inventory_caps_records_and_does_not_call_empty_result_healthy(self):
        import json
        from bot.pc_care import read_disk_health_inventory
        with tempfile.TemporaryDirectory() as tmp:
            powershell = Path(tmp) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.write_bytes(b"test placeholder")
            payload = json.dumps({
                "physical_disks": [{"name": f"Disk {i}", "health_status": "Unknown"} for i in range(3)],
                "windows_disks": [],
                "physical_query_error": "",
            })
            with patch.dict(os.environ, {"SystemRoot": tmp}, clear=False):
                with patch("bot.pc_care.subprocess.run", return_value=Mock(returncode=0, stdout=payload, stderr="")):
                    result = read_disk_health_inventory(windows=True, limit=2)
        self.assertEqual(result["status"], "partial_limit")
        self.assertEqual(result["physical_disks_count"], 2)
        self.assertEqual(result["physical_disks"][0]["health_status"], "Unknown")
        self.assertIn("does not prove", read_disk_health_inventory(windows=False)["limitations"][2])



    def test_portable_pc_care_audit_and_quarantine_roots_use_data_store(self):
        from bot.pc_care import _default_pc_care_audit_dir, _default_quarantine_root

        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp) / "PortableData" / ".cerebro"
            data_root.mkdir(parents=True)
            with patch.dict(os.environ, {"BOTPYTON_DATA_DIR": str(data_root)}, clear=False):
                self.assertEqual(_default_pc_care_audit_dir(), data_root / "pc-care" / "audit")
                self.assertEqual(_default_quarantine_root(), data_root / "pc-care" / "Quarantine")


if __name__ == "__main__":
    unittest.main()
