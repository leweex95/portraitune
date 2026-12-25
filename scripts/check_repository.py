"""Repository governance and complexity reporting."""

import argparse
import ast
import subprocess
from pathlib import Path

REQUIRED = {
    "AGENTS.md": 100,
    "README.md": 100,
    "docs/ARCHITECTURE.md": 150,
}

FORBIDDEN_DIRS = {
    "debug", "logs", "outputs", "runs", "artifacts",
    "tmp", "temp", "private-data", "node_modules",
    "__pycache__", ".venn", ".venv", "reports", "dumps",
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
    "fixtures", "schemas", "contracts", "prompts", "config",
}

SOURCE_DIRECTORIES = {
    "src", "tests", "scripts", "portraitune",
}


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

        if (
            parts & FORBIDDEN_DIRS
            or suffix in FORBIDDEN_SUFFIXES
            or (
                path.name.startswith(".env")
                and path.name != ".env.example"
            )
        ):
            errors.append(f"Prohibited artifact: {name}")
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
        is_prompt = "prompts" in parts

        if name in REQUIRED and count > REQUIRED[name]:
            errors.append(f"{name}: exceeds {REQUIRED[name]} lines")

        if suffix == ".md" and not is_prompt:
            docs += count

        if is_prompt and count > 100:
            warnings.append(f"Long prompt: {name} ({count} lines)")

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

    if docs > 500:
        errors.append(f"Documentation budget exceeded: {docs}/500")

    return errors, warnings, docs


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
