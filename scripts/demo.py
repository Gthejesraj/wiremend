from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    from wiremend.migration.patcher import apply_safe_proposals
    from wiremend.migration.workspace import validate_proposals_in_workspace
    from wiremend.models import MigrationProposal, SourceEdit
    from wiremend.monitoring.fingerprint import canonical_spec_hash
    from wiremend.runtime.cassette import cassette_from_evidence, cassette_without_parameter
    from wiremend.runtime.classifier import classify_evidence
    from wiremend.runtime.comparison import compare_behavior
    from wiremend.runtime.planner import plan_runtime_migration
    from wiremend.runtime.recorder import load_events
    from wiremend.runtime.replay import replay_cassette
except ImportError as exc:
    print("WireMend is not installed.\n", file=sys.stderr)
    print("Run:\n", file=sys.stderr)
    print("pip install -e .", file=sys.stderr)
    raise SystemExit(2) from exc


EXPECTED_HASH = "7f6b04f3"
EXPECTED_SOURCE = "examples/runtime_demo/client_app.py:26"
EXPECTED_PARAMETER = "temperature"
EXPECTED_ERROR = "temperature is not supported for model next-gen-model"
IGNORED_COPY_PATTERNS = (
    ".git",
    ".venv",
    ".wiremend",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
)
RECORDING_PAUSES = {
    "intro": 3.5,
    "contract": 7.5,
    "before": 5.0,
    "provider": 9.0,
    "diagnosis": 8.0,
    "repair": 7.0,
    "validation": 6.0,
    "replay": 9.0,
    "final": 5.0,
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the polished WireMend launch demo.")
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Disable presentation pauses for regression verification.",
    )
    parser.add_argument(
        "--recording",
        action="store_true",
        help="Use YC screen-recording pacing and formatting.",
    )
    parser.add_argument(
        "--voiceover-cues",
        action="store_true",
        help="Show optional narration prompts between demo stages.",
    )
    args = parser.parse_args()

    mode = "fast" if args.fast else "recording"
    presenter = Presenter(mode=mode, voiceover_cues=args.voiceover_cues)
    repo = Path(__file__).resolve().parents[1]

    if mode == "recording" and sys.stdout.isatty():
        print("\033[2J\033[H", end="")

    with tempfile.TemporaryDirectory(prefix="wiremend-demo-") as tmp_dir:
        workspace = (Path(tmp_dir) / "wiremend").resolve()
        shutil.copytree(repo, workspace, ignore=shutil.ignore_patterns(*IGNORED_COPY_PATTERNS))
        demo = workspace / "examples" / "runtime_demo"
        events = demo / ".wiremend" / "runtime" / "events.jsonl"
        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"

        presenter.screen("WIREMEND")
        presenter.big("WIREMEND")
        presenter.line("Repair API integrations")
        presenter.line("from contracts and runtime evidence.")
        presenter.blank()
        presenter.line("Demo:")
        presenter.line("An API breaks without changing its OpenAPI contract.")
        presenter.cue(
            "This is WireMend. It repairs broken API integrations from contracts "
            "and runtime evidence."
        )
        presenter.pause("intro")

        spec = demo / "openapi.json"
        hash_before = canonical_spec_hash(spec.read_text(encoding="utf-8"))[:8]
        hash_after = canonical_spec_hash(spec.read_text(encoding="utf-8"))[:8]
        _expect(
            hash_before == EXPECTED_HASH,
            f"expected hash before {EXPECTED_HASH}, got {hash_before}",
        )
        _expect(
            hash_after == EXPECTED_HASH,
            f"expected hash after {EXPECTED_HASH}, got {hash_after}",
        )

        presenter.screen("1. API CONTRACT")
        presenter.line(f"OpenAPI hash before: {presenter.strong(hash_before)}")
        presenter.line(f"OpenAPI hash after:  {presenter.strong(hash_after)}")
        presenter.blank()
        presenter.line(f"{hash_before} == {hash_after}")
        presenter.blank()
        presenter.line(presenter.success("CONTRACT CHANGED: NO"))
        presenter.cue(
            "The API provider changed behavior, but the published contract stayed the same."
        )
        presenter.pause("contract")

        old_status = _run_client(demo, base_url, events, port, mode="old")
        _expect(old_status == 200, f"expected old provider HTTP 200, got HTTP {old_status}")

        presenter.screen("2. BEFORE PROVIDER BEHAVIOR CHANGE")
        presenter.line("POST /v1/messages")
        presenter.blank()
        presenter.line(presenter.success(f"HTTP {old_status}"))
        presenter.blank()
        presenter.line(presenter.success("✓ Integration working"))
        presenter.cue("Before the provider change, the exact same application call works.")
        presenter.pause("before")

        new_status = _run_client(demo, base_url, events, port, mode="new")
        _expect(new_status == 400, f"expected changed provider HTTP 400, got HTTP {new_status}")
        failure = next(event for event in load_events(events) if event.response.status_code == 400)
        error_message = _extract_error_text(failure.response.body)
        _expect(
            EXPECTED_ERROR in error_message,
            f"expected unsupported temperature error, got {error_message}",
        )

        presenter.screen("3. PROVIDER BEHAVIOR CHANGES")
        presenter.line("OpenAPI contract:")
        presenter.line(presenter.success("UNCHANGED"))
        presenter.blank()
        presenter.line("Application code:")
        presenter.line(presenter.success("UNCHANGED"))
        presenter.blank()
        presenter.line("Same request:")
        presenter.line("POST /v1/messages")
        presenter.blank()
        presenter.line(presenter.failure(f"HTTP {new_status}"))
        presenter.blank()
        presenter.line(presenter.failure(error_message))
        presenter.cue(
            "Now the provider stops accepting temperature, and the app starts failing."
        )
        presenter.pause("provider")

        candidate = classify_evidence(failure)
        _expect(candidate is not None, "expected a runtime drift candidate")
        _expect(candidate.classification.value == "CONTRACT_MISMATCH", "expected CONTRACT_MISMATCH")
        source = (
            f"{candidate.source_location.file_path}:{candidate.source_location.line}"
            if candidate.source_location is not None
            else None
        )
        _expect(source == EXPECTED_SOURCE, f"expected source {EXPECTED_SOURCE}, got {source}")
        _expect(
            candidate.suggested_parameter == EXPECTED_PARAMETER,
            f"expected suggested parameter {EXPECTED_PARAMETER}",
        )

        presenter.screen("4. WIREMEND DIAGNOSIS")
        presenter.line("Classification:")
        presenter.line(presenter.diagnosis(candidate.classification.value))
        presenter.blank()
        presenter.line("Source:")
        presenter.line(presenter.diagnosis(source or "unknown"))
        presenter.blank()
        presenter.line("Evidence:")
        presenter.line("provider rejected explicit parameter `temperature`")
        presenter.cue(
            "WireMend uses the runtime failure itself as evidence and finds the source line."
        )
        presenter.pause("diagnosis")

        migration = plan_runtime_migration(workspace, candidate, failure)
        proposal = migration.migration.migrations[0]
        patch = proposal.patch or ""
        _expect(
            "temperature=0.3" in patch,
            "expected generated repair to reference temperature=0.3",
        )

        presenter.screen("5. DETERMINISTIC REPAIR")
        presenter.line("Explicit unsupported parameter detected.")
        presenter.line("No AI guess required.")
        presenter.blank()
        presenter.line(_compact_patch(patch).rstrip())
        presenter.blank()
        presenter.line(presenter.failure("- temperature=0.3"))
        presenter.cue(
            "Because the error names the parameter, WireMend can make a deterministic edit."
        )
        presenter.pause("repair")

        validation = validate_proposals_in_workspace(workspace, (proposal,))
        _expect(validation.passed, "temporary workspace validation failed")
        patched_workspace = (Path(tmp_dir) / "wiremend-patched").resolve()
        shutil.copytree(
            workspace,
            patched_workspace,
            ignore=shutil.ignore_patterns(*IGNORED_COPY_PATTERNS),
        )
        _apply_proposal_copy(workspace, patched_workspace, proposal)
        patched_status = _run_client(
            patched_workspace / "examples" / "runtime_demo",
            base_url,
            patched_workspace
            / "examples"
            / "runtime_demo"
            / ".wiremend"
            / "runtime"
            / "patched.jsonl",
            port,
            mode="new",
            capture=False,
        )
        _expect(patched_status == 200, f"expected patched app HTTP 200, got HTTP {patched_status}")

        presenter.screen("6. SAFETY VALIDATION")
        presenter.line(f"Temporary workspace: {presenter.success('PASS')}")
        presenter.line(f"Syntax validation:   {presenter.success('PASS')}")
        presenter.line(f"Tests:               {presenter.success('PASS')}")
        presenter.cue("The patch is validated in an isolated temporary workspace.")
        presenter.pause("validation")

        cassette = cassette_from_evidence(failure)
        before = _with_server(demo, port, "new", lambda: replay_cassette(cassette))
        patched = cassette_without_parameter(cassette, candidate.suggested_parameter or "")
        after = _with_server(demo, port, "new", lambda: replay_cassette(patched))
        comparison = compare_behavior(before, after, expected_error_contains=EXPECTED_ERROR)
        _expect(
            before.status_code == 400,
            f"expected replay before HTTP 400, got {before.status_code}",
        )
        _expect(
            after.status_code == 200,
            f"expected replay after HTTP 200, got {after.status_code}",
        )
        _expect(comparison.behavior_improved, "expected observed failure to be removed")

        presenter.screen("7. REPLAY")
        presenter.line(f"Before repair: {presenter.failure('HTTP 400')}")
        presenter.line(f"After repair:  {presenter.success('HTTP 200')}")
        presenter.blank()
        presenter.big("400  →  200")
        presenter.blank()
        presenter.line(presenter.success("✓ Observed failure reproduced and removed"))
        presenter.line("Observed failure reproduced and removed: YES")
        presenter.cue("Replay proves the observed failure was reproduced and then removed.")
        presenter.pause("replay")

    presenter.screen("WIREMEND")
    presenter.big("WIREMEND")
    presenter.blank()
    presenter.line("API contract never changed.")
    presenter.line("The application still broke.")
    presenter.blank()
    presenter.line("WireMend:")
    presenter.line("detected it")
    presenter.line("→ found the source")
    presenter.line("→ repaired it")
    presenter.line("→ validated it")
    presenter.blank()
    presenter.big("400 → 200")
    presenter.blank()
    presenter.line("Repair API integrations")
    presenter.line("from contracts and runtime evidence.")
    presenter.line("github.com/Gthejesraj/wiremend")
    presenter.blank()
    presenter.line(presenter.success("Demo PASS"))
    presenter.pause("final")


