from __future__ import annotations

import json
import threading
from pathlib import Path

from wiremend.runtime.models import RuntimeEvidence

_WRITE_LOCK = threading.Lock()


class RuntimeRecorder:
    def __init__(self, output: Path) -> None:
        self.output = output

    def append(self, evidence: RuntimeEvidence) -> None:
        self.output.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(evidence.model_dump(mode="json"), sort_keys=True)
        with _WRITE_LOCK, self.output.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def load_events(path: Path) -> tuple[RuntimeEvidence, ...]:
    if not path.exists():
        raise ValueError(f"Runtime events file does not exist: {path}")
    events: list[RuntimeEvidence] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(RuntimeEvidence.model_validate_json(stripped))
            except ValueError as exc:
                raise ValueError(f"Invalid runtime event on line {line_number}: {exc}") from exc
    return tuple(events)


def append_new_events(path: Path, events: tuple[RuntimeEvidence, ...]) -> int:
    existing_ids = {event.id for event in load_events(path)} if path.exists() else set()
    recorder = RuntimeRecorder(path)
    imported = 0
    for event in events:
        if event.id in existing_ids:
            continue
        recorder.append(event)
        existing_ids.add(event.id)
        imported += 1
    return imported
