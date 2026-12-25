"""Repository governance and complexity reporting."""

import argparse
import ast
import re
import subprocess
from pathlib import Path

try:
    from .check_architecture import check_duplicate_code, check_source_architecture
except ImportError:
    from check_architecture import check_duplicate_code, check_source_architecture

REQUIRED = {
    "AGENTS.md": 100,
    "README.md": 100,
    "docs/ARCHITECTURE.md": 150,
    ".gitignore": 150,
    ".graphifyignore": 100,
}

FORBIDDEN_DIRS = {
    "debug", "logs", "outputs", "runs", "artifacts",
    "tmp", "temp", "private-data", "node_modules",
    "__pycache__", ".venn", ".venv", "reports", "dumps",
    "credentials", "secrets", "prompts", "private-prompts",
}

FORBIDDEN_SUFFIXES = {
    ".log", ".sqlite", ".sqlite3", ".db", ".db-wal",
    ".db-shm", ".pem", ".key", ".jpg", ".jpeg",
    ".png", ".webp", ".heic", ".gif", ".tiff",
    ".zip", ".npy", ".npz", ".pkl", ".parquet",
}

SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}
DATA_SUFFIXES = {".json", ".jsonl", ".csv", ".txt"}

DEPENDENCY_FILES = {
    "pyproject.toml", "uv.lock", "requirements.txt",
    "package.json", "package-lock.json", "pnpm-lock.yaml",
    "yarn.lock",
}

DATA_DIRECTORIES = {
    "fixtures", "schemas", "contracts", "config",
}

SOURCE_DIRECTORIES = {
    "src", "tests", "scripts", "portraitune",
}

REQUIRED_IGNORE_PATTERNS = {
    name: {
        ".env", ".env.*", "credentials/", "secrets/", "prompts/",
        "private-prompts/", "private-data/", "artifacts/", "outputs/",
        "runs/", "logs/", "debug/", "tmp/", "temp/", "graphify-out/",
        "*.pem", "*.key", "*.jpg", "*.jpeg", "*.png", "*.webp",
        "*.heic", "*.gif", "*.tiff", "*.sqlite", "*.sqlite3", "*.db",
        "*.sqlite-*", "*.sqlite3-*", "*.db-wal", "*.db-shm",
        "*.prompt", "*.prompt.*",
    }
    for name in (".gitignore", ".graphifyignore")
}

SENSITIVE_FILENAME = re.compile(
    r"(^|[._-])(credential|credentials|secret|secrets|api[_-]?key|token)"
    r"([._-]|$)",
    re.IGNORECASE,
)


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args],
        encoding="utf-8",
    )


def tracked_files(root):
    return [
        Path(name)
        for name in git(root, "ls-files", "-z").split("\0")
        if name
    ]


def inspect_repository(root):
    errors = []
    warnings = []
    docs = 0
    files = tracked_files(root)
    tracked = {p.as_posix() for p in files}

    for name in REQUIRED:
        if name not in tracked:
            errors.append(f"Missing tracked file: {name}")

    for relative in files:
        path = root / relative
        name = relative.as_posix()
        suffix = relative.suffix.lower()
        parts = {p.lower() for p in relative.parts[:-1]}

        if path.is_symlink() or not path.is_file():
            errors.append(f"Invalid tracked file: {name}")
            continue

        prohibited = _prohibited_artifact(path, parts, suffix)
        if prohibited:
            errors.append(f"{prohibited}: {name}")
            continue

        if (
            suffix in DATA_SUFFIXES
            and path.name not in DEPENDENCY_FILES
            and not parts & DATA_DIRECTORIES
            and not path.name.endswith("config.json")
        ):
            errors.append(f"Unapproved data file: {name}")

        if (
            suffix == ".py"
            and relative.parts[0] not in SOURCE_DIRECTORIES
        ):
            errors.append(f"Unapproved Python location: {name}")

        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"Invalid UTF-8: {name}")
            continue

        count = len(content.splitlines())
        if name in REQUIRED and count > REQUIRED[name]:
            errors.append(f"{name}: exceeds {REQUIRED[name]} lines")

        if suffix == ".md":
            docs += count

        if suffix in SOURCE_SUFFIXES and count > 400:
            warnings.append(f"Long source: {name} ({count} lines)")

        if suffix == ".py":
            try:
                tree = ast.parse(content)
            except SyntaxError:
                errors.append(f"Invalid Python syntax: {name}")
                continue

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    length = node.end_lineno - node.lineno + 1
                    if length > 60:
                        warnings.append(
                            f"Long function: {name}:{node.name} ({length})"
                        )

    warnings.extend(check_duplicate_code(root, files))
    errors.extend(_check_structural_governance(root, files, tracked))

    if docs > 500:
        errors.append(f"Documentation budget exceeded: {docs}/500 lines")

    return errors, warnings, docs


