"""Static guards for LLM-generated transformation scripts."""

from __future__ import annotations

import ast
import os

ALLOWED_IMPORTS = {
    "argparse",
    "collections",
    "csv",
    "datetime",
    "decimal",
    "functools",
    "glob",
    "itertools",
    "json",
    "math",
    "os",
    "re",
    "statistics",
    "sys",
    "typing",
}
FORBIDDEN_BUILTINS = {
    "__import__",
    "breakpoint",
    "compile",
    "delattr",
    "eval",
    "exec",
    "getattr",
    "globals",
    "input",
    "locals",
    "setattr",
    "vars",
}
FORBIDDEN_MODULE_REFERENCES = {
    "builtins",
    "ctypes",
    "importlib",
    "multiprocessing",
    "pty",
    "subprocess",
}
FORBIDDEN_OS_ATTRIBUTES = {
    "environ",
    "fork",
    "getenv",
    "popen",
    "posix_spawn",
    "system",
}
FORBIDDEN_DUNDER_ATTRIBUTES = {
    "__bases__",
    "__builtins__",
    "__class__",
    "__code__",
    "__dict__",
    "__globals__",
    "__mro__",
    "__subclasses__",
}
REQUIRED_ARGS = {"--input-data", "--output"}


def validate_generated_script(script_body: str) -> None:
    """Fail if a generated script violates the storage-agnostic contract."""
    try:
        tree = ast.parse(script_body)
    except SyntaxError as exc:
        raise ValueError(f"Generated script is not valid Python: {exc}") from exc

    errors: list[str] = []
    os_aliases, os_attr_aliases = _collect_os_aliases(tree)
    _check_import_allowlist(tree, errors)
    _check_forbidden_references(tree, errors, os_aliases, os_attr_aliases)
    _check_open_paths(tree, errors)
    _check_cli_contract(tree, errors)

    if errors:
        raise ValueError("Generated script failed validation: " + "; ".join(errors))


def _check_import_allowlist(tree: ast.AST, errors: list[str]) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                root = name.split(".", 1)[0]
                if root not in ALLOWED_IMPORTS:
                    errors.append(f"forbidden import '{name}' (module '{root}' is not allowed)")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".", 1)[0]
            if root not in ALLOWED_IMPORTS:
                errors.append(f"forbidden import from '{module}' (module '{root}' is not allowed)")
            elif module == "os":
                for alias in node.names:
                    if _is_forbidden_os_attr(alias.name):
                        errors.append(f"forbidden os access 'os.{alias.name}'")


def _collect_os_aliases(tree: ast.AST) -> tuple[set[str], dict[str, str]]:
    os_aliases = {"os"}
    os_attr_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                os_attr_aliases[alias.asname or alias.name] = alias.name
    return os_aliases, os_attr_aliases


def _root_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _root_name(node.value)
    if isinstance(node, ast.Call):
        return _root_name(node.func)
    if isinstance(node, ast.Subscript):
        return _root_name(node.value)
    return None


def _attribute_path(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _attribute_path(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Call):
        return _attribute_path(node.func)
    if isinstance(node, ast.Subscript):
        return _attribute_path(node.value)
    return ""


def _is_forbidden_os_attr(attr: str) -> bool:
    return (
        attr in FORBIDDEN_OS_ATTRIBUTES
        or attr.startswith("exec")
        or attr.startswith("spawn")
    )


def _check_forbidden_references(
    tree: ast.AST,
    errors: list[str],
    os_aliases: set[str],
    os_attr_aliases: dict[str, str],
) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in FORBIDDEN_BUILTINS:
                errors.append(f"forbidden builtin '{node.id}'")
            if node.id in FORBIDDEN_MODULE_REFERENCES:
                errors.append(f"forbidden reference '{node.id}'")
            if node.id in os_attr_aliases and _is_forbidden_os_attr(os_attr_aliases[node.id]):
                errors.append(f"forbidden os access 'os.{os_attr_aliases[node.id]}'")

        if isinstance(node, (ast.Name, ast.Attribute)):
            path = _attribute_path(node)
            root = path.split(".", 1)[0]
            if root in FORBIDDEN_MODULE_REFERENCES:
                errors.append(f"forbidden reference '{path}'")
            if path == "sys.modules":
                errors.append("forbidden reference 'sys.modules'")
            if isinstance(node, ast.Attribute):
                if node.attr in FORBIDDEN_DUNDER_ATTRIBUTES:
                    errors.append(f"forbidden dunder traversal attribute '{node.attr}'")
                if root in os_aliases and _is_forbidden_os_attr(node.attr):
                    errors.append(f"forbidden os access '{path}'")
                if root == "signal":
                    errors.append(f"forbidden signal access '{path}'")

        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in FORBIDDEN_DUNDER_ATTRIBUTES:
                errors.append(f"forbidden dunder traversal string '{node.value}'")


def _check_open_paths(tree: ast.AST, errors: list[str]) -> None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_open_call(node.func):
            continue
        path_arg = node.args[0] if node.args else _keyword_value(node, "file")
        if path_arg is None:
            continue
        path = _literal_string(path_arg)
        if path is None:
            continue
        mode = _open_mode(node)
        normalized = path.replace("\\", "/")
        parts = [part for part in normalized.split("/") if part]
        if os.path.isabs(path) or normalized.startswith("/") or ".." in parts:
            errors.append(f"forbidden open path '{path}'")
            continue
        if _is_write_mode(mode):
            if not (parts and parts[0] == "output"):
                errors.append(f"forbidden write outside ./output: '{path}'")
        elif parts and parts[0] not in {"input", "."}:
            errors.append(f"forbidden read outside ./input or script directory: '{path}'")


def _is_open_call(func: ast.AST) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "open"
    return isinstance(func, ast.Attribute) and func.attr == "open"


def _keyword_value(node: ast.Call, name: str) -> ast.AST | None:
    for keyword in node.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _literal_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _open_mode(node: ast.Call) -> str:
    mode_node = node.args[1] if len(node.args) > 1 else _keyword_value(node, "mode")
    mode = _literal_string(mode_node) if mode_node is not None else None
    return mode or "r"


def _is_write_mode(mode: str) -> bool:
    return any(flag in mode for flag in ("w", "a", "x", "+"))


def _check_cli_contract(tree: ast.AST, errors: list[str]) -> None:
    strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    missing = sorted(REQUIRED_ARGS - strings)
    if missing:
        errors.append("missing required CLI arg(s): " + ", ".join(missing))
