import ast
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import agent

SHIPPED_DEFAULT_LANGUAGE = agent.DEFAULT_SETTINGS["language"]
agent.DEFAULT_SETTINGS["language"] = "ru"
agent.set_language("ru")


class ProjectToolsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.backups = tempfile.TemporaryDirectory()
        self.addCleanup(self.backups.cleanup)
        patcher = patch("agent.BACKUP_ROOT", Path(self.backups.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        memory = patch("agent.MEMORY_ROOT", Path(self.backups.name) / "memory")
        memory.start()
        self.addCleanup(memory.stop)
        self.root = Path(self.directory.name)
        self.tools = agent.ProjectTools(self.root)

    def test_read_and_list(self):
        (self.root / "sample.txt").write_text("Привет", encoding="utf-8")
        self.assertIn("sample.txt", self.tools.list_files("."))
        self.assertEqual("Привет", self.tools.read_file("sample.txt"))

    def test_rejects_paths_outside_project(self):
        with self.assertRaises(ValueError):
            self.tools.resolve("../outside.txt")
        with self.assertRaises(ValueError):
            self.tools.resolve(str(self.root.parent / "outside.txt"))

    def test_denied_write_does_not_change_existing_file(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        self.tools.read_file("sample.txt")
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            result = self.tools.write_file("sample.txt", "after")
        self.assertIn("отклонил", result)
        self.assertEqual("before", path.read_text(encoding="utf-8"))

    def test_approved_write_creates_file(self):
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            result = self.tools.write_file("sub/sample.txt", "Привет\n")
        self.assertIn("записан", result)
        self.assertEqual("Привет\n", (self.root / "sub" / "sample.txt").read_text(encoding="utf-8"))

    def test_existing_file_must_be_read_before_writing(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "прочитайте"):
            self.tools.write_file("sample.txt", "after")
        self.assertEqual("before", path.read_text(encoding="utf-8"))

    def test_changed_file_must_be_read_again(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        self.tools.read_file("sample.txt")
        path.write_text("changed elsewhere", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "снова"):
            self.tools.write_file("sample.txt", "after")
        self.assertEqual("changed elsewhere", path.read_text(encoding="utf-8"))

    def test_partially_read_file_cannot_be_replaced(self):
        path = self.root / "large.txt"
        path.write_text("x" * (agent.MAX_TOOL_OUTPUT + 1), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.tools.write_file("large.txt", "shortened")
        self.assertEqual(agent.MAX_TOOL_OUTPUT + 1, len(path.read_text(encoding="utf-8")))

    def test_write_does_not_overwrite_changed_file(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        self.tools.read_file("sample.txt")

        def change_while_confirming(_=""):
            path.write_text("someone else's work", encoding="utf-8")
            return "да"

        with patch("builtins.input", side_effect=change_while_confirming), redirect_stdout(io.StringIO()):
            result = self.tools.write_file("sample.txt", "after")
        self.assertIn("отменена", result)
        self.assertEqual("someone else's work", path.read_text(encoding="utf-8"))

    def test_denied_command_does_not_run(self):
        command = [sys.executable, "-c", "open('created.txt', 'w').write('x')"]
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            result = self.tools.run_command(command)
        self.assertIn("отклонил", result)
        self.assertFalse((self.root / "created.txt").exists())

    def test_approved_command_runs_in_project(self):
        command = [sys.executable, "-c", "print('OK')"]
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            result = self.tools.run_command(command)
        self.assertIn("Код завершения: 0", result)
        self.assertIn("OK", result)

    def test_invalid_tool_arguments_are_handled(self):
        self.assertIn("Ошибка", self.tools.execute("write_file", {"path": "x"}))
        self.assertIn("Ошибка", self.tools.execute("unknown", {}))
        with self.assertRaises(ValueError):
            self.tools.run_command([sys.executable, "unsafe\nargument"])

    def test_symlink_outside_project_is_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            link = self.root / "link"
            try:
                link.symlink_to(Path(outside), target_is_directory=True)
            except OSError:
                self.skipTest("Symlink creation unavailable")
            with self.assertRaises(ValueError):
                self.tools.resolve("link/outside.txt")


class NewProjectToolsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.backups = tempfile.TemporaryDirectory()
        self.addCleanup(self.backups.cleanup)
        self.root = Path(self.directory.name)
        self.backup_root = Path(self.backups.name)
        backup_patcher = patch("agent.BACKUP_ROOT", self.backup_root, create=True)
        backup_patcher.start()
        self.addCleanup(backup_patcher.stop)
        memory_patcher = patch("agent.MEMORY_ROOT", self.backup_root / "memory")
        memory_patcher.start()
        self.addCleanup(memory_patcher.stop)
        self.tools = agent.ProjectTools(self.root)

    def assert_edit_rejected(self, path, old_text, new_text):
        target = self.root / path
        before = target.read_bytes()
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            try:
                self.tools.edit_file(path, old_text, new_text)
            except ValueError:
                pass
        self.assertEqual(before, target.read_bytes())

    def test_search_is_recursive_case_insensitive_and_reports_matches(self):
        nested = self.root / "nested" / "deep"
        nested.mkdir(parents=True)
        (nested / "notes.txt").write_text(
            "first line\nBefore nEeDlE After\nthird line\nNEEDLE again\n", encoding="utf-8"
        )
        (self.root / "other.txt").write_text(
            "first line\nsecond line\nneedle elsewhere\n", encoding="utf-8"
        )

        result = self.tools.search_files("needle").replace("\\", "/")
        self.assertNotIn(str(self.root).replace("\\", "/"), result)
        self.assertRegex(result, r"(?m)^.*nested/deep/notes\.txt[^\n]*\b2\b[^\n]*Before nEeDlE After")
        self.assertRegex(result, r"(?m)^.*nested/deep/notes\.txt[^\n]*\b4\b[^\n]*NEEDLE again")
        self.assertRegex(result, r"(?m)^.*other\.txt[^\n]*\b3\b[^\n]*needle elsewhere")
        self.assertNotIn("first line", result)

    def test_search_finds_matches_after_64_kb(self):
        content = "обычная строка без совпадений\n" * 4000 + "last nEeDlE match\n"
        self.assertGreater(len(content.encode("utf-8")), 64 * 1024)
        (self.root / "large.txt").write_text(content, encoding="utf-8")
        result = self.tools.search_files("needle").replace("\\", "/")
        self.assertRegex(result, r"(?m)^.*large\.txt[^\n]*\b4001\b[^\n]*last nEeDlE match")

    def test_search_can_be_scoped_to_a_subdirectory(self):
        nested = self.root / "nested"
        nested.mkdir()
        (nested / "inside.txt").write_text("Внутри ИГОЛКА здесь\n", encoding="utf-8")
        (self.root / "outside.txt").write_text("иголка outside\n", encoding="utf-8")

        result = self.tools.search_files("иголка", "nested").replace("\\", "/")
        self.assertIn("nested/inside.txt", result)
        self.assertIn("Внутри ИГОЛКА здесь", result)
        self.assertNotIn("outside.txt", result)
        self.assertNotIn("иголка outside", result)

    def test_search_does_not_visit_git_or_node_modules(self):
        for relative in (".git", "node_modules", "nested/.git", "nested/node_modules"):
            directory = self.root / relative / "deep"
            directory.mkdir(parents=True)
            (directory / "hidden.txt").write_text("needle hidden\n", encoding="utf-8")
        (self.root / "nested" / "visible.txt").write_text("needle visible\n", encoding="utf-8")

        def guard(function):
            def guarded(path=".", *args, **kwargs):
                if not isinstance(path, int):
                    parts = Path(os.fsdecode(path)).parts
                    if ".git" in parts or "node_modules" in parts:
                        self.fail(f"Search visited an excluded path: {path}")
                return function(path, *args, **kwargs)
            return guarded

        with patch("os.scandir", side_effect=guard(os.scandir)), \
                patch("os.listdir", side_effect=guard(os.listdir)), \
                patch("builtins.open", side_effect=guard(open)), \
                patch("io.open", side_effect=guard(io.open)):
            result = self.tools.search_files("needle").replace("\\", "/")
        self.assertIn("nested/visible.txt", result)
        self.assertIn("needle visible", result)
        self.assertNotIn("hidden.txt", result)
        self.assertNotIn("needle hidden", result)

    def test_new_tools_reject_paths_outside_the_project(self):
        with tempfile.TemporaryDirectory() as outside:
            outside_dir = Path(outside)
            outside_file = outside_dir / "secret.py"
            original = b"secret outside\n"
            outside_file.write_bytes(original)
            for directory, filename in (
                (os.path.relpath(outside_dir, self.root), os.path.relpath(outside_file, self.root)),
                (str(outside_dir), str(outside_file)),
            ):
                calls = (
                    ("search_files", ("secret", directory)),
                    ("read_file", (filename,)),
                    ("edit_file", (filename, "secret", "changed")),
                    ("check_python", (directory,)),
                )
                for method, arguments in calls:
                    tested_path = filename if method in {"read_file", "edit_file"} else directory
                    with self.subTest(method=method, path=tested_path):
                        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
                            with self.assertRaises(ValueError):
                                getattr(self.tools, method)(*arguments)
                        self.assertEqual(original, outside_file.read_bytes())

    def test_read_file_uses_one_indexed_inclusive_ranges_and_defaults(self):
        (self.root / "lines.txt").write_text("UNO\nDOS\nTRES\nCUATRO\n", encoding="utf-8")
        first = self.tools.read_file("lines.txt", end_line=2)
        self.assertIn("UNO", first)
        self.assertIn("DOS", first)
        self.assertNotIn("TRES", first)
        middle = self.tools.read_file("lines.txt", start_line=2, end_line=3)
        self.assertIn("DOS", middle)
        self.assertIn("TRES", middle)
        self.assertNotIn("UNO", middle)
        self.assertNotIn("CUATRO", middle)
        last = self.tools.read_file("lines.txt", start_line=4)
        self.assertIn("CUATRO", last)
        self.assertNotIn("TRES", last)

    def test_edit_large_file_after_reading_range_creates_backup(self):
        lines = [f"строка {number:04d} — обычное содержимое\n" for number in range(1, 3501)]
        lines[2499] = "уникальный фрагмент для замены\n"
        lines[2500] = "следующая строка диапазона\n"
        original = "".join(lines).encode("utf-8")
        self.assertGreater(len(original), 64 * 1024)
        target = self.root / "large.txt"
        target.write_bytes(original)

        result = self.tools.read_file("large.txt", start_line=2500, end_line=2501)
        self.assertIn(lines[2499].strip(), result)
        self.assertIn(lines[2500].strip(), result)
        self.assertNotIn(lines[2498].strip(), result)
        self.assertNotIn(lines[2501].strip(), result)
        with patch("builtins.input", return_value="да") as confirm, redirect_stdout(io.StringIO()):
            self.tools.edit_file("large.txt", "уникальный фрагмент", "новый фрагмент")
        confirm.assert_called_once()
        expected = original.replace("уникальный фрагмент".encode(), "новый фрагмент".encode())
        self.assertEqual(expected, target.read_bytes())
        backup_contents = [item.read_bytes() for item in self.backup_root.rglob("*") if item.is_file()]
        encoded_original = base64.b64encode(original)
        self.assertTrue(
            any(original in data or encoded_original in data for data in backup_contents),
            "Backup must preserve the original file contents",
        )

    def test_edit_diff_keeps_changed_lines_separate_without_final_newline(self):
        target = self.root / "sample.txt"
        target.write_bytes(b"old")
        self.tools.read_file("sample.txt")
        output = io.StringIO()
        with patch("builtins.input", return_value="нет"), redirect_stdout(output):
            self.tools.edit_file("sample.txt", "old", "new")
        self.assertIn("-old\n+new\n", output.getvalue())
        self.assertEqual(b"old", target.read_bytes())

    def test_edit_preserves_windows_line_endings(self):
        target = self.root / "sample.py"
        original = b"def add(a, b):\r\n    return a - b\r\n"
        target.write_bytes(original)
        self.assertEqual("def add(a, b):\n    return a - b\n", self.tools.read_file("sample.py"))
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.edit_file("sample.py", "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b")
        self.assertEqual(b"def add(a, b):\r\n    return a + b\r\n", target.read_bytes())
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.undo_last_change()
        self.assertEqual(original, target.read_bytes())

    def test_edit_ignores_only_shared_extra_trailing_newlines(self):
        target = self.root / "sample.txt"
        target.write_bytes(b"before\r\n")
        self.tools.read_file("sample.txt")
        self.assert_edit_rejected("sample.txt", "before\n\n", "after")
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.edit_file("sample.txt", "before\n\n", "after\n\n")
        self.assertEqual(b"after\r\n", target.read_bytes())

    def test_edit_requires_the_file_to_have_been_read(self):
        (self.root / "sample.txt").write_text("one unique fragment\n", encoding="utf-8")
        self.assert_edit_rejected("sample.txt", "unique fragment", "changed")

    def test_edit_requires_the_fragment_to_have_been_read(self):
        (self.root / "sample.txt").write_text("first\nvisible\nhidden fragment\n", encoding="utf-8")
        self.tools.read_file("sample.txt", start_line=2, end_line=2)
        self.assert_edit_rejected("sample.txt", "hidden fragment", "changed")

    def test_edit_rejects_absent_and_repeated_exact_fragments(self):
        target = self.root / "sample.txt"
        target.write_text("repeated\nMiXeD\nrepeated\n", encoding="utf-8")
        self.tools.read_file("sample.txt")
        for fragment in ("absent", "mixed", "repeated"):
            with self.subTest(fragment=fragment):
                self.assert_edit_rejected("sample.txt", fragment, "changed")

    def test_edit_rejects_duplicate_outside_the_read_range(self):
        (self.root / "sample.txt").write_text("duplicate\nother\nduplicate\n", encoding="utf-8")
        self.tools.read_file("sample.txt", start_line=1, end_line=1)
        self.assert_edit_rejected("sample.txt", "duplicate", "changed")

    def test_edit_is_cancelled_when_user_denies_confirmation(self):
        target = self.root / "sample.txt"
        target.write_text("before\n", encoding="utf-8")
        self.tools.read_file("sample.txt")
        with patch("builtins.input", return_value="нет") as confirm, redirect_stdout(io.StringIO()):
            self.tools.edit_file("sample.txt", "before", "after")
        confirm.assert_called_once()
        self.assertEqual("before\n", target.read_text(encoding="utf-8"))

    def test_edit_rejects_file_changed_after_reading(self):
        target = self.root / "sample.txt"
        target.write_text("before\nother A\n", encoding="utf-8")
        self.tools.read_file("sample.txt")
        target.write_text("before\nother B\n", encoding="utf-8")
        self.assert_edit_rejected("sample.txt", "before", "after")

    def test_edit_does_not_overwrite_change_during_confirmation(self):
        target = self.root / "sample.txt"
        target.write_text("before\n", encoding="utf-8")
        self.tools.read_file("sample.txt")

        def change_while_confirming(_=""):
            target.write_text("someone else's work\n", encoding="utf-8")
            return "да"

        with patch("builtins.input", side_effect=change_while_confirming) as confirm:
            with redirect_stdout(io.StringIO()):
                try:
                    self.tools.edit_file("sample.txt", "before", "after")
                except ValueError:
                    pass
        confirm.assert_called_once()
        self.assertEqual("someone else's work\n", target.read_text(encoding="utf-8"))

    def test_edit_does_not_write_if_backup_cannot_be_created(self):
        target = self.root / "sample.txt"
        target.write_text("before\n", encoding="utf-8")
        self.tools.read_file("sample.txt")
        unavailable = self.backup_root / "not-a-directory"
        unavailable.write_text("block backup directory", encoding="utf-8")
        with patch("agent.BACKUP_ROOT", unavailable, create=True):
            with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
                try:
                    self.tools.edit_file("sample.txt", "before", "after")
                except (OSError, ValueError):
                    pass
        self.assertEqual("before\n", target.read_text(encoding="utf-8"))

    def test_read_in_previous_turn_does_not_authorize_edit(self):
        (self.root / "sample.txt").write_text("before\n", encoding="utf-8")
        self.tools.read_file("sample.txt")
        messages = [{"role": "user", "content": "новый ход"}]
        response = {"role": "assistant", "content": "Готово"}
        with patch("agent.chat", return_value=response), redirect_stdout(io.StringIO()):
            agent.run_turn(messages, self.tools, agent.DEFAULT_SETTINGS.copy())
        self.assert_edit_rejected("sample.txt", "before", "after")

    def test_check_python_reports_file_and_line_without_executing(self):
        marker = self.root / "executed.txt"
        valid = self.root / "valid"
        valid.mkdir()
        (valid / "valid.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n"
            "raise RuntimeError('must not run')\n",
            encoding="utf-8",
        )
        nested = self.root / "src"
        nested.mkdir()
        (nested / "broken.py").write_text("value = 1\ndef broken(:\n    pass\n", encoding="utf-8")

        for arguments in ((), ("src",)):
            with self.subTest(arguments=arguments):
                result = self.tools.check_python(*arguments).replace("\\", "/")
                self.assertRegex(result, r"(?m)(?:broken\.py[^\n]*\b2\b|\b2\b[^\n]*broken\.py)")
                self.assertFalse(marker.exists())
        valid_result = self.tools.check_python("valid")
        self.assertNotIn("broken.py", valid_result)
        self.assertFalse(marker.exists())
        (valid / "valid.py").write_text("value = (\n", encoding="utf-8")
        invalid_result = self.tools.check_python("valid").replace("\\", "/")
        self.assertRegex(invalid_result, r"(?m)(?:valid\.py[^\n]*\b1\b|\b1\b[^\n]*valid\.py)")


class BackupAndSandboxTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.backups = tempfile.TemporaryDirectory()
        self.addCleanup(self.backups.cleanup)
        self.root = Path(self.directory.name)
        patcher = patch("agent.BACKUP_ROOT", Path(self.backups.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        memory = patch("agent.MEMORY_ROOT", Path(self.backups.name) / "memory")
        memory.start()
        self.addCleanup(memory.stop)
        self.tools = agent.ProjectTools(self.root)

    def test_undo_restores_edits_across_sessions(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        for old, new in (("before", "middle"), ("middle", "after")):
            self.tools.read_file("sample.txt")
            with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
                self.tools.edit_file("sample.txt", old, new)
        restarted = agent.ProjectTools(self.root)
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.assertIn("отменено", restarted.undo_last_change())
            self.assertEqual("middle", path.read_text(encoding="utf-8"))
            self.assertIn("отменено", restarted.undo_last_change())
        self.assertEqual("before", path.read_text(encoding="utf-8"))
        self.assertEqual(2, len(list(Path(self.backups.name).rglob("*.undone"))))

    def test_undo_created_file_only_when_unchanged(self):
        path = self.root / "new.txt"
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.write_file("new.txt", "created")
        path.write_text("user changed this", encoding="utf-8")
        with patch("builtins.input", side_effect=AssertionError("Must not ask")), redirect_stdout(io.StringIO()):
            self.assertIn("изменился", self.tools.undo_last_change())
        self.assertEqual("user changed this", path.read_text(encoding="utf-8"))
        path.write_text("created", encoding="utf-8")
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.assertIn("отменено", self.tools.undo_last_change())
        self.assertFalse(path.exists())

    def test_undo_refuses_changed_file_and_preserves_backup(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        self.tools.read_file("sample.txt")
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.edit_file("sample.txt", "before", "after")
        path.write_text("someone else's work", encoding="utf-8")
        with patch("builtins.input", side_effect=AssertionError("Must not ask")), redirect_stdout(io.StringIO()):
            self.assertIn("изменился", self.tools.undo_last_change())
        self.assertEqual("someone else's work", path.read_text(encoding="utf-8"))
        self.assertEqual(1, len(list(Path(self.backups.name).rglob("*.json"))))

    def test_denied_undo_leaves_file_and_backup_unchanged(self):
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.tools.write_file("new.txt", "created")
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            self.assertIn("отклонена", self.tools.undo_last_change())
        self.assertEqual("created", (self.root / "new.txt").read_text(encoding="utf-8"))
        self.assertEqual(1, len(list(Path(self.backups.name).rglob("*.json"))))

    def test_auto_mode_saves_backup_without_asking(self):
        path = self.root / "sample.txt"
        path.write_text("before", encoding="utf-8")
        tools = agent.ProjectTools(self.root, auto_approve=True)
        tools.read_file("sample.txt")
        with patch("builtins.input", side_effect=AssertionError("Unexpected confirmation")), redirect_stdout(io.StringIO()):
            tools.edit_file("sample.txt", "before", "after")
            self.assertEqual("after", path.read_text(encoding="utf-8"))
            tools.undo_last_change()
        self.assertEqual("before", path.read_text(encoding="utf-8"))

    def test_create_dir_makes_folder_in_auto_mode(self):
        tools = agent.ProjectTools(self.root, auto_approve=True)
        with patch("builtins.input", side_effect=AssertionError("Unexpected confirmation")), redirect_stdout(io.StringIO()):
            result = tools.execute("create_dir", {"path": "game/assets"})
        self.assertIn("Папка создана", result)
        self.assertTrue((self.root / "game" / "assets").is_dir())

    def test_create_dir_asks_and_can_be_denied(self):
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            result = self.tools.execute("create_dir", {"path": "game"})
        self.assertIn("отклонил", result)
        self.assertFalse((self.root / "game").exists())
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            result = self.tools.execute("create_dir", {"path": "game"})
        self.assertIn("Папка создана", result)
        self.assertTrue((self.root / "game").is_dir())

    def test_write_file_empty_without_extension_points_to_create_dir(self):
        with patch("builtins.input", side_effect=AssertionError("Must not ask")), redirect_stdout(io.StringIO()):
            result = self.tools.execute("write_file", {"path": "game", "content": ""})
        self.assertIn("create_dir", result)
        self.assertFalse((self.root / "game").exists())

    def test_auto_mode_never_runs_host_command_without_docker(self):
        tools = agent.ProjectTools(self.root, auto_approve=True)
        with patch("agent.shutil.which", return_value=None), patch("agent.subprocess.run") as run:
            with patch("builtins.input", side_effect=AssertionError("Unexpected confirmation")), redirect_stdout(io.StringIO()):
                result = tools.run_command([sys.executable, "-c", "print('unsafe')"])
        self.assertIn("не запущена", result)
        run.assert_not_called()

    def test_approved_host_command_runs_without_docker(self):
        def which(name):
            return None if name == "docker" else sys.executable

        with patch("agent.shutil.which", side_effect=which), patch("builtins.input", return_value="да"):
            with redirect_stdout(io.StringIO()):
                result = self.tools.run_command([sys.executable, "-c", "print('host test')"])
        self.assertIn("Код завершения: 0", result)
        self.assertIn("host test", result)

    def fake_timeout_proc(self):
        proc = unittest.mock.Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired(["python"], 60)
        return proc

    def test_timeout_can_leave_command_running(self):
        def which(name):
            return None if name == "docker" else sys.executable

        proc = self.fake_timeout_proc()
        with patch("agent.shutil.which", side_effect=which), patch("agent.subprocess.Popen", return_value=proc):
            with patch("builtins.input", side_effect=["да", "да"]), redirect_stdout(io.StringIO()):
                result = self.tools.run_command([sys.executable, "-c", "pass"])
        self.assertIn("оставлена запущенной", result)
        proc.kill.assert_not_called()

    def test_timeout_kills_command_when_user_declines(self):
        def which(name):
            return None if name == "docker" else sys.executable

        proc = self.fake_timeout_proc()
        with patch("agent.shutil.which", side_effect=which), patch("agent.subprocess.Popen", return_value=proc):
            with patch("builtins.input", side_effect=["да", "нет"]), redirect_stdout(io.StringIO()):
                result = self.tools.run_command([sys.executable, "-c", "pass"])
        self.assertIn("истекло", result)
        proc.kill.assert_called_once()

    def test_docker_uses_offline_temporary_copy_without_pulling(self):
        path = self.root / "sample.txt"
        path.write_text("original", encoding="utf-8")
        tools = agent.ProjectTools(self.root, auto_approve=True)
        commands = []

        def fake_popen(command, **kwargs):
            commands.append(command)
            self.assertIn("--pull=never", command)
            self.assertIn("--network=none", command)
            self.assertIn("--log-driver=none", command)
            self.assertIn("--cap-drop=ALL", command)
            self.assertIn("--read-only", command)
            self.assertIn("--pids-limit=128", command)
            self.assertIn("--memory=2g", command)
            self.assertIn("/workspace:rw,nosuid,nodev,size=128m", command)
            self.assertEqual(["local-agent", "python", "-m", "unittest"], command[-4:])
            self.assertEqual(subprocess.DEVNULL, kwargs["stdin"])
            self.assertNotIn("DOCKER_HOST", kwargs["env"])
            mount = command[command.index("--mount") + 1]
            self.assertTrue(mount.endswith(",dst=/source,readonly"))
            copied_path = Path(mount.split(",")[1].removeprefix("src="))
            self.assertNotEqual(self.root.resolve(), copied_path.resolve())
            self.assertEqual("original", (copied_path / "sample.txt").read_text(encoding="utf-8"))
            return unittest.mock.Mock(stdout=io.BytesIO(b"ok"), wait=unittest.mock.Mock(return_value=0))

        with patch("agent.shutil.which", return_value="C:/fake/docker.exe"), patch("agent.subprocess.Popen", side_effect=fake_popen):
            with patch("builtins.input", side_effect=AssertionError("Unexpected confirmation")), redirect_stdout(io.StringIO()):
                result = tools.run_command(["python", "-m", "unittest"])
        self.assertEqual(1, len(commands))
        self.assertIn("временной копией", result)
        self.assertEqual("original", path.read_text(encoding="utf-8"))

    def test_docker_does_not_copy_its_own_temporary_directory(self):
        (self.root / "sample.txt").write_text("original", encoding="utf-8")
        tools = agent.ProjectTools(self.root, auto_approve=True)

        def fake_popen(command, **kwargs):
            mount = command[command.index("--mount") + 1]
            copied_path = Path(mount.split(",")[1].removeprefix("src="))
            self.assertEqual(["sample.txt"], [item.name for item in copied_path.iterdir()])
            return unittest.mock.Mock(stdout=io.BytesIO(b""), wait=unittest.mock.Mock(return_value=0))

        with patch.object(tempfile, "tempdir", str(self.root)), patch("agent.shutil.which", return_value="C:/fake/docker.exe"):
            with patch("agent.subprocess.Popen", side_effect=fake_popen), redirect_stdout(io.StringIO()):
                self.assertIn("Код завершения: 0", tools.run_command(["python", "--version"]))

    def test_docker_output_is_bounded(self):
        tools = agent.ProjectTools(self.root, auto_approve=True)
        real_popen = subprocess.Popen

        def fake_popen(command, **kwargs):
            return real_popen([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 1000000)"], **kwargs)

        with patch("agent.shutil.which", return_value="C:/fake/docker.exe"), patch("agent.subprocess.Popen", side_effect=fake_popen):
            with redirect_stdout(io.StringIO()):
                result = tools.run_command(["python", "--version"])
        self.assertIn("[Вывод сокращён.]", result)
        self.assertLess(len(result), agent.MAX_TOOL_OUTPUT + 300)

    def test_docker_timeout_stops_its_container(self):
        tools = agent.ProjectTools(self.root, auto_approve=True)
        process = unittest.mock.Mock(
            stdout=io.BytesIO(b""),
            wait=unittest.mock.Mock(side_effect=[subprocess.TimeoutExpired("docker", 60), 0]),
        )
        cleanup = unittest.mock.Mock(returncode=0, stdout=b"")
        with patch("agent.shutil.which", return_value="C:/fake/docker.exe"), patch("agent.subprocess.Popen", return_value=process) as popen:
            with patch("agent.subprocess.run", return_value=cleanup) as run, redirect_stdout(io.StringIO()):
                result = tools.run_command(["python", "-c", "print(1)"])
        command = popen.call_args.args[0]
        name = command[command.index("--name") + 1]
        self.assertEqual(["rm", "-f", name], run.call_args.args[0][-3:])
        process.kill.assert_called_once()
        self.assertIn("истекло", result)


class SettingsMenuTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        patcher = patch("agent.SETTINGS_PATH", self.root / "settings.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = agent.DEFAULT_SETTINGS.copy()

    def test_defaults_do_not_create_settings_file(self):
        self.assertEqual(agent.DEFAULT_SETTINGS, agent.load_settings())
        self.assertFalse(agent.SETTINGS_PATH.exists())

    def test_settings_persist(self):
        self.settings["project"] = str(self.root)
        self.settings["context"] = 4096
        agent.save_settings(self.settings)
        self.assertEqual(self.settings, agent.load_settings())
        self.assertEqual(["settings.json"], sorted(item.name for item in self.root.iterdir()))

    def test_invalid_settings_are_not_overwritten(self):
        agent.SETTINGS_PATH.write_text("not json", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            agent.load_settings()
        self.assertEqual("not json", agent.SETTINGS_PATH.read_text(encoding="utf-8"))

    def test_select_project_and_preserve_it(self):
        with patch("builtins.input", return_value=str(self.root)), redirect_stdout(io.StringIO()):
            agent.choose_project(self.settings)
        self.assertEqual(str(self.root.resolve()), agent.load_settings()["project"])

    def test_select_installed_model(self):
        models = {"models": [{"name": "qwen2.5-coder:7b", "size": 4_700_000_000}]}
        info = {"details": {"format": "gguf"}, "capabilities": ["completion", "tools"]}
        with patch("agent.ensure_ollama", return_value=models), patch("agent.request_api", return_value=info):
            with patch("builtins.input", return_value="1"), redirect_stdout(io.StringIO()):
                agent.choose_installed_model(self.settings)
        self.assertEqual("qwen2.5-coder:7b", agent.load_settings()["model"])

    def test_model_without_tools_is_rejected(self):
        info = {"details": {"format": "gguf"}, "capabilities": ["completion"]}
        with patch("agent.request_api", return_value=info), self.assertRaises(ValueError):
            agent.validate_model("example:latest")

    def test_cloud_model_is_rejected(self):
        with self.assertRaises(ValueError):
            agent.validate_model("example:cloud")
        info = {"details": {"format": "gguf"}, "remote_host": "remote", "capabilities": ["tools"]}
        with patch("agent.request_api", return_value=info), self.assertRaises(ValueError):
            agent.validate_model("example:latest")

    def test_declined_download_never_starts(self):
        with patch("builtins.input", side_effect=["3", "нет"]), redirect_stdout(io.StringIO()):
            with patch("agent.subprocess.run") as run, patch("agent.ensure_ollama") as ensure:
                agent.download_model(self.settings)
        run.assert_not_called()
        ensure.assert_not_called()
        self.assertFalse(agent.SETTINGS_PATH.exists())

    def test_approved_download_and_selection(self):
        result = unittest.mock.Mock(returncode=0)
        with patch("builtins.input", side_effect=["1", "да", "да"]), redirect_stdout(io.StringIO()):
            with patch("agent.subprocess.run", return_value=result) as run:
                with patch("agent.ensure_ollama"), patch("agent.shutil.which", return_value="ollama"):
                    with patch("agent.validate_model"):
                        agent.download_model(self.settings)
        run.assert_called_once_with(["ollama", "pull", "qwen2.5-coder:1.5b"], check=False)
        self.assertEqual("qwen2.5-coder:1.5b", agent.load_settings()["model"])

    def test_advanced_settings_are_saved(self):
        with patch("builtins.input", side_effect=["1", "1", "3", "1", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        loaded = agent.load_settings()
        self.assertEqual(4096, loaded["context"])
        self.assertEqual(0.0, loaded["temperature"])

    def test_auto_mode_requires_enabling_and_is_saved(self):
        self.assertFalse(agent.load_settings()["auto_approve"])
        with patch("builtins.input", side_effect=["4", "да", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        self.assertTrue(agent.load_settings()["auto_approve"])
        with patch("builtins.input", side_effect=["4", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        self.assertFalse(agent.load_settings()["auto_approve"])

    def test_declined_auto_mode_is_not_enabled(self):
        with patch("builtins.input", side_effect=["4", "нет", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        self.assertFalse(self.settings["auto_approve"])
        self.assertFalse(agent.SETTINGS_PATH.exists())

    def test_invalid_auto_mode_setting_is_not_enabled(self):
        agent.SETTINGS_PATH.write_text('{"auto_approve": "true"}', encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertFalse(agent.load_settings()["auto_approve"])

    def test_docker_image_setting_is_saved(self):
        with patch("builtins.input", side_effect=["5", "local/test:latest", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        self.assertEqual("local/test:latest", agent.load_settings()["sandbox_image"])
        self.assertFalse(agent.valid_sandbox_image("--privileged"))

    def test_chat_verbosity_setting_is_saved(self):
        self.assertEqual("progress", agent.load_settings()["verbosity"])
        with patch("builtins.input", side_effect=["7", "3", "0"]), redirect_stdout(io.StringIO()):
            agent.advanced_settings(self.settings)
        self.assertEqual("quiet", agent.load_settings()["verbosity"])

    def test_invalid_verbosity_falls_back_to_default(self):
        agent.SETTINGS_PATH.write_text('{"verbosity": "loud"}', encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual("progress", agent.load_settings()["verbosity"])

    def test_chat_uses_selected_model_and_options(self):
        self.settings.update(model="other:latest", context=4096, temperature=0.7, keep_alive="5m")
        payload = agent.chat([], self.settings, dry_run=True)
        self.assertEqual("other:latest", payload["model"])
        self.assertEqual({"num_ctx": 4096, "temperature": 0.7}, payload["options"])
        self.assertTrue(payload["stream"])
        self.assertEqual("5m", payload["keep_alive"])

    def test_chat_can_disable_tools(self):
        payload = agent.chat([], self.settings, allow_tools=False, dry_run=True)
        self.assertNotIn("tools", payload)
        self.assertIn("tools", agent.chat([], self.settings, dry_run=True))

    def test_chat_returns_to_menu(self):
        self.settings["project"] = str(self.root)
        models = {"models": [{"name": self.settings["model"]}]}
        with patch("agent.ensure_ollama", return_value=models), patch("agent.validate_model"):
            with patch("builtins.input", return_value="/menu"), redirect_stdout(io.StringIO()):
                self.assertFalse(agent.chat_session(self.settings))


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.backups = tempfile.TemporaryDirectory()
        self.addCleanup(self.backups.cleanup)
        patcher = patch("agent.BACKUP_ROOT", Path(self.backups.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        memory = patch("agent.MEMORY_ROOT", Path(self.backups.name) / "memory")
        memory.start()
        self.addCleanup(memory.stop)
        reasoning = patch("agent.REASONING_ROOT", Path(self.backups.name) / "reasoning")
        reasoning.start()
        self.addCleanup(reasoning.stop)

    def test_empty_model_response_is_reported(self):
        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "user", "content": "Объясни"}]
            output = io.StringIO()
            with patch("agent.chat", return_value={"role": "assistant", "content": ""}), redirect_stdout(output):
                agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
            self.assertIn("Модель не сформировала ответ", output.getvalue())

    def test_greeting_never_executes_hallucinated_tool_calls(self):
        responses = [
            {"role": "assistant", "content": "Привет! Чем помочь?"},
            {"role": "assistant", "content": '{"name":"read_file","arguments":{"path":"README.md"}}'},
            {"role": "assistant", "content": "", "tool_calls": [{
                "function": {"name": "read_file", "arguments": {"path": "README.md"}}
            }]},
        ]
        for greeting in ("привет", "Здравствуйте!", "доброе утро", "hi"):
            for response in responses:
                with self.subTest(greeting=greeting, response=response), tempfile.TemporaryDirectory() as root:
                    project = agent.ProjectTools(root)
                    messages = [{"role": "user", "content": greeting}]
                    with patch("agent.chat", return_value=response) as chat, patch.object(project, "execute") as execute:
                        with redirect_stdout(io.StringIO()):
                            agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
                    chat.assert_called_once()
                    self.assertFalse(chat.call_args.kwargs["allow_tools"])
                    execute.assert_not_called()
                    self.assertTrue(messages[-1]["content"])
                    self.assertNotIn("tool_calls", messages[-1])

    def test_greeting_with_file_request_still_uses_tools(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "hello.txt").write_text("hello", encoding="utf-8")
            project = agent.ProjectTools(root)
            messages = [{"role": "user", "content": "Привет! Прочитай файл hello.txt"}]
            responses = [
                {"role": "assistant", "content": "", "tool_calls": [{
                    "function": {"name": "read_file", "arguments": {"path": "hello.txt"}}
                }]},
                {"role": "assistant", "content": "В файле hello."},
            ]
            with patch("agent.chat", side_effect=responses), redirect_stdout(io.StringIO()):
                agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
            self.assertEqual("hello", messages[2]["content"])
            self.assertEqual("В файле hello.", messages[3]["content"])

    def test_plain_json_tool_call_is_normalized(self):
        message = {"role": "assistant", "content": '{"name":"read_file","arguments":{"path":"x.txt"}}'}
        result = agent.normalize_tool_call(message)
        self.assertEqual("", result["content"])
        self.assertEqual("read_file", result["tool_calls"][0]["function"]["name"])

    def drive_turn(self, responses, verbosity):
        settings = agent.DEFAULT_SETTINGS.copy()
        settings.update(auto_approve=True, verbosity=verbosity)
        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root, auto_approve=True, verbosity=verbosity)
            messages = [{"role": "system", "content": "base"}, {"role": "user", "content": "задача"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=responses), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
            return output.getvalue()

    def write_call_responses(self):
        return [
            {"role": "assistant", "tool_calls": [{"function": {
                "name": "write_file", "arguments": {"path": "a.txt", "content": "x"}}}]},
            {"role": "assistant", "content": "Готово."},
        ]

    def test_progress_verbosity_shows_calls_not_results(self):
        text = self.drive_turn(self.write_call_responses(), "progress")
        self.assertIn(". write_file", text)
        self.assertIn("Готово.", text)
        self.assertEqual(1, text.count("Думаю"))
        self.assertNotIn("Файл записан", text)
        self.assertNotIn("Предлагаемое изменение", text)

    def test_quiet_verbosity_keeps_only_answer_and_errors(self):
        responses = [
            {"role": "assistant", "tool_calls": [{"function": {
                "name": "read_file", "arguments": {"path": "missing.txt"}}}]},
            {"role": "assistant", "content": "Файла нет."},
        ]
        text = self.drive_turn(responses, "quiet")
        self.assertNotIn(". read_file", text)
        self.assertNotIn("Думаю", text)
        self.assertIn("! Ошибка", text)
        self.assertIn("Файла нет.", text)

    def test_full_verbosity_keeps_result_detail(self):
        text = self.drive_turn(self.write_call_responses(), "full")
        self.assertIn("* Файл записан", text)
        self.assertIn("Предлагаемое изменение", text)
        self.assertEqual(2, text.count("Думаю"))

    def test_tool_call_with_extra_model_text_is_normalized(self):
        message = {"role": "assistant", "content": '{"name":"read_file","arguments":{"path":"x.txt"}}\n```python\nhello\n```'}
        result = agent.normalize_tool_call(message)
        self.assertEqual("", result["content"])
        self.assertEqual("read_file", result["tool_calls"][0]["function"]["name"])

    def test_regular_json_is_not_treated_as_a_tool(self):
        message = {"role": "assistant", "content": '{"name":"unknown","arguments":{}}'}
        self.assertEqual(message, agent.normalize_tool_call(message))

    def test_plain_json_tool_call_creates_file_only_after_approval(self):
        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "user", "content": "Создай файл"}]
            responses = [
                {"role": "assistant", "content": '{"name":"write_file","arguments":{"path":"x.txt","content":"hello"}}'},
                {"role": "assistant", "content": "Готово."},
            ]
            with patch("agent.chat", side_effect=responses), patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
                agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
            self.assertEqual("hello", (Path(root) / "x.txt").read_text(encoding="utf-8"))
            self.assertEqual("tool", messages[2]["role"])

    def test_tool_result_is_returned_to_model(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "hello.txt").write_text("hello", encoding="utf-8")
            project = agent.ProjectTools(root)
            messages = [{"role": "user", "content": "Прочитай файл"}]
            responses = [
                {"role": "assistant", "content": "", "tool_calls": [{
                    "function": {"name": "read_file", "arguments": {"path": "hello.txt"}}
                }]},
                {"role": "assistant", "content": "В файле hello."},
            ]
            with patch("agent.chat", side_effect=responses), redirect_stdout(io.StringIO()):
                agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
            self.assertEqual("hello", messages[2]["content"])
            self.assertEqual("tool", messages[2]["role"])
            self.assertEqual("В файле hello.", messages[3]["content"])


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        settings = patch("agent.SETTINGS_PATH", self.root / "settings.json")
        settings.start()
        self.addCleanup(settings.stop)
        backups = patch("agent.BACKUP_ROOT", self.root / "backups")
        backups.start()
        self.addCleanup(backups.stop)
        memory = patch("agent.MEMORY_ROOT", self.root / "memory")
        memory.start()
        self.addCleanup(memory.stop)
        sessions = patch("agent.SESSIONS_ROOT", self.root / "sessions")
        sessions.start()
        self.addCleanup(sessions.stop)
        self.addCleanup(self.reset_language)

    def reset_language(self):
        with patch("agent.SETTINGS_PATH", self.root / "missing-settings.json"), \
                patch("builtins.input", return_value="0"), redirect_stdout(io.StringIO()):
            agent.main()

    def select_english(self):
        output = io.StringIO()
        with patch("builtins.input", side_effect=["7", "2", "0"]), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        return output.getvalue()

    def test_language_switch_is_saved_and_visible_after_restart(self):
        existing = agent.DEFAULT_SETTINGS.copy()
        existing.update(project=str(self.root), context=4096)
        agent.save_settings(existing)
        output = self.select_english()
        self.assertIn("Русский", output)
        self.assertIn("English", output)
        loaded = agent.load_settings()
        self.assertEqual("en", loaded["language"])
        self.assertEqual(str(self.root), loaded["project"])
        self.assertEqual(4096, loaded["context"])
        output = io.StringIO()
        with patch("builtins.input", return_value="0"), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        self.assertRegex(output.getvalue(), r"(?i)project")
        self.assertNotIn("Начать разговор с агентом", output.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows launcher is only available on Windows")
    def test_windows_launcher_remembers_language(self):
        source = Path(agent.__file__).resolve().parent
        with tempfile.TemporaryDirectory(prefix="agent-language-") as directory:
            working = Path(directory)
            shutil.copy2(source / "agent.py", working / "agent.py")
            shutil.copy2(source / "start.bat", working / "start.bat")
            for user_input in (b"7\n2\n0\n\n", b"0\n\n"):
                result = subprocess.run(
                    ["cmd.exe", "/d", "/c", "start.bat"], cwd=working,
                    input=user_input, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
                )
                self.assertEqual(0, result.returncode, result.stdout.decode("utf-8", errors="replace"))
                output = result.stdout.decode("utf-8", errors="replace")
                self.assertRegex(output, r"(?i)project")
            saved = json.loads((working / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual("en", saved["language"])

    def test_legacy_and_invalid_language_settings_default_to_russian(self):
        agent.SETTINGS_PATH.write_text(json.dumps({"context": 4096}), encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            loaded = agent.load_settings()
        self.assertEqual("ru", loaded["language"])
        self.assertEqual(4096, loaded["context"])
        agent.SETTINGS_PATH.write_text('{"language": ["en"], "context": 4096}', encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            loaded = agent.load_settings()
        self.assertEqual("ru", loaded["language"])
        self.assertEqual(4096, loaded["context"])

    def test_english_is_applied_before_other_setting_warnings(self):
        agent.SETTINGS_PATH.write_text('{"language": "en", "context": "bad"}', encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            loaded = agent.load_settings()
        self.assertEqual("en", loaded["language"])
        self.assertNotRegex(output.getvalue(), r"[А-Яа-яЁё]")
        self.assertIn("context", output.getvalue())

    def test_failed_language_save_keeps_russian_active(self):
        output = io.StringIO()
        with patch("agent.save_settings", side_effect=OSError("disk error")), \
                patch("builtins.input", side_effect=["7", "2", "0"]), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        self.assertGreaterEqual(output.getvalue().count("Начать разговор с агентом"), 2)
        self.assertFalse(agent.SETTINGS_PATH.exists())

    def test_switch_back_to_russian(self):
        self.select_english()
        output = io.StringIO()
        with patch("builtins.input", side_effect=["7", "1", "0"]), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        self.assertEqual("ru", agent.load_settings()["language"])
        self.assertIn("Начать разговор с агентом", output.getvalue())

    def test_confirmation_accepts_both_languages(self):
        self.select_english()
        output = io.StringIO()
        with patch("builtins.input", side_effect=["yes", "да", "no"]), redirect_stdout(output):
            self.assertTrue(agent.confirm("Proceed?"))
            self.assertTrue(agent.confirm("Proceed?"))
            self.assertFalse(agent.confirm("Proceed?"))
        text = output.getvalue()
        self.assertEqual(3, text.count("yes/no"))
        self.assertIn("Proceed?", text)

    def test_english_submenus_and_model_descriptions(self):
        self.select_english()
        settings = agent.load_settings()
        output = io.StringIO()
        with patch("builtins.input", side_effect=["1", "0", "2", "0", "3", "0", "5", "", "0"]), redirect_stdout(output):
            agent.advanced_settings(settings)
        self.assertNotRegex(output.getvalue(), r"[А-Яа-яЁё]")
        output = io.StringIO()
        with patch("builtins.input", return_value="0"), redirect_stdout(output):
            agent.download_model(settings)
        self.assertNotRegex(output.getvalue(), r"[А-Яа-яЁё]")
        models = {"models": [{"name": settings["model"], "size": 1_000_000_000}]}
        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value=models), patch("builtins.input", return_value="0"), redirect_stdout(output):
            agent.choose_installed_model(settings)
        self.assertNotRegex(output.getvalue(), r"[А-Яа-яЁё]")

    def test_english_safety_warnings_and_declined_auto_mode(self):
        self.select_english()
        settings = agent.load_settings()
        output = io.StringIO()
        with patch("builtins.input", side_effect=["4", "no", "0"]), redirect_stdout(output):
            agent.advanced_settings(settings)
        self.assertFalse(settings["auto_approve"])
        self.assertNotRegex(output.getvalue(), r"[А-Яа-яЁё]")
        self.assertIn("command", output.getvalue().casefold())
        self.assertIn("not backed up", output.getvalue().casefold())

    def test_english_tools_keep_project_contents_and_paths_unchanged(self):
        self.select_english()
        path = self.root / "образец.py"
        original = "def add(a, b):\n    return a - b  # Привет\n"
        path.write_text(original, encoding="utf-8")
        tools = agent.ProjectTools(self.root, auto_approve=True)
        self.assertEqual(original, tools.read_file(path.name))
        self.assertIn("Привет", tools.search_files("Привет"))
        with redirect_stdout(io.StringIO()):
            result = tools.edit_file(path.name, "return a - b", "return a + b")
        self.assertIn(path.name, result)
        self.assertNotRegex(result.replace(path.name, ""), r"[А-Яа-яЁё]")
        self.assertEqual(original.replace("return a - b", "return a + b"), path.read_text(encoding="utf-8"))
        check = tools.check_python()
        self.assertNotRegex(check, r"[А-Яа-яЁё]")
        with redirect_stdout(io.StringIO()):
            restored = tools.undo_last_change()
        self.assertNotRegex(restored.replace(path.name, ""), r"[А-Яа-яЁё]")
        self.assertEqual(original, path.read_text(encoding="utf-8"))

    def test_english_errors_and_automatic_command_guard(self):
        self.select_english()
        tools = agent.ProjectTools(self.root, auto_approve=True)
        self.assertNotRegex(tools.search_files("unmatched"), r"[А-Яа-яЁё]")
        self.assertNotRegex(tools.check_python(), r"[А-Яа-яЁё]")
        self.assertNotRegex(tools.undo_last_change(), r"[А-Яа-яЁё]")
        for name, arguments in (
            ("list_files", {"path": "missing"}),
            ("read_file", {"path": "missing.py"}),
            ("read_file", {"path": "settings.json", "start_line": 0}),
            ("write_file", {"path": "settings.json", "content": "new"}),
            ("edit_file", {"path": "missing.py", "old_text": "a", "new_text": "b"}),
            ("search_files", {"query": ""}),
            ("run_command", {"arguments": []}),
            ("unknown", {}),
        ):
            with self.subTest(name=name):
                self.assertNotRegex(tools.execute(name, arguments), r"[А-Яа-яЁё]")
        with patch("agent.shutil.which", return_value=None), redirect_stdout(io.StringIO()):
            result = tools.run_command([sys.executable, "-c", "print(1)"])
        self.assertNotRegex(result, r"[А-Яа-яЁё]")
        self.assertIn("Docker", result)

    def test_english_host_command_warning_and_refusal(self):
        self.select_english()
        tools = agent.ProjectTools(self.root)
        output = io.StringIO()

        def which(name):
            return None if name == "docker" else sys.executable

        with patch("agent.shutil.which", side_effect=which), patch("builtins.input", return_value="no"):
            with patch("agent.subprocess.run") as run, redirect_stdout(output):
                result = tools.run_command([sys.executable, "-c", "print(1)"])
        run.assert_not_called()
        visible = (output.getvalue() + result).replace(str(tools.root), "")
        self.assertNotRegex(visible, r"[А-Яа-яЁё]")
        self.assertIn("Docker", output.getvalue())
        self.assertIn("internet", output.getvalue().casefold())

    def test_english_greeting_fallback_does_not_call_tools(self):
        self.select_english()
        settings = agent.load_settings()
        project = agent.ProjectTools(self.root)
        messages = [{"role": "user", "content": "hi"}]
        hallucination = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "read_file", "arguments": {"path": "missing.txt"}}}
        ]}
        with patch("agent.chat", return_value=hallucination), patch.object(project, "execute") as execute:
            with redirect_stdout(io.StringIO()):
                agent.run_turn(messages, project, settings)
        execute.assert_not_called()
        self.assertTrue(messages[-1]["content"])
        self.assertNotRegex(messages[-1]["content"], r"[А-Яа-яЁё]")

    def test_english_system_prompt_survives_clear(self):
        self.select_english()
        settings = agent.load_settings()
        settings["project"] = str(self.root)
        prompts = []

        def capture_turn(messages, project, current_settings, redraw=None):
            prompts.append(messages[0]["content"])

        models = {"models": [{"name": settings["model"]}]}
        with patch("agent.ensure_ollama", return_value=models), patch("agent.validate_model"), \
                patch("agent.run_turn", side_effect=capture_turn), \
                patch("builtins.input", side_effect=["hello", "/clear", "hello", "/menu"]), \
                redirect_stdout(io.StringIO()):
            self.assertFalse(agent.chat_session(settings))
        self.assertEqual(2, len(prompts))
        for prompt in prompts:
            self.assertIn("English", prompt)
            self.assertNotIn("Russian", prompt)


class UiAndMemoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        memory = patch("agent.MEMORY_ROOT", self.root / "memory")
        memory.start()
        self.addCleanup(memory.stop)
        settings = patch("agent.SETTINGS_PATH", self.root / "settings.json")
        settings.start()
        self.addCleanup(settings.stop)
        reasoning = patch("agent.REASONING_ROOT", self.root / "reasoning")
        reasoning.start()
        self.addCleanup(reasoning.stop)
        backups = patch("agent.BACKUP_ROOT", self.root / "backups")
        backups.start()
        self.addCleanup(backups.stop)
        sessions = patch("agent.SESSIONS_ROOT", self.root / "sessions")
        sessions.start()
        self.addCleanup(sessions.stop)
        self.memory_dir = self.root / "memory"
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()

    def chat(self, inputs, auto_approve=False):
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["project"] = str(self.project_dir)
        settings["auto_approve"] = auto_approve
        models = {"models": [{"name": settings["model"]}]}
        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value=models), patch("agent.validate_model"), \
                patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            agent.chat_session(settings)
        return output.getvalue()

    def test_memory_survives_new_session(self):
        first = agent.ProjectTools(self.project_dir)
        self.assertIn("Сохранено", first.execute("memory_append", {"text": "Запускать python -m unittest"}))
        restarted = agent.ProjectTools(self.project_dir)
        self.assertIn("python -m unittest", restarted.execute("memory_read", {}))

    def test_memory_is_per_project(self):
        other = self.root / "other"
        other.mkdir()
        agent.ProjectTools(self.project_dir).execute("memory_append", {"text": "факт одного проекта"})
        self.assertIn("нет", agent.ProjectTools(other).execute("memory_read", {}))

    def test_memory_deduplicates_and_sanitizes(self):
        tools = agent.ProjectTools(self.project_dir)
        tools.execute("memory_append", {"text": "один и тот же факт"})
        tools.execute("memory_append", {"text": "один и тот же факт"})
        self.assertEqual(1, len(agent.memory_load(tools.memory_file)))
        tools.execute("memory_append", {"text": "\x1b[31mцвет\x00"})
        self.assertNotIn("\x1b", json.dumps(agent.memory_load(tools.memory_file), ensure_ascii=False))
        tools.execute("memory_append", {"text": "д" * 900})
        self.assertLessEqual(max(len(item) for item in agent.memory_load(tools.memory_file)), agent.MEMORY_CHARS)

    def test_memory_broken_file_is_ignored(self):
        tools = agent.ProjectTools(self.project_dir)
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        tools.memory_file.write_text("{", encoding="utf-8")
        self.assertIn("нет", tools.execute("memory_read", {}))
        tools.execute("memory_append", {"text": "после поломки"})
        self.assertIn("после поломки", agent.memory_load(tools.memory_file))

    def test_memory_tools_reach_the_model(self):
        names = {item["function"]["name"] for item in agent.TOOLS}
        self.assertIn("memory_read", names)
        self.assertIn("memory_append", names)
        self.assertEqual(2, len([item for item in names if item.startswith("memory_")]))

    def test_notes_are_injected_into_system_prompt(self):
        tools = agent.ProjectTools(self.project_dir)
        tools.execute("memory_append", {"text": "важный факт проекта"})
        messages = agent.build_messages(tools, agent.DEFAULT_SETTINGS.copy())
        self.assertIn("Saved notes", messages[0]["content"])
        self.assertIn("важный факт проекта", messages[0]["content"])

    def test_new_notes_join_an_ongoing_conversation(self):
        tools = agent.ProjectTools(self.project_dir)
        settings = agent.DEFAULT_SETTINGS.copy()
        messages = agent.build_messages(tools, settings)
        self.assertNotIn("новая подсказка", messages[0]["content"])
        tools.execute("memory_append", {"text": "новая подсказка"})
        agent.refresh_system_prompt(messages, tools, settings)
        self.assertIn("новая подсказка", messages[0]["content"])

    def test_frame_and_labels_without_colors(self):
        self.assertFalse(agent.STYLES_ON)
        lines = agent.frame("TITLE", ["one", "longer line"]).split("\n")
        self.assertEqual(1, len({len(line) for line in lines}))
        self.assertEqual("| TITLE       |", lines[1])
        self.assertEqual(". read_file src/app.py", agent.tool_label("read_file", {"path": "src/app.py"}))
        self.assertEqual(". run_command python -m unittest",
                         agent.tool_label("run_command", {"arguments": ["python", "-m", "unittest", "-v"]}))
        self.assertEqual(". memory_append", agent.tool_label("memory_append", {}))

    def test_long_argument_is_clipped(self):
        label = agent.tool_label("edit_file", {"path": "д" * 200})
        self.assertLessEqual(len(label), len(". edit_file ") + 40)
        self.assertTrue(label.endswith(">"))

    def test_report_marks_errors_and_results(self):
        output = io.StringIO()
        with redirect_stdout(output):
            agent.report("! отказ\n* готово\n. read note.py\n- old\n+ new")
        text = output.getvalue()
        self.assertNotIn("\x1b", text)
        self.assertIn("! отказ", text)
        self.assertIn("* готово", text)
        self.assertIn(". read note.py", text)
        self.assertIn("- old", text)
        self.assertIn("+ new", text)

    def test_chat_remember_and_status_commands(self):
        text = self.chat(["/remember тесты через unittest", "/memory", "/status", "/menu"])
        self.assertIn("Сохранено", text)
        self.assertIn("тесты через unittest", text)
        self.assertIn("PALACH", text)
        self.assertIn("Память: 1", text)
        self.assertIn("тесты через unittest", agent.memory_load(agent.memory_file_for(self.project_dir))[0])

    def test_chat_forget_requires_confirmation(self):
        agent.memory_store(agent.memory_file_for(self.project_dir), ["старая заметка"])
        self.chat(["/forget", "нет", "/memory", "/menu"])
        self.assertEqual(["старая заметка"], agent.memory_load(agent.memory_file_for(self.project_dir)))
        self.chat(["/forget", "да", "/menu"])
        self.assertEqual([], agent.memory_load(agent.memory_file_for(self.project_dir)))

    def test_chat_model_command_refreshes_prompt(self):
        def fake_turn(messages, project, current_settings, redraw=None):
            project.execute("memory_append", {"text": "факт из инструмента"})

        models = {"models": [{"name": "qwen2.5-coder:3b"}, {"name": "phi3.5:latest"}]}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["project"] = str(self.project_dir)
        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value=models), patch("agent.validate_model"), \
                patch("agent.run_turn", side_effect=fake_turn), \
                patch("builtins.input", side_effect=["работай", "/model", "2", "/status", "/menu"]), \
                redirect_stdout(output):
            self.assertFalse(agent.chat_session(settings))
        text = output.getvalue()
        self.assertIn("phi3.5:latest", text)
        self.assertIn("факт из инструмента", agent.memory_load(agent.memory_file_for(self.project_dir))[0])

    class Stream:
        def __init__(self, events):
            self.events = events

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return False

        def __iter__(self):
            return iter(self.events)

    def event(self, content="", done=False, tool_calls=None, role="assistant"):
        message = {"role": role, "content": content}
        if tool_calls is not None:
            message["tool_calls"] = tool_calls
        return json.dumps({"message": message, "done": done}, ensure_ascii=False).encode() + b"\n"

    def stream_chat(self, events):
        output = io.StringIO()
        with patch("agent.OPENER") as opener, patch("agent.STYLES_ON", False), redirect_stdout(output):
            opener.open.return_value = UiAndMemoryTests.Stream(events)
            message = agent.chat([], agent.DEFAULT_SETTINGS.copy())
        return message, output.getvalue()

    def test_stream_chunks_join_without_printing(self):
        message, text = self.stream_chat([
            self.event("при"),
            self.event("вет\nвто"),
            self.event("ра", done=True),
        ])
        self.assertEqual("привет\nвтора", message["content"])
        self.assertNotIn("привет", text)
        self.assertNotIn("Агент:", text)

    def test_stream_tool_call_is_not_printed_as_text(self):
        calls = [{"function": {"name": "memory_read", "arguments": {}}}]
        message, text = self.stream_chat([self.event(), self.event(tool_calls=calls)])
        self.assertEqual(calls, message["tool_calls"])
        self.assertNotIn("Агент:", text)

    def test_streamed_json_call_is_not_printed_as_answer(self):
        payload = json.dumps({"name": "memory_read", "arguments": {}})
        message, text = self.stream_chat([self.event(payload, done=True)])
        self.assertNotIn("Агент:", text)
        self.assertNotIn('"name"', text)
        self.assertEqual(payload, message["content"])
        normalized = agent.normalize_tool_call(message)
        self.assertEqual("", normalized["content"])
        self.assertEqual([{"function": {"name": "memory_read", "arguments": {}}}], normalized["tool_calls"])

    def test_plain_prose_is_not_printed_live(self):
        message, text = self.stream_chat([self.event("Обычный ответ без вызова", done=True)])
        self.assertEqual("Обычный ответ без вызова", message["content"])
        self.assertNotIn("Обычный ответ", text)
        self.assertNotIn("Агент:", text)

    def test_json_call_split_into_tiny_chunks_stays_hidden(self):
        payload = json.dumps({"name": "memory_read", "arguments": {}})
        chunks = [payload[i:i + 4] for i in range(0, len(payload), 4)]
        message, text = self.stream_chat(
            [self.event(part, done=(i == len(chunks) - 1)) for i, part in enumerate(chunks)])
        self.assertNotIn("Агент:", text)
        self.assertNotIn('"name"', text)
        self.assertEqual(payload, message["content"])
        self.assertTrue(agent.normalize_tool_call(message).get("tool_calls"))

    def test_prose_before_a_call_is_not_printed(self):
        payload = json.dumps({"name": "memory_read", "arguments": {}})
        message, text = self.stream_chat([
            self.event("Сейчас посмотрю заметки.\n"),
            self.event(payload[:9]),
            self.event(payload[9:], done=True),
        ])
        self.assertNotIn("Сейчас посмотрю", text)
        self.assertNotIn('"name"', text)
        self.assertIn(payload, message["content"])

    def test_repeated_tool_call_stops_after_one_plain_answer(self):
        call = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "memory_read", "arguments": {}}}]}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        calls = []

        def fake_chat(messages, current_settings, allow_tools=True, dry_run=False, reasoning=None):
            calls.append(allow_tools)
            if not allow_tools:
                return {"role": "assistant", "content": "Вот что нашёл."}
            return dict(call)

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "system", "content": "base"}, {"role": "user", "content": "покажи заметки"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
            text = output.getvalue()
        self.assertEqual([True, True, False], calls)
        self.assertIn("уже выполнялся", text)
        self.assertIn("Вот что нашёл.", text)

    def test_code_instead_of_tool_call_is_corrected(self):
        code_message = {"role": "assistant", "content": "Вот код:\n```python\nprint(1)\n```"}
        tool_message = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "write_file", "arguments": {"path": "app.py", "content": "print(1)\n"}}}]}
        final = {"role": "assistant", "content": "Файл создан."}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        settings["auto_approve"] = True
        calls = []

        def fake_chat(messages, current_settings, allow_tools=True, dry_run=False, reasoning=None):
            calls.append(allow_tools)
            if len(calls) == 1:
                return dict(code_message)
            if len(calls) == 2:
                return dict(tool_message)
            return dict(final)

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root, auto_approve=True)
            messages = [{"role": "system", "content": "base"},
                        {"role": "user", "content": "создай файл app.py"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
                self.assertTrue((Path(root) / "app.py").exists())
            text = output.getvalue()
        self.assertEqual([True, True, True], calls)
        self.assertIn("инструмент", text)
        self.assertIn("Файл создан.", text)

    def test_claimed_update_without_tool_is_corrected(self):
        claim = {"role": "assistant", "content": "Готово, я обновил app.py."}
        tool_message = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "write_file", "arguments": {"path": "app.py", "content": "print(2)\n"}}}]}
        final = {"role": "assistant", "content": "Файл обновлён."}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        settings["auto_approve"] = True
        responses = []

        def fake_chat(messages, current_settings, allow_tools=True, dry_run=False, reasoning=None):
            responses.append(dict(messages[-1]))
            return [claim, tool_message, final][len(responses) - 1]

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root, auto_approve=True)
            messages = [{"role": "system", "content": "base"},
                        {"role": "user", "content": "измени app.py на print(2)"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
                self.assertEqual("print(2)\n", (Path(root) / "app.py").read_text(encoding="utf-8"))
            text = output.getvalue()
        self.assertIn("не применила", text)
        self.assertIn("Файл обновлён.", text)

    def test_claimed_update_warns_when_correction_fails(self):
        claim = {"role": "assistant", "content": "Готово, файл изменён."}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        calls = []

        def fake_chat(messages, current_settings, allow_tools=True, dry_run=False, reasoning=None):
            calls.append(allow_tools)
            return dict(claim)

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root, auto_approve=True)
            messages = [{"role": "system", "content": "base"},
                        {"role": "user", "content": "создай файл app.py"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
                self.assertFalse((Path(root) / "app.py").exists())
            text = output.getvalue()
        self.assertEqual([True, True], calls)
        self.assertIn("так и не изменились", text)

    def test_intermediate_narration_stays_out_of_chat(self):
        narrated = {"role": "assistant", "content": "Сейчас всё обдумаю и исправлю.",
                    "tool_calls": [{"function": {"name": "memory_read", "arguments": {}}}]}
        final = {"role": "assistant", "content": "Итоговый ответ."}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "system", "content": "base"}, {"role": "user", "content": "сколько заметок?"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=[narrated, final]), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
            text = output.getvalue()
            self.assertNotIn("Сейчас всё обдумаю", text)
            self.assertIn("Итоговый ответ.", text)
            log = project.reasoning_file.read_text(encoding="utf-8")
            self.assertIn("Сейчас всё обдумаю и исправлю.", log)
            self.assertIn(">> memory_read", log)
            self.assertIn("[memory_read]", log)
            self.assertIn("Итоговый ответ.", log)

    def test_showing_code_on_request_stays_in_chat(self):
        code_message = {"role": "assistant", "content": "Вот код:\n```python\nprint(1)\n```"}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        calls = []

        def fake_chat(messages, current_settings, allow_tools=True, dry_run=False, reasoning=None):
            calls.append(allow_tools)
            return dict(code_message)

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "system", "content": "base"},
                        {"role": "user", "content": "покажи код в чате"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
                self.assertFalse((Path(root) / "app.py").exists())
        self.assertEqual([True], calls)
        self.assertNotIn("инструмент", output.getvalue())

    def test_different_tool_calls_keep_running(self):
        first = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "memory_read", "arguments": {}}}]}
        second = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "list_files", "arguments": {"path": "."}}}]}
        settings = agent.DEFAULT_SETTINGS.copy()
        settings["steps"] = 6
        responses = [first, second, {"role": "assistant", "content": "Готово."}]

        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "system", "content": "base"}, {"role": "user", "content": "дело"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=responses), redirect_stdout(output):
                agent.run_turn(messages, project, settings)
            self.assertNotIn("уже выполнялся", output.getvalue())

    def test_call_inside_prose_becomes_tool_call(self):
        message = agent.normalize_tool_call(
            {"role": "assistant", "content": 'Сейчас посмотрю файлы: {"name": "list_files", "arguments": {"path": "."}}'}
        )
        self.assertEqual([{"function": {"name": "list_files", "arguments": {"path": "."}}}], message["tool_calls"])
        self.assertEqual("", message["content"])

    def test_plain_text_with_braces_is_not_a_call(self):
        content = 'Массив выглядит так: {"a": 1, "b": 2} и это не вызов'
        message = agent.normalize_tool_call({"role": "assistant", "content": content})
        self.assertEqual(content, message["content"])

    def test_call_without_required_argument_is_ignored(self):
        content = 'готов: {"name": "read_file", "arguments": {}}'
        message = agent.normalize_tool_call({"role": "assistant", "content": content})
        self.assertNotIn("tool_calls", message)

    def test_empty_arguments_allowed_for_tool_without_params(self):
        message = agent.normalize_tool_call(
            {"role": "assistant", "content": '{"name": "memory_read", "arguments": {}}'}
        )
        self.assertEqual("memory_read", message["tool_calls"][0]["function"]["name"])

    def test_call_with_broken_escapes_is_repaired(self):
        content = ('{"name": "edit_file", "arguments": {"path": "a.py", "old_text": "x", '
                   '"new_text": "re.sub(\\d, s, t)"}}')
        message = agent.normalize_tool_call({"role": "assistant", "content": content})
        call = message["tool_calls"][0]["function"]
        self.assertEqual("edit_file", call["name"])
        self.assertEqual("re.sub(\\d, s, t)", call["arguments"]["new_text"])

    def test_call_with_extra_model_keys_is_normalized(self):
        message = agent.normalize_tool_call(
            {"role": "assistant",
             "content": '{"id": 3, "name": "read_file", "arguments": {"path": "a.txt"}, "type": "tool_call"}'}
        )
        self.assertEqual({"name": "read_file", "arguments": {"path": "a.txt"}},
                         message["tool_calls"][0]["function"])

    def test_unparsable_call_text_never_printed_as_answer(self):
        broken = ('{"name": "edit_file", "arguments": {"path": "a.py", "old_text": "a", '
                  '"new_text": "b "c" ')
        responses = [
            {"role": "assistant", "content": broken},
            {"role": "assistant", "content": "Файл обновлён."},
        ]
        with tempfile.TemporaryDirectory() as root:
            project = agent.ProjectTools(root)
            messages = [{"role": "system", "content": "base"}, {"role": "user", "content": "обнови a.py"}]
            output = io.StringIO()
            with patch("agent.chat", side_effect=responses), redirect_stdout(output):
                agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
            text = output.getvalue()
            self.assertNotIn('"arguments"', text)
            self.assertIn("не смог его разобрать", text)
            self.assertIn("Файл обновлён.", text)
            self.assertIn('"arguments"', project.reasoning_file.read_text(encoding="utf-8"))

    def test_menu_renders_frames(self):
        output = io.StringIO()
        with patch("builtins.input", side_effect=["0"]), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        text = output.getvalue()
        self.assertIn("PALACH", text)
        self.assertIn("Меню", text)
        self.assertEqual(0, text.count("\x1b"))

    def test_terminal_menu_clears_screen_between_actions(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        with patch("builtins.input", side_effect=["2", "", "", "0"]) as prompt, \
                patch("agent.clear_screen") as clear, redirect_stdout(Terminal()):
            self.assertEqual(0, agent.main())
        self.assertEqual(4, prompt.call_count)
        self.assertEqual(2, clear.call_count)

    def test_menu_returns_from_chat_with_clears(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        settings = agent.DEFAULT_SETTINGS.copy()
        with patch("builtins.input", side_effect=["1"]) as prompt, \
                patch("agent.clear_screen") as clear, \
                patch("agent.chat_session", return_value=True) as session, \
                patch("agent.load_settings", return_value=settings), \
                redirect_stdout(Terminal()):
            self.assertEqual(0, agent.main())
        self.assertEqual(1, prompt.call_count)
        self.assertEqual(2, clear.call_count)
        session.assert_called_once()

    def test_silent_server_aborts_the_request(self):
        class StallingStream:
            def __enter__(self):
                return self

            def __exit__(self, *error):
                return False

            def __iter__(self):
                yield self.event()
                time.sleep(5)

            def event(self):
                return json.dumps({"message": {"role": "assistant", "content": "начало"},
                                   "done": False}).encode() + b"\n"

        with patch("agent.OPENER") as opener, patch("agent.STALL_FIRST_SECONDS", 0.2), \
                patch("agent.STALL_NEXT_SECONDS", 0.2), patch("agent.STYLES_ON", False), \
                redirect_stdout(io.StringIO()):
            opener.open.return_value = StallingStream()
            with self.assertRaises(RuntimeError) as caught:
                agent.chat([], agent.DEFAULT_SETTINGS.copy())
        self.assertIn("перестала присылать", str(caught.exception))

    def test_colored_label_is_not_escaped_to_text(self):
        events = [json.dumps({"message": {"role": "assistant", "content": "ответ"}, "done": True}).encode() + b"\n"]
        output = io.StringIO()
        project = agent.ProjectTools(self.project_dir)
        messages = [{"role": "user", "content": "Привет"}]
        with patch("agent.OPENER") as opener, patch("agent.STYLES_ON", True), redirect_stdout(output):
            opener.open.return_value = self.Stream(events)
            agent.run_turn(messages, project, agent.DEFAULT_SETTINGS.copy())
        text = output.getvalue()
        self.assertIn("\x1b[1;36mАгент:\x1b[0m", text)
        self.assertNotIn("\\x1b", text)
        self.assertIn("ответ", text)

    @unittest.skipIf(agent.ctypes is None, "Windows console modes")
    def test_console_quick_edit_is_disabled_at_startup(self):
        captured = {}
        kernel = unittest.mock.Mock()
        kernel.GetStdHandle.return_value = 7
        kernel.GetConsoleMode.side_effect = lambda handle, ref: setattr(ref._obj, "value", 0x0083) or True
        kernel.SetConsoleMode.side_effect = lambda handle, mode: captured.setdefault("mode", mode) or True

        class Terminal(io.StringIO):
            def isatty(self):
                return True

        self.addCleanup(lambda: setattr(agent, "STYLES_ON", False))
        with patch.object(agent.ctypes.windll, "kernel32", kernel), \
                patch.dict(os.environ, {}, clear=False), redirect_stdout(Terminal()):
            os.environ.pop("NO_COLOR", None)
            self.assertTrue(agent.enable_styles())
        self.assertEqual((0x0083 | 0x0004) & ~0x0080, captured["mode"])
        self.assertTrue(agent.STYLES_ON)

    def test_endless_empty_events_abort_the_request(self):
        events = [json.dumps({"message": {"role": "assistant", "content": ""}, "done": False}).encode() + b"\n"
                  for _ in range(80)]
        with patch("agent.OPENER") as opener, patch("agent.STYLES_ON", False), redirect_stdout(io.StringIO()):
            opener.open.return_value = UiAndMemoryTests.Stream(events)
            with self.assertRaises(RuntimeError) as caught:
                agent.chat([], agent.DEFAULT_SETTINGS.copy())
        self.assertIn("пустые события", str(caught.exception))


class ShippedLanguageTests(unittest.TestCase):
    def test_copy_ships_english_as_default(self):
        self.assertEqual("en", SHIPPED_DEFAULT_LANGUAGE)

    def test_fresh_install_renders_english_menu(self):
        output = io.StringIO()
        with patch("builtins.input", side_effect=["0"]),                 patch("agent.load_settings", return_value=agent.DEFAULT_SETTINGS.copy()),                 patch.object(agent, "LANGUAGE", "en"), redirect_stdout(output):
            agent.main()
        text = output.getvalue()
        self.assertIn("Menu", text)
        self.assertNotIn("Меню", text)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for name, value in (("SESSIONS_ROOT", self.root / "sessions"),
                            ("MEMORY_ROOT", self.root / "memory"),
                            ("BACKUP_ROOT", self.root / "backups"),
                            ("REASONING_ROOT", self.root / "reasoning"),
                            ("SETTINGS_PATH", self.root / "settings.json")):
            patcher = patch(f"agent.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()
        self.settings = agent.DEFAULT_SETTINGS.copy()
        self.settings["project"] = str(self.project_dir)

    def tools(self):
        return agent.ProjectTools(self.project_dir, auto_approve=True, verbosity="quiet")

    def conversation(self, *pairs):
        """Build a system + user/assistant conversation from flat texts or (question, answer) pairs."""
        texts = []
        for item in pairs:
            texts.extend(item if isinstance(item, tuple) else [item])
        messages = agent.build_messages(self.tools(), self.settings)
        for index, content in enumerate(texts):
            messages.append({"role": "user" if index % 2 == 0 else "assistant", "content": content})
        return messages

    def test_saved_dialog_returns_without_the_system_prompt(self):
        agent.session_save(self.project_dir, self.settings,
                           self.conversation(("сделай игру", "готово"), ("запусти", "запустил")))
        restored = agent.session_load(self.project_dir)
        self.assertEqual(["user", "assistant", "user", "assistant"], [item["role"] for item in restored])
        self.assertEqual("сделай игру", restored[0]["content"])
        self.assertEqual("запусти", restored[-2]["content"])

    def test_saving_does_not_shorten_the_live_conversation(self):
        long_answer = "ю" * (agent.SESSION_CLIP + 3000)
        messages = self.conversation(("вопрос", long_answer))
        agent.session_save(self.project_dir, self.settings, messages)
        self.assertEqual(long_answer, messages[-1]["content"])
        self.assertLessEqual(len(agent.session_load(self.project_dir)[-1]["content"]),
                             agent.SESSION_CLIP + len("\n[...]"))

    def test_saved_dialog_is_capped(self):
        messages = self.conversation(*[("вопрос " + str(index), "ответ") for index in range(agent.SESSION_TURNS + 20)])
        agent.session_save(self.project_dir, self.settings, messages)
        self.assertEqual(agent.SESSION_TURNS, len(agent.session_load(self.project_dir)))

    def test_empty_dialog_is_not_saved(self):
        self.assertIsNone(agent.session_save(self.project_dir, self.settings,
                                             agent.build_messages(self.tools(), self.settings)))
        self.assertEqual([], agent.session_load(self.project_dir))

    def test_broken_session_file_is_ignored(self):
        agent.SESSIONS_ROOT.mkdir(parents=True, exist_ok=True)
        agent.session_file_for(self.project_dir).write_text("{не json", encoding="utf-8")
        self.assertEqual([], agent.session_load(self.project_dir))
        self.assertEqual(0, agent.session_size(self.project_dir))

    def test_each_project_has_its_own_dialog(self):
        other = self.root / "other"
        other.mkdir()
        agent.session_save(self.project_dir, self.settings, self.conversation("а", "б"))
        self.assertEqual([], agent.session_load(other))

    def test_chat_session_resumes_and_autosaves(self):
        agent.session_save(self.project_dir, self.settings, self.conversation("прошлый вопрос", "прошлый ответ"))
        turns = []

        def fake_turn(messages, project, settings, redraw=None):
            turns.append(len(messages))
            messages.append({"role": "assistant", "content": "новый ответ"})

        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value={"models": [{"name": self.settings["model"]}]}), \
                patch("agent.validate_model"), patch("agent.run_turn", side_effect=fake_turn), \
                patch("builtins.input", side_effect=["дальше", "/menu"]), redirect_stdout(output):
            agent.chat_session(self.settings)
        text = output.getvalue()
        self.assertIn("Продолжаю прошлый диалог", text)
        self.assertEqual([4], turns)
        saved = agent.session_load(self.project_dir)
        self.assertEqual("новый ответ", saved[-1]["content"])
        self.assertIn("Диалог: 4 реплик", self.chat_once(["/status", "/menu"]))

    def chat_once(self, inputs):
        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value={"models": [{"name": self.settings["model"]}]}), \
                patch("agent.validate_model"), patch("agent.run_turn"), \
                patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            agent.chat_session(self.settings)
        return output.getvalue()

    def test_clear_deletes_the_saved_dialog(self):
        agent.session_save(self.project_dir, self.settings, self.conversation("а", "б"))
        text = self.chat_once(["/clear", "/resume", "/menu"])
        self.assertIn("сохранённая история удалена", text)
        self.assertIn("Сохранённого диалога", text)
        self.assertFalse(agent.session_file_for(self.project_dir).exists())

    def test_resume_brings_back_the_saved_dialog(self):
        agent.session_save(self.project_dir, self.settings,
                           self.conversation("память о вчерашнем", "да"))
        turns = []

        def fake_turn(messages, project, settings, redraw=None):
            turns.append(" | ".join(str(item.get("content", "")) for item in messages))
            messages.append({"role": "assistant", "content": "новый ответ"})

        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value={"models": [{"name": self.settings["model"]}]}), \
                patch("agent.validate_model"), patch("agent.session_save"), \
                patch("agent.run_turn", side_effect=fake_turn), \
                patch("builtins.input", side_effect=["работай", "/resume", "ещё", "/menu"]), \
                redirect_stdout(output):
            agent.chat_session(self.settings)
        text = output.getvalue()
        self.assertIn("Вернул сохранённый диалог", text)
        self.assertIn("память о вчерашнем", turns[0])
        self.assertIn("работай", turns[0])
        self.assertNotIn("работай", turns[1])
        self.assertIn("ещё", turns[1])

    def test_recent_projects_are_ordered_and_limited(self):
        settings = agent.DEFAULT_SETTINGS.copy()
        folders = []
        for index in range(agent.RECENT_LIMIT + 4):
            folder = self.root / f"p{index}"
            folder.mkdir()
            folders.append(folder)
            agent.recent_touch(settings, folder)
        self.assertEqual(agent.RECENT_LIMIT, len(settings["recent_projects"]))
        self.assertEqual(str(folders[-1].resolve()), settings["recent_projects"][0])
        agent.recent_touch(settings, folders[1])
        self.assertEqual(str(folders[1].resolve()), settings["recent_projects"][0])
        self.assertEqual(1, len([item for item in settings["recent_projects"]
                                 if Path(item) == folders[1].resolve()]))

    def test_recent_projects_are_offered_when_choosing_a_folder(self):
        settings = agent.DEFAULT_SETTINGS.copy()
        agent.recent_touch(settings, self.project_dir)
        other = self.root / "other"
        other.mkdir()
        agent.recent_touch(settings, other)
        output = io.StringIO()
        with patch("builtins.input", side_effect=["2", "0"]), redirect_stdout(output):
            agent.choose_project(settings)
        text = output.getvalue()
        self.assertIn("Недавние папки", text)
        self.assertIn("other", text)
        self.assertIn("project", text)
        self.assertEqual(str(self.project_dir.resolve()), settings["project"])

    def test_recent_choice_falls_back_when_the_folder_is_gone(self):
        settings = agent.DEFAULT_SETTINGS.copy()
        ghost = self.root / "deleted"
        settings["recent_projects"] = [str(ghost)]
        output = io.StringIO()
        with patch("builtins.input", side_effect=[""]), redirect_stdout(output):
            agent.choose_project(settings)
        self.assertEqual("", settings["project"])
        self.assertNotIn("Недавние папки", output.getvalue())

    def test_new_settings_are_validated(self):
        agent.SETTINGS_PATH.write_text(json.dumps(
            {"custom_prompt": 12, "recent_projects": ["ok", 5]}), encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            settings = agent.load_settings()
        self.assertEqual("", settings["custom_prompt"])
        self.assertEqual([], settings["recent_projects"])
        self.assertEqual(2, output.getvalue().count("Неверное значение настройки"))
        agent.SETTINGS_PATH.write_text(json.dumps(
            {"custom_prompt": "писать коротко", "recent_projects": [str(self.project_dir)]}), encoding="utf-8")
        settings = agent.load_settings()
        self.assertEqual("писать коротко", settings["custom_prompt"])
        self.assertEqual([str(self.project_dir)], settings["recent_projects"])


class ContextCompressionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for name, value in (("MEMORY_ROOT", self.root / "memory"),
                            ("BACKUP_ROOT", self.root / "backups"),
                            ("REASONING_ROOT", self.root / "reasoning")):
            patcher = patch(f"agent.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()
        self.settings = agent.DEFAULT_SETTINGS.copy()
        self.settings["context"] = 1024

    def tools(self):
        return agent.ProjectTools(self.project_dir, auto_approve=True, verbosity="full")

    def long_dialog(self, rounds=12, size=4000):
        project = self.tools()
        messages = agent.build_messages(project, self.settings)
        for index in range(rounds):
            messages.append({"role": "user", "content": f"задача {index}: " + "а" * size})
            messages.append({"role": "assistant", "content": f"сделано {index}: " + "б" * size})
        return project, messages

    def test_estimate_tokens_tracks_the_text_size(self):
        small = agent.estimate_tokens([{"role": "user", "content": "x" * 40}])
        big = agent.estimate_tokens([{"role": "user", "content": "x" * 4000}])
        self.assertEqual(14, small)
        self.assertLess(small, big)
        call = {"function": {"name": "read_file", "arguments": {"path": "a.txt"}}}
        plain = agent.estimate_tokens([{"role": "assistant", "content": ""}])
        with_call = agent.estimate_tokens([{"role": "assistant", "content": "", "tool_calls": [call]}])
        self.assertLess(plain, with_call)

    def test_tail_split_keeps_tool_results_with_their_call(self):
        messages = [{"role": "system", "content": "base"}]
        messages += [{"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}] * 10
        messages += [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file"}}]},
                     {"role": "tool", "content": "data"}, {"role": "tool", "content": "more"}]
        start = agent.tail_start(messages)
        self.assertNotEqual("tool", messages[start]["role"])
        self.assertLessEqual(len(messages) - start, 8)

    def test_short_dialog_is_left_alone(self):
        project, messages = self.long_dialog(rounds=2, size=40)
        with patch("agent.chat") as call:
            self.assertFalse(agent.maybe_compress(messages, self.settings, project))
        call.assert_not_called()

    def test_old_turns_become_one_summary(self):
        project, messages = self.long_dialog()
        before = len(messages)
        with patch("agent.chat", return_value={"role": "assistant", "content": "- пользователь делал игру"}) as call:
            self.assertTrue(agent.maybe_compress(messages, self.settings, project))
        self.assertLess(len(messages), before)
        self.assertEqual("system", messages[0]["role"])
        self.assertIn("Сжатая память", messages[1]["content"])
        self.assertIn("- пользователь делал игру", messages[1]["content"])
        self.assertEqual(f"сделано {11}: " + "б" * 4000, messages[-1]["content"])
        self.assertIn("задача 0", call.call_args.args[0][1]["content"])
        self.assertIn("задача 5", call.call_args.args[0][1]["content"])
        self.assertNotIn("задача 11", call.call_args.args[0][1]["content"])
        self.assertIn("контекст сжат", project.reasoning_file.read_text(encoding="utf-8"))

    def test_summary_failure_keeps_the_dialog_usable(self):
        project, messages = self.long_dialog()
        size = len(messages)
        with patch("agent.chat", side_effect=OSError("сервер молчит")):
            self.assertFalse(agent.maybe_compress(messages, self.settings, project))
        self.assertEqual(size, len(messages))
        with patch("agent.chat", return_value={"role": "assistant", "content": "  "}):
            self.assertFalse(agent.maybe_compress(messages, self.settings, project))
        self.assertEqual(size, len(messages))

    def test_a_summary_that_saves_nothing_stops_further_passes(self):
        project = self.tools()
        messages = [{"role": "system", "content": "base"}]
        messages += [{"role": "user", "content": "а" * 8000}, {"role": "assistant", "content": "б" * 8000}]
        messages += [{"role": "user", "content": "x"}] * 12
        state = {}
        with patch("agent.chat", return_value={"role": "assistant", "content": "в" * 15000}):
            self.assertTrue(agent.maybe_compress(messages, self.settings, project, state))
        self.assertTrue(state["stalled"])

    def test_a_summary_that_frees_room_allows_the_next_pass(self):
        project = self.tools()
        messages = [{"role": "system", "content": "base"}]
        messages += [{"role": "user", "content": "а" * 8000}, {"role": "assistant", "content": "б" * 8000}]
        messages += [{"role": "user", "content": "x"}] * 12
        state = {}
        with patch("agent.chat", return_value={"role": "assistant", "content": "короткий итог"}):
            self.assertTrue(agent.maybe_compress(messages, self.settings, project, state))
        self.assertFalse(state.get("stalled", False))
        self.assertLess(len(messages), 15)

    def test_a_stalled_turn_never_calls_the_model_again(self):
        project, messages = self.long_dialog()
        with patch("agent.chat") as call:
            self.assertFalse(agent.maybe_compress(messages, self.settings, project, {"stalled": True}))
        call.assert_not_called()

    def test_turn_compresses_before_the_model_sees_the_dialog(self):
        project, messages = self.long_dialog()
        messages.append({"role": "user", "content": "продолжай"})
        seen = []

        def fake_chat(payload, settings, allow_tools=True, dry_run=False):
            seen.append(len(payload))
            if not allow_tools:
                return {"role": "assistant", "content": "- краткая память"}
            return {"role": "assistant", "content": "готово"}

        output = io.StringIO()
        with patch("agent.chat", side_effect=fake_chat), redirect_stdout(output):
            agent.run_turn(messages, project, self.settings)
        text = output.getvalue()
        self.assertIn("Контекст сжат", text)
        self.assertIn("Шаг 1/12", text)
        self.assertLess(seen[-1], 20)
        self.assertIn("- краткая память", messages[1]["content"])

    def test_quiet_mode_still_compresses_but_stays_silent(self):
        project, messages = self.long_dialog()
        settings = dict(self.settings, verbosity="quiet")
        output = io.StringIO()
        with patch("agent.chat", return_value={"role": "assistant", "content": "- память"}), redirect_stdout(output):
            agent.maybe_compress(messages, settings, project)
        self.assertIn("Сжатая память", messages[1]["content"])
        self.assertEqual("", output.getvalue())


class FileToolTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for name, value in (("BACKUP_ROOT", self.root / "backups"),
                            ("MEMORY_ROOT", self.root / "memory"),
                            ("REASONING_ROOT", self.root / "reasoning")):
            patcher = patch(f"agent.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project_dir = self.root / "project"
        (self.project_dir / "sub").mkdir(parents=True)
        (self.project_dir / "note.txt").write_text("первая\n", encoding="utf-8")
        (self.project_dir / "flat.txt").write_text("без переноса", encoding="utf-8")
        (self.project_dir / "bin.dat").write_bytes(b"\xff\xfe\x01")

    def tools(self, auto_approve=True):
        return agent.ProjectTools(self.project_dir, auto_approve=auto_approve, verbosity="quiet")

    def test_append_writes_at_the_end_and_keeps_a_backup(self):
        project = self.tools()
        project.read_file("note.txt")
        result = project.execute("append_file", {"path": "note.txt", "content": "вторая\n"})
        self.assertIn("записан", result)
        self.assertEqual("первая\nвторая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))
        self.assertIn("+вторая", project.last_diff)
        self.assertIn("Изменение отменено", project.undo_last_change())
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))

    def test_append_adds_the_missing_newline_itself(self):
        project = self.tools()
        project.read_file("flat.txt")
        project.append_file("flat.txt", "продолжение")
        self.assertEqual("без переноса\nпродолжение", (self.project_dir / "flat.txt").read_text(encoding="utf-8"))

    def test_append_requires_reading_the_file_first(self):
        project = self.tools()
        self.assertIn("Ошибка", project.execute("append_file", {"path": "note.txt", "content": "текст"}))
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))
        self.assertIn("Ошибка", project.execute("append_file", {"path": "note.txt", "content": "   "}))
        self.assertIn("Ошибка", project.execute("append_file", {"path": "ghost.txt", "content": "текст"}))
        self.assertIn("Ошибка", project.execute("append_file", {"path": "sub", "content": "текст"}))

    def test_append_can_be_refused(self):
        project = self.tools(auto_approve=False)
        project.read_file("note.txt")
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            result = project.append_file("note.txt", "вторая\n")
        self.assertIn("отклонил", result)
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))

    def test_delete_removes_and_undo_returns_the_file(self):
        project = self.tools()
        self.assertIn("Файл удалён", project.delete_file("note.txt"))
        self.assertFalse((self.project_dir / "note.txt").exists())
        self.assertIn("файл возвращён", project.undo_last_change())
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))

    def test_delete_needs_confirmation_outside_auto_mode(self):
        project = self.tools(auto_approve=False)
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            self.assertIn("отклонил удаление", project.delete_file("note.txt"))
        self.assertTrue((self.project_dir / "note.txt").exists())
        with patch("builtins.input", return_value="да"), redirect_stdout(io.StringIO()):
            self.assertIn("Файл удалён", project.delete_file("note.txt"))
        self.assertFalse((self.project_dir / "note.txt").exists())

    def test_delete_refuses_folders_root_and_missing_files(self):
        project = self.tools()
        self.assertIn("Ошибка", project.execute("delete_file", {"path": "sub"}))
        self.assertIn("Ошибка", project.execute("delete_file", {"path": "."}))
        self.assertIn("Ошибка", project.execute("delete_file", {"path": "../outside.txt"}))
        self.assertIn("уже нет", project.delete_file("ghost.txt"))
        self.assertTrue((self.project_dir / "sub").is_dir())

    def test_delete_and_undo_keep_binary_bytes(self):
        project = self.tools()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertIn("Файл удалён", project.delete_file("bin.dat"))
        self.assertIn("не текстовый", output.getvalue())
        project.undo_last_change()
        self.assertEqual(b"\xff\xfe\x01", (self.project_dir / "bin.dat").read_bytes())

    def test_move_renames_and_undo_moves_back(self):
        project = self.tools()
        self.assertIn("перемещён", project.move_file("note.txt", "sub/note.txt"))
        self.assertFalse((self.project_dir / "note.txt").exists())
        self.assertEqual("первая\n", (self.project_dir / "sub" / "note.txt").read_text(encoding="utf-8"))
        self.assertIn("снова", project.undo_last_change())
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))
        self.assertFalse((self.project_dir / "sub" / "note.txt").exists())

    def test_move_requires_a_free_name_and_a_real_source(self):
        project = self.tools()
        self.assertIn("Ошибка", project.execute("move_file", {"path": "ghost.txt", "new_path": "x.txt"}))
        self.assertIn("Ошибка", project.execute("move_file", {"path": "note.txt", "new_path": "bin.dat"}))
        self.assertIn("Ошибка", project.execute("move_file", {"path": "sub", "new_path": "x.txt"}))
        self.assertIn("Ошибка", project.execute("move_file", {"path": "note.txt", "new_path": "../out.txt"}))
        self.assertTrue((self.project_dir / "note.txt").exists())

    def test_move_can_be_refused(self):
        project = self.tools(auto_approve=False)
        with patch("builtins.input", return_value="нет"), redirect_stdout(io.StringIO()):
            self.assertIn("отклонил перемещение", project.move_file("note.txt", "other.txt"))
        self.assertTrue((self.project_dir / "note.txt").exists())
        self.assertFalse((self.project_dir / "other.txt").exists())

    def test_undo_stops_when_the_project_was_touched_by_hand(self):
        project = self.tools()
        project.delete_file("note.txt")
        (self.project_dir / "note.txt").write_text("кто-то другой\n", encoding="utf-8")
        self.assertIn("остановлена", project.undo_last_change())
        self.assertEqual("кто-то другой\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))
        project2 = self.tools()
        project2.move_file("flat.txt", "moved.txt")
        (self.project_dir / "moved.txt").write_text("правено руками\n", encoding="utf-8")
        self.assertIn("остановлена", project2.undo_last_change())

    def test_backup_records_carry_the_operation(self):
        project = self.tools()
        project.delete_file("note.txt")
        records = [json.loads(item.read_text(encoding="utf-8")) for item in
                   sorted(Path(agent.BACKUP_ROOT).glob("**/*.json"))]
        self.assertEqual(["delete"], [record["op"] for record in records])
        project2 = self.tools()
        project2.move_file("flat.txt", "moved.txt")
        records = [json.loads(item.read_text(encoding="utf-8")) for item in
                   sorted(Path(agent.BACKUP_ROOT).glob("**/*.json")) if "moved_from" in item.read_text(encoding="utf-8")]
        self.assertEqual(["flat.txt"], [record["moved_from"] for record in records])

    def test_write_backups_still_undo_after_the_new_record_format(self):
        project = self.tools()
        project.read_file("note.txt")
        project.write_file("note.txt", "первая\nвторая\n")
        backup = sorted(Path(agent.BACKUP_ROOT).glob("**/*.json"), reverse=True)[0]
        record = json.loads(backup.read_text(encoding="utf-8"))
        record.pop("op")
        backup.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        self.assertIn("Изменение отменено", project.undo_last_change())
        self.assertEqual("первая\n", (self.project_dir / "note.txt").read_text(encoding="utf-8"))

    def test_new_tools_are_offered_to_the_model(self):
        names = {item["function"]["name"] for item in agent.TOOLS}
        self.assertTrue({"append_file", "delete_file", "move_file"} <= names)
        self.assertTrue({"append_file", "delete_file", "move_file"} <= agent.TOOL_NAMES)
        for item in agent.TOOLS:
            if item["function"]["name"] in ("append_file", "delete_file", "move_file"):
                self.assertTrue(item["function"]["parameters"]["required"])

    def test_tool_calls_survive_the_normalizer(self):
        message = agent.normalize_tool_call({"role": "assistant", "content":
                                            '{"name":"delete_file","arguments":{"path":"note.txt"}}'})
        self.assertEqual("delete_file", message["tool_calls"][0]["function"]["name"])


class ChatCommandTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for name, value in (("SESSIONS_ROOT", self.root / "sessions"),
                            ("MEMORY_ROOT", self.root / "memory"),
                            ("BACKUP_ROOT", self.root / "backups"),
                            ("REASONING_ROOT", self.root / "reasoning"),
                            ("SETTINGS_PATH", self.root / "settings.json")):
            patcher = patch(f"agent.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()
        (self.project_dir / "note.txt").write_text("первая\n", encoding="utf-8")
        self.settings = agent.DEFAULT_SETTINGS.copy()
        self.settings["project"] = str(self.project_dir)
        self.turns = []
        self.projects = []

    def fake_turn(self, messages, project, settings, redraw=None):
        self.turns.append(" ".join(str(item.get("content", "")) for item in messages))
        self.projects.append(project)
        messages.append({"role": "assistant", "content": "сделал"})

    def chat(self, inputs, auto_approve=True, turn=None):
        self.settings["auto_approve"] = auto_approve
        output = io.StringIO()
        with patch("agent.ensure_ollama", return_value={"models": [{"name": self.settings["model"]}]}), \
                patch("agent.validate_model"), \
                patch("agent.run_turn", side_effect=turn or self.fake_turn), \
                patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            agent.chat_session(self.settings)
        return output.getvalue()

    def test_retry_repeats_the_last_request(self):
        text = self.chat(["сделай файл", "/retry", "/menu"])
        self.assertIn("Повторяю запрос", text)
        self.assertEqual(2, len(self.turns))
        self.assertIn("сделай файл", self.turns[1])
        self.assertNotIn("сделал", self.turns[1])

    def test_retry_without_a_previous_request_says_so(self):
        text = self.chat(["/retry", "/menu"])
        self.assertIn("Повторять нечего", text)
        self.assertEqual([], self.turns)

    def test_diff_shows_the_last_change(self):
        self.assertIn("не менял файлы", self.chat(["/diff", "/menu"]))

        def turn(messages, project, settings, redraw=None):
            project.read_file("note.txt")
            project.write_file("note.txt", "первая\nвторая\n")

        self.assertIn("+вторая", self.chat(["поправь note.txt", "/diff", "/menu"], turn=turn))

    def test_status_reports_the_context_usage(self):
        text = self.chat(["работай", "/status", "/menu"])
        self.assertIn("контекст ~", text)
        self.assertIn("Диалог: 2 реплик", text)

    def test_prompt_command_saves_custom_text(self):
        text = self.chat(["/prompt", "1", "всегда отвечай по-деловому", "0", "/status", "/menu"])
        self.assertIn("Настройка сохранена", text)
        self.assertEqual("всегда отвечай по-деловому", self.settings["custom_prompt"])
        saved = json.loads(agent.SETTINGS_PATH.read_text(encoding="utf-8"))
        self.assertEqual("всегда отвечай по-деловому", saved["custom_prompt"])
        self.assertIn("Свой текст", text)

    def test_prompt_command_appends_and_clears(self):
        self.settings["custom_prompt"] = "первая строка"
        self.chat(["/prompt", "2", "вторая строка", "3", "0", "/menu"])
        self.assertEqual("первая строка", self.settings["custom_prompt"])
        self.chat(["/prompt", "4", "0", "/menu"])
        self.assertEqual("", self.settings["custom_prompt"])

    def test_custom_prompt_reaches_the_model(self):
        self.settings["custom_prompt"] = "называй пользователя боссом"
        self.chat(["привет", "/menu"])
        self.assertIn("называй пользователя боссом", self.turns[0])

    def test_custom_prompt_is_editable_from_advanced_settings(self):
        output = io.StringIO()
        with patch("builtins.input", side_effect=["5", "8", "1", "писать коротко", "0", "0", "0"]), redirect_stdout(output):
            self.assertEqual(0, agent.main())
        self.assertEqual("писать коротко", json.loads(agent.SETTINGS_PATH.read_text(encoding="utf-8"))["custom_prompt"])
        self.assertIn("Свой текст в системном промте: задан", output.getvalue())

    def test_custom_prompt_is_cut_to_the_limit(self):
        settings = agent.DEFAULT_SETTINGS.copy()
        with patch("builtins.input", side_effect=["1", "ы" * 6000, "0"]), redirect_stdout(io.StringIO()):
            agent.edit_custom_prompt(settings)
        self.assertEqual(agent.CUSTOM_PROMPT_LIMIT, len(settings["custom_prompt"]))


class TrayTests(unittest.TestCase):
    def test_tray_is_refused_off_windows(self):
        output = io.StringIO()
        with patch.object(agent, "tray_ready", return_value=False), redirect_stdout(output):
            self.assertFalse(agent.minimize_to_tray())
        self.assertIn("Трей доступен только в Windows", output.getvalue())

    def test_tray_reports_a_windows_api_failure(self):
        output = io.StringIO()
        with patch.object(agent, "tray_ready", return_value=True), \
            patch.object(agent, "win_dlls", side_effect=OSError("нет shell32")), redirect_stdout(output):
            self.assertFalse(agent.minimize_to_tray())
        self.assertIn("Не удалось обратиться к Windows", output.getvalue())

    def test_tray_failure_when_the_window_thread_dies(self):
        output = io.StringIO()
        state = {"thread": None, "quit": False}

        class DeadThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                state["thread"] = self

            def is_alive(self):
                return False

        with patch.object(agent, "tray_ready", return_value=True), \
                patch.object(agent, "win_dlls", return_value=(None, None, None)), \
                patch.object(agent, "TRAY", state), \
                patch.object(agent.threading, "Thread", DeadThread), \
                patch.object(agent.time, "sleep"), redirect_stdout(output):
            self.assertFalse(agent.minimize_to_tray())
        self.assertIn("Не удалось поместить значок", output.getvalue())
        self.assertIsNone(state["thread"])

    def test_second_call_reports_the_existing_icon(self):
        output = io.StringIO()
        with patch.object(agent, "tray_ready", return_value=True), \
                patch.object(agent, "TRAY", {"thread": type("Alive", (), {"is_alive": lambda self: True})(),
                                             "quit": False}), redirect_stdout(output):
            self.assertTrue(agent.minimize_to_tray())
        self.assertIn("уже висит", output.getvalue())

    def test_menu_and_command_use_the_tray(self):
        called = []
        with patch("builtins.input", side_effect=["9", "0"]), \
            patch.object(agent, "minimize_to_tray", side_effect=lambda: called.append(1) or True), \
            redirect_stdout(io.StringIO()):
            self.assertEqual(0, agent.main())
        self.assertEqual([1], called)

    def test_tray_loop_is_not_started_on_other_systems(self):
        with patch.object(agent, "ctypes", None):
            self.assertFalse(agent.tray_ready())


class ConsoleEncodingTests(unittest.TestCase):
    def agent_source(self):
        return Path(agent.__file__).read_text(encoding="utf-8")

    def test_no_string_needs_a_richer_codec_than_cp1251(self):
        offenders = set()
        for node in ast.walk(ast.parse(self.agent_source())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for char in node.value:
                    try:
                        char.encode("cp1251")
                    except UnicodeEncodeError:
                        offenders.add(char)
        self.assertEqual(set(), offenders)

    def test_streams_drop_instead_of_crashing(self):
        if not hasattr(sys.stdout, "reconfigure"):
            self.skipTest("stdout has no reconfigure")
        self.assertIn(sys.stdout.errors, ("replace", "backslashreplace"))
        self.assertIn(sys.stderr.errors, ("replace", "backslashreplace"))

    def test_move_message_uses_plain_arrow(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        root = Path(box.name)
        for name, value in (("BACKUP_ROOT", root / "backups"),
                            ("MEMORY_ROOT", root / "memory"),
                            ("REASONING_ROOT", root / "reasoning")):
            patcher = patch(f"agent.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        project_dir = root / "project"
        project_dir.mkdir()
        (project_dir / "a.txt").write_text("одна\n", encoding="utf-8")
        project = agent.ProjectTools(project_dir, auto_approve=True)
        project.read_file("a.txt")
        with redirect_stdout(io.StringIO()):
            message = project.move_file("a.txt", "b.txt")
        self.assertIn("->", message)
        self.assertNotIn("\u2192", message)


if __name__ == "__main__":
    unittest.main()
