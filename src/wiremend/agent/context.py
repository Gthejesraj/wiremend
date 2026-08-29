from __future__ import annotations

import ast
import fnmatch
from pathlib import Path
from typing import cast

from wiremend.agent.models import AgentMigrationRequest
from wiremend.impact.python_scanner import (
    _extract_url_like_value,
    _http_method_from_call,
    _path_matches,
)
from wiremend.models import ApiChange, ImpactLocation

SECRET_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "credentials.json",
    "secrets.*",
)
EXCLUDED_PARTS = {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__"}


def build_agent_request(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
    deterministic_reason: str,
) -> AgentMigrationRequest:
    source_path = resolve_repo_file(repo_path, location.file_path)
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(source_path))
    call = _find_matching_call(tree, change, location.line)
    if call is None:
        msg = f"Could not find impacted HTTP call at {location.file_path}:{location.line}"
        raise ValueError(msg)

    containing_function = _containing_function(tree, call)
    surrounding = _source_for_node(source, containing_function or call)
    json_expression = _json_expression(source, call)
    imports = tuple(_imports(source, tree))
    in_scope_names = (
        tuple(_in_scope_names(containing_function, call.lineno))
        if containing_function
        else ()
    )

    return AgentMigrationRequest(
        endpoint=change.path,
        method=change.method.value.upper() if change.method is not None else "",
        change_type=change.change_type.value,
        change_explanation=change.explanation,
        old_schema_fragment=_schema_fragment(change.previous_schema),
        new_schema_fragment=_schema_fragment(change.new_schema),
        affected_source_file=location.file_path,
        affected_line=location.line,
        affected_function=containing_function.name if containing_function is not None else None,
        http_call_expression=ast.get_source_segment(source, call) or "",
        request_payload_expression=json_expression,
        nearby_imports=imports,
        surrounding_source=surrounding,
        in_scope_names=in_scope_names,
        deterministic_planner_reason=deterministic_reason,
    )


def resolve_repo_file(repo_path: Path, relative_file: str) -> Path:
    candidate = Path(relative_file)
    if candidate.is_absolute() or ".." in candidate.parts:
        msg = f"Agent context file must be a relative path inside the repository: {relative_file}"
        raise ValueError(msg)
    if any(part in EXCLUDED_PARTS for part in candidate.parts):
        msg = f"Agent context file is excluded: {relative_file}"
        raise ValueError(msg)
    if _is_secret_path(candidate):
        msg = f"Agent context file is secret-like and excluded: {relative_file}"
        raise ValueError(msg)

    root = repo_path.resolve()
    unresolved_path = root / candidate
    if unresolved_path.is_symlink():
        msg = f"Agent context file may not be a symlink: {relative_file}"
        raise ValueError(msg)
    path = unresolved_path.resolve()
    if not path.is_file() or not path.is_relative_to(root):
        msg = f"Agent context file escapes repository: {relative_file}"
        raise ValueError(msg)
    return path


def _is_secret_path(path: Path) -> bool:
    return any(fnmatch.fnmatch(part, pattern) for part in path.parts for pattern in SECRET_PATTERNS)


def _find_matching_call(tree: ast.AST, change: ApiChange, line: int) -> ast.Call | None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or node.lineno != line:
            continue
        method = _http_method_from_call(node)
        if method is None or method != change.method or not node.args:
            continue
        extracted = _extract_url_like_value(node.args[0])
        if extracted is None:
            continue
        url, _confidence = extracted
        if _path_matches(change.path, url):
            return node
    return None


def _containing_function(
    tree: ast.AST,
    child: ast.Call,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    best: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if node.end_lineno is None:
            continue
        if node.lineno <= child.lineno <= node.end_lineno and (
            best is None or node.lineno >= best.lineno
        ):
            best = node
    return best


def _source_for_node(source: str, node: ast.AST) -> str:
    segment = ast.get_source_segment(source, node)
    return segment if segment is not None else ""


def _json_expression(source: str, call: ast.Call) -> str | None:
    for keyword in call.keywords:
        if keyword.arg == "json":
            return ast.get_source_segment(source, keyword.value)
    return None


def _imports(source: str, tree: ast.AST) -> list[str]:
    imports: list[str] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            segment = ast.get_source_segment(source, node)
            if segment is not None:
                imports.append(segment)
    return imports


def _in_scope_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    before_line: int,
) -> list[str]:
    names: set[str] = set()
    for arg in (
        list(function.args.posonlyargs)
        + list(function.args.args)
        + list(function.args.kwonlyargs)
    ):
        names.add(arg.arg)
    if function.args.vararg is not None:
        names.add(function.args.vararg.arg)
    if function.args.kwarg is not None:
        names.add(function.args.kwarg.arg)

    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and node.lineno < before_line:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif (
            isinstance(node, ast.AnnAssign)
            and node.lineno < before_line
            and isinstance(node.target, ast.Name)
        ):
            names.add(node.target.id)
    return sorted(names)


def _schema_fragment(schema: object) -> dict[str, object] | None:
    if schema is None:
        return None
    if hasattr(schema, "model_dump"):
        return cast(dict[str, object], schema.model_dump(mode="json"))
    return None
