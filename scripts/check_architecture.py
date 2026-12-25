"""Source layout, dependency-boundary, and cycle checks."""

import ast
import importlib.util
from pathlib import Path

SOURCE_PACKAGE = Path("src/portraitune")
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
