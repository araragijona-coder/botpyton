import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bot.data_paths import (
    DATA_DIR_ENV,
    PORTABLE_DATA_REFERENCE_PREFIX,
    DataPathError,
    data_path_reference,
    default_memory_path,
    default_workspace_parent,
    ensure_data_directory,
    get_app_data_root,
)


class PortableDataPathTests(unittest.TestCase):
    def test_source_mode_preserves_existing_project_relative_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "project"
            project.mkdir()
            self.assertEqual(
                get_app_data_root(project, environ={}, frozen=False),
                project / ".cerebro",
            )

    def test_source_memory_default_remains_relative_and_unchanged(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            __import__("bot.data_paths", fromlist=["sys"]).sys, "frozen", False, create=True
        ):
            self.assertEqual(default_memory_path(), Path(".cerebro") / "memory" / "state.json")

    def test_explicit_portable_root_controls_memory_reports_and_workspaces(self):
        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp) / "Data" / ".cerebro"
            with patch.dict(os.environ, {DATA_DIR_ENV: str(data_root)}, clear=True):
                self.assertEqual(get_app_data_root(), data_root)
                self.assertEqual(default_memory_path(), data_root / "memory" / "state.json")
                self.assertEqual(default_workspace_parent(), data_root / "workspaces")
                reports = ensure_data_directory("reports", project_root=Path.cwd())
                self.assertEqual(reports, data_root / "reports")
                self.assertTrue(reports.is_dir())

    def test_relative_or_empty_environment_paths_fail_closed(self):
        for value in ("relative/data", "", "   "):
            with patch.dict(os.environ, {DATA_DIR_ENV: value}, clear=True):
                with self.subTest(value=value), self.assertRaises(DataPathError):
                    get_app_data_root()

    def test_existing_file_component_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            file_component = Path(temp) / "not-a-directory"
            file_component.write_text("file", encoding="utf-8")
            with patch.dict(os.environ, {DATA_DIR_ENV: str(file_component / "data")}, clear=True):
                with self.assertRaisesRegex(DataPathError, "not a directory"):
                    get_app_data_root()

    def test_symbolic_link_component_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            real = base / "real"
            real.mkdir()
            linked = base / "linked"
            try:
                linked.symlink_to(real, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Directory symlinks are not available on this runner")
            with patch.dict(os.environ, {DATA_DIR_ENV: str(linked / "data")}, clear=True):
                with self.assertRaisesRegex(DataPathError, "symbolic link"):
                    get_app_data_root()

    def test_frozen_onedir_uses_data_sibling_of_app_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "BOTPYTON-PORTABLE"
            app = root / "App"
            app.mkdir(parents=True)
            executable = app / "BotPyton.exe"
            executable.write_bytes(b"test executable marker")
            actual = get_app_data_root(environ={}, frozen=True, executable=executable)
            self.assertEqual(actual, root / "Data" / ".cerebro")

    def test_frozen_explicit_data_override_takes_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "custom-data"
            actual = get_app_data_root(
                environ={DATA_DIR_ENV: str(root)},
                frozen=True,
                executable=Path(temp) / "ignored.exe",
            )
            self.assertEqual(actual, root)

    def test_data_references_keep_legacy_paths_and_label_external_data(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "project"
            project.mkdir()
            data_root = Path(temp) / "portable" / ".cerebro"
            legacy = project / ".cerebro" / "reports" / "a" * 0 if False else project / ".cerebro" / "reports" / "0123456789abcdef.json"
            external = data_root / "reports" / "0123456789abcdef.json"
            self.assertEqual(
                data_path_reference(legacy, project_root=project, data_root=data_root),
                ".cerebro/reports/0123456789abcdef.json",
            )
            self.assertEqual(
                data_path_reference(external, project_root=project, data_root=data_root),
                PORTABLE_DATA_REFERENCE_PREFIX + "reports/0123456789abcdef.json",
            )

    def test_directory_components_cannot_escape_data_root(self):
        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp) / "Data" / ".cerebro"
            with patch.dict(os.environ, {DATA_DIR_ENV: str(data_root)}, clear=True):
                for unsafe in ("..", ".", "../escape", "reports/subdir", "C:"):
                    with self.subTest(unsafe=unsafe), self.assertRaises(DataPathError):
                        ensure_data_directory(unsafe)

    def test_main_system_profile_reports_portable_data_location(self):
        from bot.main import main

        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp) / "PortableData" / ".cerebro"
            output = StringIO()
            with patch.dict(os.environ, {DATA_DIR_ENV: str(data_root)}, clear=True), redirect_stdout(output):
                exit_code = main(["--system-profile"])
            self.assertEqual(exit_code, 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["data_store"]["mode"], "portable")
            self.assertEqual(report["data_store"]["root"], str(data_root))


if __name__ == "__main__":
    unittest.main()
