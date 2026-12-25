"""Source layout, dependency-boundary, and cycle checks."""

import ast
import io
import importlib.util
import tokenize
from collections import defaultdict
from pathlib import Path

SOURCE_PACKAGE = Path("src/portraitune")
DUPLICATE_CODE_MIN_TOKENS = 64
_IGNORED_DUPLICATE_TOKEN_TYPES = {
    tokenize.COMMENT,
    tokenize.DEDENT,
    tokenize.ENDMARKER,
    tokenize.INDENT,
    tokenize.NEWLINE,
    tokenize.NL,
}
ALLOWED_DOMAIN_DIRS = {
    Path("."),
    Path("contracts"),
    Path("providers"),
}
FORBIDDEN_DEPENDENCIES = {
    "portraitune.contracts": (
        "portraitune.artifacts",
        "portraitune.cli",
        "portraitune.database",
        "portraitune.engine",
        "portraitune.execution_store",
        "portraitune.images",
        "portraitune.providers",
    ),
    "portraitune.providers": (
        "portraitune.artifacts",
        "portraitune.cli",
        "portraitune.database",
        "portraitune.engine",
        "portraitune.execution_store",
    ),
    "portraitune.artifacts": (
        "portraitune.cli",
        "portraitune.engine",
        "portraitune.providers",
    ),
    "portraitune.database": (
        "portraitune.artifacts",
        "portraitune.cli",
        "portraitune.engine",
        "portraitune.providers",
    ),
    "portraitune.execution_store": (
        "portraitune.artifacts",
        "portraitune.cli",
        "portraitune.engine",
        "portraitune.providers",
    ),
    "portraitune.images": (
        "portraitune.artifacts",
        "portraitune.cli",
        "portraitune.engine",
        "portraitune.providers",
    ),
    "portraitune.engine": ("portraitune.cli",),
}


def _module_name(path):
    relative = path.relative_to(Path("src"))
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _module_imports(path, module, known_modules):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return set()

    imports = set()
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in known_modules:
                    imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            try:
                base = (
                    importlib.util.resolve_name(
                        "." * node.level + (node.module or ""), package
                    )
                    if node.level
                    else node.module
                )
            except (ImportError, ValueError):
                continue
            if not base:
                continue
            if base in known_modules:
                imports.add(base)
            for alias in node.names:
                target = f"{base}.{alias.name}"
                if target in known_modules:
                    imports.add(target)
    return imports


def _is_module_or_child(module, prefix):
    return module == prefix or module.startswith(f"{prefix}.")


def _dependency_errors(graph):
    errors = []
    for source, targets in sorted(graph.items()):
        for target in sorted(targets):
            for owner, forbidden in FORBIDDEN_DEPENDENCIES.items():
                if not _is_module_or_child(source, owner):
                    continue
                if any(_is_module_or_child(target, name) for name in forbidden):
                    errors.append(
                        f"Dependency boundary violation: {source} imports {target}"
                    )
    return errors


def _cycle_errors(graph):
    errors = []
    state = {}
    stack = []
    reported = set()

    def visit(module):
        state[module] = 1
        stack.append(module)
        for target in sorted(graph.get(module, ())):
            if state.get(target, 0) == 0:
                visit(target)
            elif state[target] == 1:
                cycle = stack[stack.index(target):]
                rotations = [
                    tuple(cycle[index:] + cycle[:index])
                    for index in range(len(cycle))
                ]
                key = min(rotations)
                if key not in reported:
                    reported.add(key)
                    errors.append(
                        "Circular source dependency: "
                        + " -> ".join((*key, key[0]))
                    )
        stack.pop()
        state[module] = 2

    for module in sorted(graph):
        if state.get(module, 0) == 0:
            visit(module)
    return errors