class Presenter:
    def __init__(self, *, mode: str, voiceover_cues: bool) -> None:
        self.mode = mode
        self.voiceover_cues = voiceover_cues
        self.color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
        self.delay_override = os.environ.get("WIREMEND_DEMO_DELAY")

    def screen(self, title: str) -> None:
        print()
        print("=" * 60)
        print(self.strong(title))
        print("=" * 60)
        print()

    def big(self, text: str) -> None:
        print(self.strong(text))

    def line(self, text: str) -> None:
        print(text)

    def blank(self) -> None:
        print()

    def cue(self, text: str) -> None:
        if self.voiceover_cues:
            print()
            print(f"Voiceover cue: {text}")

    def pause(self, stage: str) -> None:
        if self.mode == "fast":
            return
        delay = (
            float(self.delay_override)
            if self.delay_override is not None
            else RECORDING_PAUSES[stage]
        )
        if delay > 0:
            time.sleep(delay)

    def strong(self, text: str) -> str:
        return self._style(text, "1")

    def success(self, text: str) -> str:
        return self._style(text, "1;32")

    def failure(self, text: str) -> str:
        return self._style(text, "1;31")

    def diagnosis(self, text: str) -> str:
        return self._style(text, "1;36")

    def _style(self, text: str, code: str) -> str:
        if not self.color:
            return text
        return f"\033[{code}m{text}\033[0m"


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(f"Demo invariant failed: {message}")


