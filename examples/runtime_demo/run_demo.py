from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from wiremend.migration.workspace import validate_proposals_in_workspace
from wiremend.monitoring.fingerprint import canonical_spec_hash
from wiremend.runtime.cassette import cassette_from_evidence, cassette_without_parameter
from wiremend.runtime.classifier import classify_evidence
from wiremend.runtime.comparison import compare_behavior
from wiremend.runtime.planner import plan_runtime_migration
from wiremend.runtime.recorder import load_events
from wiremend.runtime.replay import replay_cassette

ROOT = Path(__file__).resolve().parents[2]
DEMO = Path(__file__).resolve().parent


def main() -> None:
    workspace = Path(".wiremend/runtime/demo_workspace").resolve()
    if workspace.exists():
        shutil.rmtree(workspace)
    shutil.copytree(
        ROOT,
        workspace,
        ignore=shutil.ignore_patterns(".venv", ".git", ".wiremend", "__pycache__"),
    )
    demo = workspace / "examples" / "runtime_demo"
    events = demo / ".wiremend" / "runtime" / "events.jsonl"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    spec_hash_before = canonical_spec_hash((demo / "openapi.json").read_text(encoding="utf-8"))

    old_status = _run_client(demo, base_url, events, port, mode="old")
    spec_hash_after = canonical_spec_hash((demo / "openapi.json").read_text(encoding="utf-8"))
    new_status = _run_client(demo, base_url, events, port, mode="new")

    loaded = load_events(events)
    failure = next(event for event in loaded if event.response.status_code == 400)
    candidate = classify_evidence(failure)
    if candidate is None:
        raise RuntimeError("demo did not produce a runtime drift candidate")
    migration = plan_runtime_migration(workspace, candidate, failure)
    cassette = cassette_from_evidence(failure)
    before = _with_server(port, "new", lambda: replay_cassette(cassette))
    patched = cassette_without_parameter(cassette, candidate.suggested_parameter or "")
    after = _with_server(port, "new", lambda: replay_cassette(patched))
    comparison = compare_behavior(
        before,
        after,
        expected_error_contains="temperature is not supported",
    )

    validation = validate_proposals_in_workspace(workspace, migration.migration.migrations)
    original_source = (
        workspace / candidate.source_location.file_path
        if candidate.source_location is not None
        else None
    )

    result = {
        "openapi_hash_before": spec_hash_before[:8],
        "openapi_hash_after": spec_hash_after[:8],
        "contract_changed": spec_hash_before != spec_hash_after,
        "old_server_result": old_status,
        "new_server_result": new_status,
        "classification": candidate.classification.value,
        "source": (
            f"{candidate.source_location.file_path}:{candidate.source_location.line}"
            if candidate.source_location
            else None
        ),
        "generated_diff": migration.migration.migrations[0].patch,
        "before_replay": before.status_code,
        "after_replay": after.status_code,
        "observed_failure_removed": comparison.behavior_improved,
        "comparison": comparison.explanation,
        "temporary_validation_passed": validation.passed,
        "original_workspace_unchanged": (
            original_source is not None
            and "temperature=0.3" in original_source.read_text(encoding="utf-8")
        ),
    }
    print(json.dumps(result, indent=2, sort_keys=True))


def _run_client(demo: Path, base_url: str, events: Path, port: int, *, mode: str) -> int:
    def run() -> int:
        completed = subprocess.run(
            [
                sys.executable,
                str(demo / "client_app.py"),
                "--base-url",
                base_url,
                "--capture",
                "--events",
                str(events),
            ],
            cwd=demo,
            capture_output=True,
            text=True,
            check=True,
        )
        return int(completed.stdout.strip().split()[-1])

    return _with_server(port, mode, run)


def _with_server[T](port: int, mode: str, callback: Callable[[], T]) -> T:
    process = subprocess.Popen(
        [sys.executable, str(DEMO / "server.py"), "--mode", mode, "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_server(process)
        return callback()
    finally:
        process.terminate()
        process.wait(timeout=5)


def _wait_for_server(process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise RuntimeError(f"server exited early\n{stdout}\n{stderr}")
        line = process.stdout.readline() if process.stdout is not None else ""
        if "runtime demo server" in line:
            return
    raise RuntimeError("server did not start")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


if __name__ == "__main__":
    main()