def check_duplicate_code(root, tracked_files):
    """Return advisory exact-token clone warnings for implementation files."""
    sources = sorted(
        path for path in tracked_files
        if path.suffix == ".py"
        and path.parts
        and path.parts[0] in {"scripts", "src"}
    )
    token_rows = {}
    signatures = {}
    windows = defaultdict(list)

    for relative in sources:
        try:
            source = (root / relative).read_text(encoding="utf-8")
            rows = [
                (item.type, item.string, item.start[0])
                for item in tokenize.generate_tokens(io.StringIO(source).readline)
                if item.type not in _IGNORED_DUPLICATE_TOKEN_TYPES
            ]
        except (OSError, UnicodeDecodeError, IndentationError, tokenize.TokenError):
            continue
        if len(rows) < DUPLICATE_CODE_MIN_TOKENS:
            continue
        token_rows[relative] = rows
        signature = [(kind, value) for kind, value, _ in rows]
        signatures[relative] = signature
        for start in range(len(signature) - DUPLICATE_CODE_MIN_TOKENS + 1):
            windows[tuple(signature[start:start + DUPLICATE_CODE_MIN_TOKENS])].append(
                (relative, start)
            )

    warnings = []
    for (left, right), candidates in sorted(_duplicate_anchors(windows).items()):
        best = None
        left_tokens = signatures[left]
        right_tokens = signatures[right]
        for left_start, right_start in candidates:
            start_left, start_right, length = _expand_duplicate_match(
                left_tokens, right_tokens, left_start, right_start
            )
            if best is None or length > best[0]:
                best = (length, start_left, start_right)
        if best is None:
            continue
        length, start_left, start_right = best
        left_rows = token_rows[left]
        right_rows = token_rows[right]
        warnings.append(
            "Advisory possible exact duplicate "
            f"({length} Python tokens): "
            f"{left.as_posix()}:{left_rows[start_left][2]}-"
            f"{left_rows[start_left + length - 1][2]} and "
            f"{right.as_posix()}:{right_rows[start_right][2]}-"
            f"{right_rows[start_right + length - 1][2]}"
        )
    return warnings


def _duplicate_anchors(windows):
    anchors = defaultdict(set)
    for occurrences in windows.values():
        by_file = defaultdict(set)
        for relative, start in occurrences:
            by_file[relative].add(start)
        names = sorted(by_file)
        for index, left in enumerate(names):
            for right in names[index + 1:]:
                for left_start in by_file[left]:
                    for right_start in by_file[right]:
                        anchors[(left, right)].add((left_start, right_start))
    return anchors


def _expand_duplicate_match(left, right, start_left, start_right):
    while (
        start_left > 0
        and start_right > 0
        and left[start_left - 1] == right[start_right - 1]
    ):
        start_left -= 1
        start_right -= 1
    length = DUPLICATE_CODE_MIN_TOKENS
    while (
        start_left + length < len(left)
        and start_right + length < len(right)
        and left[start_left + length] == right[start_right + length]
    ):
        length += 1
    return start_left, start_right, length


def check_source_architecture(root, tracked_files):
    errors = []
    source_files = {
        path for path in tracked_files
        if path.parts and path.parts[0] == "src" and path.suffix == ".py"
    }
    if not source_files:
        return errors

    package_files = set()
    for path in sorted(source_files):
        try:
            relative = path.relative_to(SOURCE_PACKAGE)
        except ValueError:
            errors.append(
                f"Python source must live under {SOURCE_PACKAGE.as_posix()}: "
                f"{path.as_posix()}"
            )
            continue
        if relative.parent not in ALLOWED_DOMAIN_DIRS:
            errors.append(
                f"Unapproved source domain directory: {relative.parent.as_posix()}"
            )
        package_files.add(path)

    required_packages = {SOURCE_PACKAGE / "__init__.py"}
    for path in package_files:
        if path.parent != SOURCE_PACKAGE:
            relative_parent = path.parent.relative_to(SOURCE_PACKAGE)
            required_packages.add(
                SOURCE_PACKAGE / relative_parent / "__init__.py"
            )
    for package in sorted(required_packages):
        if package not in tracked_files:
            errors.append(f"Missing package initializer: {package.as_posix()}")

    modules = {
        _module_name(path): root / path
        for path in package_files
        if path.is_relative_to(SOURCE_PACKAGE)
    }
    known_modules = set(modules)
    graph = {
        module: _module_imports(path, module, known_modules)
        for module, path in modules.items()
    }
    errors.extend(_dependency_errors(graph))
    errors.extend(_cycle_errors(graph))
    return errors
