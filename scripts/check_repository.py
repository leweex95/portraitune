"""Enforce repository hygiene and documentation budgets."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()

REQUIRED = {
    "AGENTS.md": 100,
    "README.md": 100,
    "docs/ARCHITECTURE.md": 150,
}

FORBIDDEN_DIRS = {
    "debug", "logs", "outputs", "runs", "artifacts",
    "tmp", "temp", "private-data", "node_modules",
    "__pycache__", ".venv",
}

FORBIDDEN_SUFFIXES = {
    ".log", ".sqlite", ".sqlite3", ".db",
    ".db-wal", ".db-shm", ".pem", ".key",
    ".jpg", ".jpeg", ".png", ".webp", ".heic",
    ".gif", ".tiff",
}

SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}


def tracked_files():
    output = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z"]
    )
    return [
        Path(name)
        for name in output.decode("utf-8").split("\0")
        if name
    ]


def line_count(path):
    return len(path.read_text(encoding="utf-8").splitlines())


def main():
    errors = []
    warnings = []
    docs = 0

    files = tracked_files()
    tracked = {path.as_posix() for path in files}

    for name, limit in REQUIRED.items():
        path = ROOT / name
        if name not in tracked or not path.is_file():
            errors.append(f"Missing tracked file: {name}")
        elif line_count(path) > limit:
            errors.append(f"{name}: exceeds {limit} lines")

    for relative in files:
        path = ROOT / relative

        if not path.is_file():
            continue

        if (
            FORBIDDEN_DIRS.intersection(relative.parts[:-1])
            or relative.suffix.lower() in FORBIDDEN_SUFFIXES
            or (
                path.name.startswith(".env")
                and path.name != ".env.example"
            )
        ):
            errors.append(f"Prohibited artifact: {relative}")

        if path.suffix.lower() == ".md":
            docs += line_count(path)

        if path.suffix.lower() in SOURCE_SUFFIXES:
            count = line_count(path)
            if count > 400:
                warnings.append(f"{relative}: {count} lines")

        if "prompts" in relative.parts and path.suffix in {
            ".md", ".txt", ".jinja", ".jinja2"
        }:
            if line_count(path) > 100:
                warnings.append(f"Long prompt: {relative}")

    if docs > 500:
        errors.append(f"Documentation budget: {docs}/500 lines")

    for warning in warnings:
        print(f"WARNING: {warning}")

    for error in errors:
        print(f"ERROR: {error}")

    print(
        f"Files: {len(files)} | Documentation: {docs}/500 | "
        f"Errors: {len(errors)} | Warnings: {len(warnings)}"
    )

    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
