from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from wiremend.models import HttpMethod, ImpactConfidence, ImpactLocation

IGNORED_DIRS = {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__"}
HTTP_METHOD_NAMES = {method.value for method in HttpMethod}


@dataclass(frozen=True)
class HttpCall:
    file_path: Path
    line: int
    method: HttpMethod
    url: str
    confidence: ImpactConfidence
    matched_text: str

    def matches(self, openapi_path: str, method: HttpMethod | None) -> bool:
        if method is not None and self.method != method:
            return False
        return _path_matches(openapi_path, self.url)

    def to_impact_location(self, repo_path: Path) -> ImpactLocation:
        return ImpactLocation(
            file_path=str(self.file_path.relative_to(repo_path)),
            line=self.line,
            confidence=self.confidence,
            matched_text=self.matched_text,
        )


def scan_python_files(repo_path: Path) -> tuple[int, tuple[HttpCall, ...]]:
    files = list(_iter_python_files(repo_path))
    calls: list[HttpCall] = []
    for file_path in files:
        text = file_path.read_text(encoding="utf-8")
        ast_calls = _scan_ast(file_path, text)
        ast_call_keys = {(call.line, call.method) for call in ast_calls}
        text_calls = [
            call
            for call in _scan_text(file_path, text)
            if (call.line, call.method) not in ast_call_keys
        ]
        calls.extend(ast_calls)
        calls.extend(text_calls)
    return len(files), tuple(calls)


def _iter_python_files(repo_path: Path) -> Iterable[Path]:
    for file_path in sorted(repo_path.rglob("*.py")):
        if any(part in IGNORED_DIRS for part in file_path.relative_to(repo_path).parts):
            continue
        yield file_path


def _scan_ast(file_path: Path, text: str) -> list[HttpCall]:
    try:
        tree = ast.parse(text, filename=str(file_path))
    except SyntaxError:
        return []

    calls: list[HttpCall] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = _http_method_from_call(node)
        if method is None or not node.args:
            continue
        extracted = _extract_url_like_value(node.args[0])
        if extracted is None:
            continue
        url, confidence = extracted
        if not url:
            continue
        calls.append(
            HttpCall(
                file_path=file_path,
                line=node.lineno,
                method=method,
                url=url,
                confidence=confidence,
                matched_text=url,
            )
        )
    return calls


def _http_method_from_call(node: ast.Call) -> HttpMethod | None:
    function = node.func
    if not isinstance(function, ast.Attribute):
        return None
    name = function.attr.lower()
    if name not in HTTP_METHOD_NAMES:
        return None
    return HttpMethod(name)


def _extract_url_like_value(node: ast.AST) -> tuple[str, ImpactConfidence] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, ImpactConfidence.HIGH

    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                parts.append("")
            else:
                return None
        return "".join(parts), ImpactConfidence.MEDIUM

    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_string_part(node.left)
        right = _extract_string_part(node.right)
        if left is None or right is None:
            return None
        return f"{left}{right}", ImpactConfidence.MEDIUM

    return None


def _extract_string_part(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return ""
    if isinstance(node, ast.JoinedStr):
        extracted = _extract_url_like_value(node)
        return extracted[0] if extracted is not None else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        extracted = _extract_url_like_value(node)
        return extracted[0] if extracted is not None else None
    return None


def _scan_text(file_path: Path, text: str) -> list[HttpCall]:
    calls: list[HttpCall] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        lowered = line.lower()
        for method in HttpMethod:
            if f".{method.value}(" in lowered:
                calls.append(
                    HttpCall(
                        file_path=file_path,
                        line=line_number,
                        method=method,
                        url=line.strip(),
                        confidence=ImpactConfidence.LOW,
                        matched_text=line.strip(),
                    )
                )
    return calls


def _path_matches(openapi_path: str, candidate_url: str) -> bool:
    candidate_path = _candidate_path(candidate_url)
    if openapi_path in candidate_path:
        return True

    pattern = re.escape(openapi_path)
    pattern = re.sub(r"\\\{[^/]+\\\}", r"[^/]+", pattern)
    return re.search(rf"(^|/){pattern.lstrip('/')}(?:$|[/?#])", candidate_path) is not None


def _candidate_path(candidate_url: str) -> str:
    parsed = urlparse(candidate_url)
    if parsed.scheme and parsed.netloc:
        return parsed.path
    return candidate_url
