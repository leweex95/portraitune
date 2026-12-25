import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.check_repository import (
    REQUIRED_IGNORE_PATTERNS,
    REQUIRED,
    inspect_repository,
    report_complexity,
)


class GovernanceTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Governance Test")

        for name in REQUIRED:
            if name in REQUIRED_IGNORE_PATTERNS:
                content = "\n".join(sorted(REQUIRED_IGNORE_PATTERNS[name])) + "\n"
            else:
                content = "# Test\n"
            self.write(name, content)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.root), *args],
            encoding="utf-8",
        ).strip()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git("add", "-f", "--", name)

    def inspect(self):
        return inspect_repository(self.root)

    def test_valid_repository(self):
        errors, warnings, _ = self.inspect()
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_missing_required_file(self):
        self.git("rm", "-f", "AGENTS.md")
        errors, _, _ = self.inspect()
        self.assertTrue(any("Missing" in e for e in errors))

    def test_document_limit(self):
        self.write("README.md", "line\n" * 101)
        errors, _, _ = self.inspect()
        self.assertTrue(any("exceeds" in e for e in errors))

    def test_total_document_budget(self):
        self.write("docs/extra.md", "line\n" * 501)
        errors, _, _ = self.inspect()
        self.assertTrue(any("budget exceeded" in e for e in errors))

    def test_prohibited_artifact(self):
        self.write("outputs/result.json", "{}")
        errors, _, _ = self.inspect()
        self.assertTrue(any("Prohibited artifact" in e for e in errors))

    def test_unapproved_data(self):
        self.write("result.json", "{}")
        errors, _, _ = self.inspect()
        self.assertTrue(any("Unapproved data" in e for e in errors))

    def test_unapproved_python(self):
        self.write("debug_script.py", "print('debug')")
        errors, _, _ = self.inspect()
        self.assertTrue(any("Unapproved Python" in e for e in errors))

    def test_invalid_utf8(self):
        path = self.root / "README.md"
        path.write_bytes(b"\xff\xfe")
        self.git("add", "README.md")
        errors, _, _ = self.inspect()
        self.assertTrue(any("Invalid UTF-8" in e for e in errors))

    def test_function_warning(self):
        self.write("src/portraitune/__init__.py", "")
        self.write("src/portraitune/example.py", "def example():\n" + "    pass\n" * 61)
        errors, warnings, _ = self.inspect()
        self.assertEqual(errors, [])
        self.assertTrue(any("Long function" in w for w in warnings))

    def test_source_warning(self):
        self.write("src/portraitune/__init__.py", "")
        self.write("src/portraitune/example.py", "# comment\n" * 401)
        errors, warnings, _ = self.inspect()
        self.assertEqual(errors, [])
        self.assertTrue(any("Long source" in w for w in warnings))

    def test_private_prompt_directory_is_prohibited(self):
        self.write("prompts/p01.md", "line\n" * 501)
        errors, _, _ = self.inspect()
        self.assertTrue(any("Prohibited artifact" in error for error in errors))

    def test_private_credential_filename_is_prohibited(self):
        self.write("config/provider_api_key.json", "{}")
        errors, _, _ = self.inspect()
        self.assertTrue(
            any("Prohibited sensitive filename" in error for error in errors)
        )

    def test_missing_graphify_privacy_exclusion_is_an_error(self):
        self.write(".graphifyignore", "private-data/\n")
        errors, _, _ = self.inspect()
        self.assertTrue(
            any("missing privacy exclusion" in error for error in errors)
        )

    def test_complexity_report(self):
        self.git("commit", "-qm", "Initial")
        base = self.git("rev-parse", "HEAD")

        self.write("src/example.py", "x = 1\n")
        self.git("commit", "-qm", "Add source")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            report_complexity(self.root, base, "HEAD")

        self.assertIn("| Implementation | 1 | 0 | +1 |", output.getvalue())
        self.assertIn("File count delta: +1", output.getvalue())


if __name__ == "__main__":
    unittest.main()
