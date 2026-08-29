from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from wiremend.runtime.models import RuntimeEvidence
from wiremend.runtime.recorder import load_events


class RuntimeEvidenceSource(Protocol):
    def iter_events(self) -> Iterable[RuntimeEvidence]: ...


class JsonlRuntimeEvidenceSource:
    def __init__(self, path: Path) -> None:
        self.path = path

    def iter_events(self) -> Iterable[RuntimeEvidence]:
        return load_events(self.path)
