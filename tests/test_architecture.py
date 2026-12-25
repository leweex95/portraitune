import tempfile
import unittest
from pathlib import Path

from scripts.check_architecture import check_duplicate_code
from scripts.check_repository import check_source_architecture


class SourceArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tracked = set()
        self.write("src/portraitune/__init__.py", "")
        self.write("src/portraitune/config.py", "")
        self.write("src/portraitune/contracts/__init__.py", "")
        self.write("src/portraitune/contracts/v1.py", "")
        self.write("src/portraitune/providers/__init__.py", "")
        self.write(
            "src/portraitune/providers/base.py",
            "from ..contracts.v1 import Contract\n",
        )

    def write(self, name, content):
        path = Path(name)
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.tracked.add(path)

    def errors(self):
        return check_source_architecture(self.root, self.tracked)

    def test_domain_package_layout_and_allowed_dependencies(self):
        self.assertEqual(self.errors(), [])

    def test_unapproved_source_directory_is_rejected(self):
        self.write("src/portraitune/experiments/__init__.py", "")
        self.write("src/portraitune/experiments/run.py", "")
        self.assertTrue(
            any("Unapproved source domain directory" in error for error in self.errors())
        )

    def test_source_outside_product_package_is_rejected(self):
        self.write("src/utility.py", "")
        self.assertTrue(
            any("must live under src/portraitune" in error for error in self.errors())
        )

    def test_layer_boundary_is_enforced(self):
        self.write("src/portraitune/engine.py", "")
        self.write(
            "src/portraitune/providers/base.py",
            "from ..engine import ExecutionEngine\n",
        )
        self.assertTrue(
            any("Dependency boundary violation" in error for error in self.errors())
        )

    def test_circular_imports_are_rejected(self):
        self.write(
            "src/portraitune/providers/base.py",
            "from .http import HttpClient\n",
        )
        self.write(
            "src/portraitune/providers/http.py",
            "from .base import Provider\n",
        )
        self.assertTrue(
            any("Circular source dependency" in error for error in self.errors())
        )


class DuplicateCodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tracked = set()

    def write(self, name, content):
        path = Path(name)
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.tracked.add(path)

    def test_advisory_finds_token_clone_ignoring_comments_and_whitespace(self):
        source = "def score(value):\n" + "".join(
            f"    value += {index}\n" for index in range(26)
        ) + "    return value\n"
        self.write("src/portraitune/first.py", source)
        self.write(
            "src/portraitune/second.py",
            "# comments and indentation do not affect the clone\n"
            + source.replace("    ", "\t"),
        )

        warnings = check_duplicate_code(self.root, self.tracked)

        self.assertEqual(len(warnings), 1)
        self.assertIn("Advisory possible exact duplicate", warnings[0])
        self.assertIn("first.py", warnings[0])
        self.assertIn("second.py", warnings[0])

    def test_advisory_ignores_tests_and_small_matches(self):
        source = "def small(value):\n    return value + 1\n"
        self.write("src/portraitune/first.py", source)
        self.write("tests/second.py", source)

        self.assertEqual(check_duplicate_code(self.root, self.tracked), [])


if __name__ == "__main__":
    unittest.main()