def _prohibited_artifact(path, parts, suffix):
    if SENSITIVE_FILENAME.search(path.name):
        return "Prohibited sensitive filename"
    if parts & FORBIDDEN_DIRS:
        return "Prohibited artifact"
    if suffix in FORBIDDEN_SUFFIXES:
        return "Prohibited artifact"
    if path.name.startswith(".env") and path.name != ".env.example":
        return "Prohibited artifact"
    if path.name.lower().endswith((".prompt", ".prompt.md", ".prompt.txt")):
        return "Prohibited prompt file"
    return None


def _check_structural_governance(root, files, tracked):
    return (
        check_source_architecture(root, set(files))
        + check_ignore_patterns(root, tracked)
    )


def check_ignore_patterns(root, tracked):
    errors = []
    for filename, required_patterns in REQUIRED_IGNORE_PATTERNS.items():
        if filename not in tracked:
            continue
        path = root / filename
        patterns = {
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        for pattern in sorted(required_patterns - patterns):
            errors.append(f"{filename}: missing privacy exclusion {pattern}")
    return errors


def category(path):
    if "tests" in path.parts or path.name.startswith("test_"):
        return "Tests"
    if path.suffix == ".md" and "prompts" not in path.parts:
        return "Documentation"
    if path.suffix in SOURCE_SUFFIXES or "prompts" in path.parts:
        return "Implementation"
    return "Other"


def report_complexity(root, base, head):
    totals = {
        name: [0, 0]
        for name in ("Implementation", "Tests", "Documentation", "Other")
    }

    diff = git(root, "diff", "--no-renames", "--numstat", "-z", base, head)
    for entry in diff.split("\0"):
        if not entry:
            continue
        added, removed, name = entry.split("\t", 2)
        if added == "-" or removed == "-":
            continue
        bucket = totals[category(Path(name))]
        bucket[0] += int(added)
        bucket[1] += int(removed)

    print("\nComplexity impact")
    print("| Category | Added | Removed | Net |")
    print("|---|---:|---:|---:|")

    for name, (added, removed) in totals.items():
        print(f"| {name} | {added} | {removed} | {added - removed:+} |")

    before = git(root, "ls-tree", "-r", "--name-only", "-z", base)
    after = git(root, "ls-tree", "-r", "--name-only", "-z", head)
    delta = after.count("\0") - before.count("\0")
    print(f"\nFile count delta: {delta:+}")

    changed = git(root, "diff", "--name-only", "-z", base, head)
    dependencies = [
        name for name in changed.split("\0")
        if Path(name).name in DEPENDENCY_FILES
    ]
    print("Dependency files changed:", ", ".join(dependencies) or "None")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    root = Path(args.root).resolve()

    errors, warnings, docs = inspect_repository(root)

    for warning in warnings:
        print(f"WARNING: {warning}")

    for error in errors:
        print(f"ERROR: {error}")

    print(f"Documentation: {docs}/500 lines")
    print(f"Errors: {len(errors)} | Warnings: {len(warnings)}")

    if args.base:
        report_complexity(root, args.base, args.head)

    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
