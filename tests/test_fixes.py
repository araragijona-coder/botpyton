import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.fixes import _backup_original, apply_known_fix


class KnownFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_json_trailing_comma_is_removed_only_when_candidate_parses(self):
        target = self.root / "data.json"
        original = '{\n  "name": "Bot",\n  "enabled": true,\n}\n'
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("JSONDecodeError: Expecting property name enclosed in double quotes", self.root)

        self.assertTrue(result["applied"])
        self.assertEqual(result["rule"], "json.remove_single_trailing_comma")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"name": "Bot", "enabled": True})
        backup = self.root / result["backup_path"]
        self.assertEqual(backup.read_text(encoding="utf-8"), original)
        self.assertTrue(result["automatic_source_edit_applied"])

    def test_python_missing_colon_is_repaired_only_for_exact_parser_message(self):
        target = self.root / "broken.py"
        original = "if True\n    value = 42\n"
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("SyntaxError: expected ':' at line 1", self.root)

        self.assertTrue(result["applied"])
        self.assertEqual(result["rule"], "python.add_missing_compound_header_colon")
        self.assertEqual(target.read_text(encoding="utf-8"), "if True:\n    value = 42\n")
        compile(target.read_text(encoding="utf-8"), str(target), "exec")
        backup = self.root / result["backup_path"]
        self.assertEqual(backup.read_text(encoding="utf-8"), original)

    def test_unsafe_syntax_errors_are_reported_without_modification(self):
        target = self.root / "broken.py"
        original = "value =\n"
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("SyntaxError: invalid syntax", self.root)

        self.assertFalse(result["applied"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)
        self.assertFalse(result["automatic_source_edit_applied"])
        self.assertFalse((self.root / ".cerebro" / "backups").exists())

    def test_json_without_trailing_comma_is_not_rewritten(self):
        target = self.root / "data.json"
        original = '{"name": }\n'
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("JSONDecodeError: Expecting value", self.root)

        self.assertFalse(result["applied"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_multiple_invalid_json_files_are_ambiguous(self):
        first = self.root / "one.json"
        second = self.root / "two.json"
        first.write_text('{"a": 1,}\n', encoding="utf-8")
        second.write_text('{"b": 2,}\n', encoding="utf-8")
        originals = (first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8"))

        result = apply_known_fix("JSONDecodeError: trailing comma", self.root)

        self.assertFalse(result["applied"])
        self.assertEqual((first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8")), originals)

    def test_protected_workflow_json_cannot_be_modified(self):
        target = self.root / ".github" / "workflows" / "ci.json"
        target.parent.mkdir(parents=True)
        original = '{"name": "ci",}\n'
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("JSONDecodeError: trailing comma", self.root)

        self.assertFalse(result["applied"])
        self.assertIn("Protected path", result["reason"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_unknown_signature_never_changes_source(self):
        target = self.root / "data.json"
        original = '{"name": "ci",}\n'
        target.write_text(original, encoding="utf-8")

        result = apply_known_fix("Unrecognized failure", self.root)

        self.assertFalse(result["applied"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)


    def test_executor_routes_retry_failure_to_exact_fix_rule(self):
        from bot.executor import TaskExecutor

        target = self.root / "broken.py"
        original = "if True\n    value = 9\n"
        target.write_text(original, encoding="utf-8")
        payload = {
            "id": "TASK-REPAIR-INTEGRATION",
            "goal": "Repair one exact syntax error and verify it parses",
            "depends_on": [],
            "allowed_actions": ["apply_known_fix"],
            "success_conditions": ["syntax_valid"],
            "max_attempts": 2,
        }
        outcome = TaskExecutor(self.root).execute({
            "id": payload["id"],
            "payload": payload,
            "attempts": 2,
            "last_error": "SyntaxError: expected ':'",
        })
        self.assertTrue(outcome["ok"])
        fix = outcome["actions"][0]["details"]
        self.assertTrue(fix["applied"])
        self.assertEqual(target.read_text(encoding="utf-8"), "if True:\n    value = 9\n")


    def test_portable_repair_backup_uses_external_data_store_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            project = base / "project"
            project.mkdir()
            target = project / "app.py"
            target.write_text("print('original')\n", encoding="utf-8")
            data_root = base / "PortableData" / ".cerebro"
            with patch.dict(os.environ, {"BOTPYTON_DATA_DIR": str(data_root)}, clear=False):
                backup_ref = _backup_original(project, target, "app.py", "print('original')\n")
            self.assertTrue(backup_ref.startswith("@botpyton-data/backups/"))
            backup_file = data_root / backup_ref.removeprefix("@botpyton-data/")
            self.assertEqual(backup_file.read_text(encoding="utf-8"), "print('original')\n")
            self.assertFalse((project / ".cerebro").exists())


if __name__ == "__main__":
    unittest.main()
