from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from wiremend.impact.python_scanner import (
    _extract_url_like_value,
    _http_method_from_call,
    _path_matches,
)
from wiremend.models import ApiChange, ImpactLocation, SourceEdit


@dataclass(frozen=True)
class DictPayloadAnalysis:
    file_path: Path
    source: str
    keys: frozenset[str]
    insert_offset: int | None
    insert_text_template: str | None
    removable_key_edits: dict[str, SourceEdit]
    unsupported_reason: str | None = None


def analyze_json_payload(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
) -> DictPayloadAnalysis | None:
    file_path = repo_path / location.file_path
    source = file_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(file_path))
    line_offsets = _line_offsets(source)

    call = _find_matching_call(tree, change, location.line)
    if call is None:
        return None

    json_expr = _json_keyword_value(call)
    if json_expr is None:
        return DictPayloadAnalysis(
            file_path=file_path,
            source=source,
            keys=frozenset(),
            insert_offset=None,
            insert_text_template=None,
            removable_key_edits={},
            unsupported_reason="HTTP call does not pass a json= payload.",
        )

    payload_expr = json_expr
    if isinstance(json_expr, ast.Name):
        assigned = _resolve_local_assignment(tree, json_expr.id, call.lineno)
        if assigned is None:
            return DictPayloadAnalysis(
                file_path=file_path,
                source=source,
                keys=frozenset(),
                insert_offset=None,
                insert_text_template=None,
                removable_key_edits={},
                unsupported_reason=f"Could not resolve local payload variable '{json_expr.id}'.",
            )
        payload_expr = assigned

    if not isinstance(payload_expr, ast.Dict):
        return DictPayloadAnalysis(
            file_path=file_path,
            source=source,
            keys=frozenset(),
            insert_offset=None,
            insert_text_template=None,
            removable_key_edits={},
            unsupported_reason="json= payload is not a statically identifiable dictionary.",
        )

    return _analyze_dict_payload(file_path, source, line_offsets, payload_expr)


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


def _json_keyword_value(call: ast.Call) -> ast.AST | None:
    for keyword in call.keywords:
        if keyword.arg == "json":
            return keyword.value
    return None


def _resolve_local_assignment(tree: ast.AST, name: str, before_line: int) -> ast.AST | None:
    matches: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or node.lineno >= before_line:
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            matches.append(node.value)
    return matches[-1] if matches else None


def _analyze_dict_payload(
    file_path: Path,
    source: str,
    line_offsets: list[int],
    node: ast.Dict,
) -> DictPayloadAnalysis:
    keys: set[str] = set()
    removable_key_edits: dict[str, SourceEdit] = {}
    key_quote = '"'
    key_indent = _fallback_indent(source, node.lineno) + "    "

    for key_node, value_node in zip(node.keys, node.values, strict=True):
        if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
            continue
        key = key_node.value
        keys.add(key)
        key_quote = _quote_at(source, _offset(line_offsets, key_node.lineno, key_node.col_offset))
        key_indent = _line_indent(source.splitlines()[key_node.lineno - 1])
        removal = _removal_edit(file_path, source, line_offsets, key, key_node, value_node)
        if removal is not None:
            removable_key_edits[key] = removal

    insert_offset, template = _insertion_template(source, line_offsets, node, key_indent, key_quote)
    return DictPayloadAnalysis(
        file_path=file_path,
        source=source,
        keys=frozenset(keys),
        insert_offset=insert_offset,
        insert_text_template=template,
        removable_key_edits=removable_key_edits,
    )


def _insertion_template(
    source: str,
    line_offsets: list[int],
    node: ast.Dict,
    key_indent: str,
    key_quote: str,
) -> tuple[int | None, str | None]:
    if node.end_lineno is None or node.end_col_offset is None:
        return None, None

    if node.lineno == node.end_lineno:
        close_offset = _offset(line_offsets, node.end_lineno, node.end_col_offset - 1)
        open_offset = _offset(line_offsets, node.lineno, node.col_offset)
        inner = source[open_offset + 1 : close_offset].strip()
        prefix = ", " if inner else ""
        return close_offset, f"{prefix}{key_quote}{{key}}{key_quote}: {{value}}"

    close_line_offset = line_offsets[node.end_lineno - 1]
    return close_line_offset, f"{key_indent}{key_quote}{{key}}{key_quote}: {{value}},\n"


def _removal_edit(
    file_path: Path,
    source: str,
    line_offsets: list[int],
    key: str,
    key_node: ast.Constant,
    value_node: ast.expr,
) -> SourceEdit | None:
    if key_node.lineno != value_node.lineno:
        return None
    if key_node.end_lineno is None or value_node.end_lineno is None:
        return None
    if key_node.lineno != key_node.end_lineno or value_node.lineno != value_node.end_lineno:
        return None

    line_start = line_offsets[key_node.lineno - 1]
    next_line_start = (
        line_offsets[key_node.lineno] if key_node.lineno < len(line_offsets) else len(source)
    )
    line_text = source[line_start:next_line_start]
    if key not in line_text:
        return None
    return SourceEdit(
        file_path=str(file_path),
        start_offset=line_start,
        end_offset=next_line_start,
        original_text=line_text,
        replacement_text="",
    )


def _line_offsets(source: str) -> list[int]:
    offsets = [0]
    for index, char in enumerate(source):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def _offset(line_offsets: list[int], line: int, col: int) -> int:
    return line_offsets[line - 1] + col


def _quote_at(source: str, offset: int) -> str:
    if offset < len(source) and source[offset] in {"'", '"'}:
        return source[offset]
    return '"'


def _line_indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _fallback_indent(source: str, line: int) -> str:
    lines = source.splitlines()
    if not lines:
        return ""
    return _line_indent(lines[max(0, line - 1)])
