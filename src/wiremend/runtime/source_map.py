from __future__ import annotations

import inspect
import sysconfig
from pathlib import Path

from wiremend.agent.context import EXCLUDED_PARTS
from wiremend.runtime.models import SourceLocation

_STDLIB = Path(sysconfig.get_paths()["stdlib"]).resolve()
_SITE_PACKAGES = tuple(
    Path(path).resolve()
    for key, path in sysconfig.get_paths().items()
    if "site-packages" in path or key in {"purelib", "platlib"}
)


def find_source_location(repository_root: Path) -> SourceLocation | None:
    root = repository_root.resolve()
    candidates: list[SourceLocation] = []
    preferred: list[SourceLocation] = []

    for frame_info in inspect.stack()[2:]:
        location = _location_from_frame(root, frame_info)
        if location is None:
            continue
        candidates.append(location)
        line = (frame_info.code_context or [""])[0]
        if "requests." not in line and "httpx." not in line:
            preferred.append(location)

    if preferred:
        return preferred[0]
    return candidates[0] if candidates else None


def resolve_source_location(repository_root: Path, location: SourceLocation) -> Path:
    candidate = Path(location.file_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"Runtime source file must be repository-relative: {location.file_path}")
    if any(part in EXCLUDED_PARTS for part in candidate.parts):
        raise ValueError(f"Runtime source file is excluded: {location.file_path}")
    root = repository_root.resolve()
    unresolved = root / candidate
    if unresolved.is_symlink():
        raise ValueError(f"Runtime source file may not be a symlink: {location.file_path}")
    path = unresolved.resolve()
    if not path.is_file() or not path.is_relative_to(root):
        raise ValueError(f"Runtime source file escapes repository: {location.file_path}")
    return path


def _location_from_frame(root: Path, frame_info: inspect.FrameInfo) -> SourceLocation | None:
    if _is_synthetic_filename(frame_info.filename):
        return None
    path = Path(frame_info.filename).resolve()
    if not path.is_file():
        return None
    if _is_tooling_path(path, root):
        return None
    if not path.is_relative_to(root):
        return None
    relative = path.relative_to(root)
    if any(part in EXCLUDED_PARTS for part in relative.parts):
        return None
    return SourceLocation(
        file_path=str(relative),
        line=frame_info.lineno,
        function=frame_info.function,
    )


def _is_synthetic_filename(filename: str) -> bool:
    stripped = filename.strip()
    return stripped.startswith("<") and stripped.endswith(">")


def _is_tooling_path(path: Path, root: Path) -> bool:
    parts = set(path.parts)
    if "requests" in parts or "httpx" in parts:
        return True
    if path.is_relative_to(root / "src" / "wiremend"):
        return True
    if path.is_relative_to(_STDLIB):
        return True
    return any(path.is_relative_to(site_path) for site_path in _SITE_PACKAGES)