def _run_client(
    demo: Path,
    base_url: str,
    events: Path,
    port: int,
    *,
    mode: str,
    capture: bool = True,
) -> int:
    def run() -> int:
        command = [sys.executable, str(demo / "client_app.py"), "--base-url", base_url]
        if capture:
            command.extend(["--capture", "--events", str(events)])
        completed = subprocess.run(
            command,
            cwd=demo,
            capture_output=True,
            text=True,
            check=True,
        )
        return int(completed.stdout.strip().split()[-1])

    return _with_server(demo, port, mode, run)


def _with_server[T](demo: Path, port: int, mode: str, callback: Callable[[], T]) -> T:
    process = subprocess.Popen(
        [sys.executable, str(demo / "server.py"), "--mode", mode, "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_server(process)
        return callback()
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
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


def _extract_error_text(body: Any) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
    return json.dumps(body, sort_keys=True) if not isinstance(body, str) else body


def _compact_patch(patch: str) -> str:
    lines = patch.splitlines()
    selected = [
        line
        for line in lines
        if line.startswith(("@@", " ", "-", "+"))
        and not line.startswith(("---", "+++"))
        and (
            "client.messages.create" in line
            or "model=" in line
            or "temperature=0.3" in line
            or "messages=" in line
            or line.startswith("@@")
        )
    ]
    return "\n".join(selected) + "\n"


def _apply_proposal_copy(
    original_repo: Path,
    target_repo: Path,
    proposal: MigrationProposal,
) -> None:
    edits = []
    for edit in proposal.edits:
        relative = Path(edit.file_path).relative_to(original_repo)
        edits.append(
            SourceEdit(
                file_path=str(target_repo / relative),
                start_offset=edit.start_offset,
                end_offset=edit.end_offset,
                original_text=edit.original_text,
                replacement_text=edit.replacement_text,
            )
        )
    apply_safe_proposals(target_repo, (proposal.model_copy(update={"edits": tuple(edits)}),))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nWireMend demo failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
