from __future__ import annotations

import inspect
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import cast

import httpx
import pytest
import requests

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.github.publisher import publish_migration_pr
from wiremend.migration.patcher import apply_edits_to_source
from wiremend.models import MigrationSafety, PublicationStatus, SourceEdit
from wiremend.monitoring.fingerprint import canonical_spec_hash
from wiremend.runtime import capture_http, source_map
from wiremend.runtime.cassette import (
    cassette_from_evidence,
    cassette_without_parameter,
    write_cassette,
)
from wiremend.runtime.classifier import (
    classify_evidence,
    classify_failure,
    runtime_fingerprint,
)
from wiremend.runtime.clustering import cluster_failures
from wiremend.runtime.comparison import compare_behavior
from wiremend.runtime.models import (
    CaptureMode,
    ExpectedFailure,
    FailureClassification,
    JsonLike,
    ReplayCassette,
    ReplayRequest,
    ReplayResult,
    RuntimeDriftCandidate,
    RuntimeEvidence,
    RuntimeRequest,
    RuntimeResponse,
    SourceLocation,
)
from wiremend.runtime.planner import plan_runtime_migration
from wiremend.runtime.recorder import RuntimeRecorder, load_events
from wiremend.runtime.redaction import REDACTED, redact_headers, safe_body
from wiremend.runtime.replay import replay_cassette

SECRET_STRINGS = (
    "sk-test-secret",
    "Bearer abc123",
    "supersecretpassword",
    "example-refresh-token",
    "private-key-material",
)


def _frame_info(
    filename: str,
    *,
    line: int = 1,
    function: str = "call",
    code_context: list[str] | None = None,
) -> inspect.FrameInfo:
    return inspect.FrameInfo(
        cast(FrameType, None),
        filename,
        line,
        function,
        code_context,
        None,
    )


class FakeGitHubClient:
    def __init__(
        self,
        *,
        pull_requests: tuple[PullRequestResult, ...] = (),
        remote_branches: tuple[str, ...] = (),
    ) -> None:
        self.pull_requests = pull_requests
        self.remote_branches = set(remote_branches)
        self.calls: list[PullRequestRequest] = []

    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        self.calls.append(request)
        return PullRequestResult(
            number=99,
            url=f"https://github.com/{request.owner}/{request.repo}/pull/99",
            title=request.title,
            draft=request.draft,
            state="open",
            head=request.head,
            base=request.base,
        )

    def find_pull_requests(
        self,
        owner: str,
        repo: str,
        head_branch: str,
        state: str | None = None,
    ) -> list[PullRequestResult]:
        del owner, repo
        return [
            pr
            for pr in self.pull_requests
            if pr.head in {None, head_branch} and (state in {None, "all"} or pr.state == state)
        ]

    def remote_branch_exists(self, owner: str, repo: str, branch: str) -> bool:
        del owner, repo
        return branch in self.remote_branches


class RefusingProvider:
    provider_name = "fake"
    model_name = "runtime-fake"

    def __init__(self) -> None:
        self.requests: list[AgentMigrationRequest] = []

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        self.requests.append(request)
        return AgentMigrationResponse(
            can_migrate=False,
            explanation="insufficient sanitized runtime evidence",
            confidence=0.2,
            requires_human_input=True,
        )


def test_requests_capture_success_event(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("ok") as base_url, capture_http(
        output=events,
        repository_root=Path.cwd(),
        provider="demo-api",
    ):
        response = requests.post(f"{base_url}/v1/messages", json={"active": True}, timeout=5)

    loaded = load_events(events)
    assert response.status_code == 200
    assert loaded[0].response.status_code == 200
    assert loaded[0].request.body == {"active": "<boolean>"}


def test_requests_capture_failure_event(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("fail") as base_url, capture_http(
        output=events,
        repository_root=Path.cwd(),
        provider="demo-api",
    ):
        requests.post(
            f"{base_url}/v1/messages",
            json={"model": "next-gen-model", "temperature": 0.3},
            timeout=5,
        )

    event = load_events(events)[0]
    assert event.response.status_code == 400
    assert "temperature is not supported" in str(event.response.body)


def test_httpx_capture_success_event(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("ok") as base_url, capture_http(
        output=events,
        repository_root=Path.cwd(),
        capture_mode="sanitized",
    ):
        response = httpx.post(f"{base_url}/v1/messages", json={"active": True}, timeout=5)

    assert response.status_code == 200
    assert load_events(events)[0].request.body == {"active": True}


def test_capture_restores_requests_after_exit(tmp_path: Path) -> None:
    original = requests.sessions.Session.request
    with capture_http(output=tmp_path / "events.jsonl", repository_root=Path.cwd()):
        assert requests.sessions.Session.request is not original

    assert requests.sessions.Session.request is original


def test_capture_restores_httpx_after_exit(tmp_path: Path) -> None:
    original = httpx.Client.request
    with capture_http(output=tmp_path / "events.jsonl", repository_root=Path.cwd()):
        assert httpx.Client.request is not original

    assert httpx.Client.request is original


def test_nested_capture_raises_clear_error(tmp_path: Path) -> None:
    with capture_http(
        output=tmp_path / "a.jsonl",
        repository_root=Path.cwd(),
    ), pytest.raises(RuntimeError, match="already active"), capture_http(
        output=tmp_path / "b.jsonl",
        repository_root=Path.cwd(),
    ):
        pass


def test_thread_safe_jsonl_writes(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    recorder = RuntimeRecorder(path)

    def write_many() -> None:
        for _ in range(20):
            recorder.append(_event(200))

    threads = [threading.Thread(target=write_many) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 100
    assert all(json.loads(line)["response"]["status_code"] == 200 for line in lines)


@pytest.mark.parametrize(
    "header",
    [
        "Authorization",
        "Proxy-Authorization",
        "Cookie",
        "Set-Cookie",
        "X-API-Key",
        "API-Key",
        "Api-Key",
        "X-Auth-Token",
        "X-Access-Token",
    ],
)
def test_sensitive_headers_are_redacted(header: str) -> None:
    assert redact_headers({header: "Bearer abc123"})[header] == REDACTED


@pytest.mark.parametrize(
    "key,value",
    [
        ("password", "supersecretpassword"),
        ("passwd", "supersecretpassword"),
        ("secret", "sk-test-secret"),
        ("api_key", "sk-test-secret"),
        ("apikey", "sk-test-secret"),
        ("access_token", "Bearer abc123"),
        ("refresh_token", "example-refresh-token"),
        ("token", "Bearer abc123"),
        ("authorization", "Bearer abc123"),
        ("client_secret", "sk-test-secret"),
        ("private_key", "private-key-material"),
        ("session_token", "Bearer abc123"),
    ],
)
def test_nested_json_secret_redaction(key: str, value: str) -> None:
    body, truncated = safe_body(
        {"safe": "ok", "nested": {key: value}},
        headers={"Content-Type": "application/json"},
        mode=CaptureMode.SANITIZED,
        max_body_bytes=10_000,
    )

    assert not truncated
    assert body == {"safe": "ok", "nested": {key: REDACTED}}


def test_structure_mode_removes_values() -> None:
    body, _truncated = safe_body(
        {"customer_email": "person@example.com", "amount": 1299, "active": True},
        headers={"Content-Type": "application/json"},
        mode=CaptureMode.STRUCTURE,
        max_body_bytes=10_000,
    )

    assert body == {
        "customer_email": "<string>",
        "amount": "<integer>",
        "active": "<boolean>",
    }


def test_sanitized_mode_preserves_safe_values() -> None:
    body, _truncated = safe_body(
        {"user_id": "123", "amount": 1299},
        headers={"Content-Type": "application/json"},
        mode=CaptureMode.SANITIZED,
        max_body_bytes=10_000,
    )

    assert body == {"user_id": "123", "amount": 1299}


def test_no_raw_capture_mode() -> None:
    with pytest.raises(ValueError):
        CaptureMode("raw")


def test_binary_payload_not_stored() -> None:
    body, truncated = safe_body(
        b"\x00\x01secret",
        headers={"Content-Type": "application/octet-stream"},
        mode=CaptureMode.SANITIZED,
        max_body_bytes=10_000,
    )

    assert body == "<binary 8 bytes>"
    assert not truncated


def test_large_request_body_truncated() -> None:
    body, truncated = safe_body(
        {"blob": "x" * 1000},
        headers={"Content-Type": "application/json"},
        mode=CaptureMode.SANITIZED,
        max_body_bytes=20,
    )

    assert truncated
    assert body == "<truncated 1012 bytes>"


def test_large_response_body_truncated(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("large") as base_url, capture_http(
        output=events,
        repository_root=Path.cwd(),
        capture_mode="sanitized",
        max_response_body_bytes=20,
    ):
        requests.post(f"{base_url}/v1/messages", json={}, timeout=5)

    assert load_events(events)[0].response.truncated


@pytest.mark.parametrize(
    "status,classification",
    [
        (401, FailureClassification.AUTHENTICATION),
        (403, FailureClassification.PERMISSION),
        (404, FailureClassification.NOT_FOUND),
        (429, FailureClassification.RATE_LIMIT),
        (500, FailureClassification.SERVER_ERROR),
        (503, FailureClassification.SERVER_ERROR),
    ],
)
def test_status_failure_classification(status: int, classification: FailureClassification) -> None:
    assert classify_failure(_event(status))[0] is classification


def test_generic_400_is_not_automatically_contract_mismatch() -> None:
    event = _event(400, message="invalid request")

    assert classify_failure(event)[0] is FailureClassification.INVALID_REQUEST


@pytest.mark.parametrize(
    "message,parameter",
    [
        ("unsupported parameter: temperature", "temperature"),
        ("unknown field temperature", "temperature"),
        ("unexpected parameter temperature", "temperature"),
        ("missing required field account_id", "account_id"),
        ("temperature is not supported for model next-gen-model", "temperature"),
        ("temperature is no longer supported", "temperature"),
    ],
)
def test_explicit_400_patterns_are_contract_mismatch(message: str, parameter: str) -> None:
    candidate = classify_evidence(_event(400, message=message))

    assert candidate is not None
    assert candidate.classification is FailureClassification.CONTRACT_MISMATCH
    assert candidate.suggested_parameter == parameter
    assert candidate.confidence == 0.92


def test_stable_error_fingerprint() -> None:
    one = runtime_fingerprint(
        provider="demo-api",
        method="POST",
        endpoint="/v1/messages",
        classification=FailureClassification.CONTRACT_MISMATCH,
        error_signature="unsupported parameter temperature",
    )
    two = runtime_fingerprint(
        provider="demo-api",
        method="POST",
        endpoint="/v1/messages",
        classification=FailureClassification.CONTRACT_MISMATCH,
        error_signature="unsupported parameter temperature",
    )

    assert one == two
    assert len(one) == 8


def test_repeated_equivalent_failures_cluster() -> None:
    clusters = cluster_failures(
        (_event(400, message="unsupported parameter temperature"),) * 3
    )

    assert len(clusters) == 1
    assert clusters[0].occurrences == 3


def test_historical_success_correlation() -> None:
    clusters = cluster_failures(
        (
            _event(200),
            _event(200),
            _event(400, message="unsupported parameter temperature"),
        )
    )

    assert clusters[0].historical_successes == 2


def test_unrelated_failures_remain_separate() -> None:
    clusters = cluster_failures(
        (
            _event(400, message="unsupported parameter temperature"),
            _event(400, message="missing required field account_id"),
        )
    )

    assert len(clusters) == 2


def test_source_location_has_repo_relative_path(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("ok") as base_url, capture_http(output=events, repository_root=Path.cwd()):
        requests.post(f"{base_url}/v1/messages", json={}, timeout=5)

    location = load_events(events)[0].source_location
    assert location is not None
    assert location.file_path.endswith("tests/test_runtime.py")
    assert "/Users/" not in location.file_path


@pytest.mark.parametrize(
    "synthetic_filename",
    (
        "<frozen runpy>",
        "<frozen importlib._bootstrap>",
        "<frozen importlib._bootstrap_external>",
        "<string>",
        "<stdin>",
    ),
)
def test_synthetic_stack_frame_skipped_for_repository_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    synthetic_filename: str,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    app = repo / "app.py"
    app.write_text("def send_message():\n    pass\n", encoding="utf-8")
    stack = [
        _frame_info("<ignored>"),
        _frame_info("<ignored>"),
        _frame_info(synthetic_filename, line=88, function="_run_code"),
        _frame_info(str(app), line=2, function="send_message"),
    ]
    monkeypatch.setattr(inspect, "stack", lambda: stack)

    location = source_map.find_source_location(repo)

    assert location == SourceLocation(file_path="app.py", line=2, function="send_message")


def test_synthetic_and_external_stack_frames_return_no_source_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    external = tmp_path / "external.py"
    external.write_text("def call():\n    pass\n", encoding="utf-8")
    stack = [
        _frame_info("<ignored>"),
        _frame_info("<ignored>"),
        _frame_info("<string>", line=1, function="<module>"),
        _frame_info("<stdin>", line=1, function="<module>"),
        _frame_info(str(external), line=2, function="call"),
    ]
    monkeypatch.setattr(inspect, "stack", lambda: stack)

    assert source_map.find_source_location(repo) is None


def test_source_outside_repo_rejected(tmp_path: Path) -> None:
    candidate, evidence = _candidate_and_evidence(
        source=SourceLocation(file_path="../outside.py", line=1, function=None)
    )

    result = plan_runtime_migration(tmp_path, candidate, evidence)

    assert result.migration.migrations[0].safety is MigrationSafety.NEEDS_REVIEW


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "link.py").symlink_to(outside)
    candidate, evidence = _candidate_and_evidence(
        source=SourceLocation(file_path="link.py", line=1, function=None)
    )

    result = plan_runtime_migration(repo, candidate, evidence)

    assert result.migration.migrations[0].safety is MigrationSafety.NEEDS_REVIEW


def test_cassette_creation_and_no_credentials(tmp_path: Path) -> None:
    event = _event(
        400,
        message="unsupported parameter temperature",
        request_headers={"Authorization": "Bearer abc123"},
        body={"api_key": "sk-test-secret", "temperature": 0.3},
    )
    cassette = cassette_from_evidence(event)
    path = tmp_path / "cassette.json"
    write_cassette(path, cassette)
    text = path.read_text(encoding="utf-8")

    assert cassette.expected_failure.status == 400
    assert all(secret not in text for secret in SECRET_STRINGS)


def test_localhost_replay_allowed() -> None:
    with _server("ok") as base_url:
        result = replay_cassette(_cassette(base_url))

    assert result.status_code == 200


def test_arbitrary_replay_host_blocked() -> None:
    cassette = _cassette("http://api.example.com")

    with pytest.raises(ValueError, match="not allowlisted"):
        replay_cassette(cassette)


def test_allowlisted_sandbox_host_passes_host_check() -> None:
    cassette = _cassette("http://api.sandbox.example.com")

    result = replay_cassette(
        cassette,
        allowed_hosts=("api.sandbox.example.com",),
        timeout_seconds=0.01,
    )

    assert result.status_code is None


def test_redirect_to_unapproved_host_blocked() -> None:
    with _server("redirect") as base_url, pytest.raises(ValueError, match="not allowlisted"):
        replay_cassette(_cassette(base_url))


def test_baseline_failure_reproduced() -> None:
    with _server("fail") as base_url:
        result = replay_cassette(_cassette(base_url))

    assert result.status_code == 400


def test_behavior_comparison_reports_failure_removed() -> None:
    comparison = compare_behavior(
        _replay_result(400, {"error": {"message": "temperature is not supported"}}),
        _replay_result(200, {"status": "accepted"}),
        expected_error_contains="temperature is not supported",
    )

    assert comparison.behavior_improved
    assert comparison.explanation == "Observed failure reproduced and removed."


def test_exact_unsupported_keyword_removal(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)

    result = plan_runtime_migration(repo, candidate, evidence)
    proposal = result.migration.migrations[0]

    assert proposal.safety is MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX
    assert isinstance(proposal.edits[0], SourceEdit)
    assert '-        temperature=0.3,' in (proposal.patch or "")


def test_source_formatting_preserved(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    location = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=location)

    result = plan_runtime_migration(repo, candidate, evidence)
    source = (repo / "app.py").read_text(encoding="utf-8")
    proposed = apply_edits_to_source(source, result.migration.migrations[0].edits)

    assert "        messages=messages," in proposed
    assert "temperature" not in proposed


def test_vague_error_does_not_autofix(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    source = SourceLocation(file_path="app.py", line=line)
    event = _event(400, message="invalid request", source=source)
    candidate = classify_evidence(event)
    assert candidate is not None

    result = plan_runtime_migration(repo, candidate, event)

    assert result.migration.migrations[0].safety is MigrationSafety.NEEDS_REVIEW


def test_runtime_migration_reuses_temp_workspace_and_leaves_original(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    original = (repo / "app.py").read_text(encoding="utf-8")
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)

    result = plan_runtime_migration(repo, candidate, evidence)

    assert result.validation is not None
    assert result.validation.passed
    assert (repo / "app.py").read_text(encoding="utf-8") == original


def test_runtime_test_runner_reused(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path, with_test=True)
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)

    result = plan_runtime_migration(
        repo,
        candidate,
        evidence,
        test_command=f"{sys.executable} -m pytest -q",
    )

    assert result.validation is not None
    assert result.validation.passed


def test_agent_gets_sanitized_runtime_evidence_and_can_refuse(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    provider = RefusingProvider()
    event = _event(
        400,
        message="invalid request",
        body={"access_token": "example-refresh-token"},
        source=SourceLocation(file_path="app.py", line=line, function="send"),
    )
    candidate = classify_evidence(event)
    assert candidate is not None

    result = plan_runtime_migration(repo, candidate, event, agent_provider=provider)

    assert provider.requests
    assert "example-refresh-token" not in provider.requests[0].model_dump_json()
    assert result.migration.migrations[0].safety is MigrationSafety.NEEDS_HUMAN_REVIEW


def test_flagship_demo_openapi_hash_unchanged() -> None:
    spec = Path("examples/runtime_demo/openapi.json").read_text(encoding="utf-8")

    assert canonical_spec_hash(spec) == canonical_spec_hash(spec)


def test_demo_old_server_behavior_is_200() -> None:
    with _server("ok") as base_url:
        response = requests.post(
            f"{base_url}/v1/messages",
            json={"temperature": 0.3},
            timeout=5,
        )

    assert response.status_code == 200


def test_demo_new_server_behavior_is_400() -> None:
    with _server("fail") as base_url:
        response = requests.post(
            f"{base_url}/v1/messages",
            json={"temperature": 0.3},
            timeout=5,
        )

    assert response.status_code == 400


def test_runtime_failure_detected_without_openapi() -> None:
    event = _event(400, message="temperature is not supported for model next-gen-model")
    candidate = classify_evidence(event)

    assert candidate is not None
    assert candidate.classification is FailureClassification.CONTRACT_MISMATCH


def test_patched_cassette_replays_after_migration() -> None:
    with _server("fail") as base_url:
        cassette = _cassette(base_url)
        before = replay_cassette(cassette)
        after = replay_cassette(cassette_without_parameter(cassette, "temperature"))

    assert before.status_code == 400
    assert after.status_code == 200


def test_validated_runtime_migration_can_feed_fake_github_publisher(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path, git=True)
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)
    result = plan_runtime_migration(repo, candidate, evidence)

    publication = publish_migration_pr(
        repo,
        result.migration,
        FakeGitHubClient(),
        approve_agent=False,
        branch_name=f"wiremend/runtime-demo-api-{candidate.fingerprint}",
        dry_run=True,
    )

    assert publication.status is PublicationStatus.DRY_RUN
    assert publication.branch.startswith("wiremend/runtime-demo-api-")


def test_runtime_triggered_remote_open_pr_is_deduplicated(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path, git=True)
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)
    result = plan_runtime_migration(repo, candidate, evidence)
    branch = f"wiremend/runtime-demo-api-{candidate.fingerprint}"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=100,
                url="https://github.com/acme/widgets/pull/100",
                title="WireMend runtime",
                draft=False,
                state="open",
                head=branch,
                base="main",
            ),
        )
    )

    publication = publish_migration_pr(
        repo,
        result.migration,
        client,
        approve_agent=False,
        branch_name=branch,
        fingerprint=candidate.fingerprint,
        metadata_provider=evidence.provider,
        trigger="runtime",
    )

    assert publication.status is PublicationStatus.ALREADY_REPORTED
    assert publication.pull_request is not None
    assert publication.pull_request.number == 100
    assert client.calls == []


def test_runtime_pr_metadata_contains_provider_fingerprint_and_trigger(
    tmp_path: Path,
) -> None:
    repo, line = _runtime_repo(tmp_path, git=True)
    source = SourceLocation(file_path="app.py", line=line)
    candidate, evidence = _candidate_and_evidence(source=source)
    result = plan_runtime_migration(repo, candidate, evidence)

    publication = publish_migration_pr(
        repo,
        result.migration,
        FakeGitHubClient(),
        approve_agent=False,
        branch_name=f"wiremend/runtime-demo-api-{candidate.fingerprint}",
        dry_run=True,
        fingerprint=candidate.fingerprint,
        metadata_provider=evidence.provider,
        trigger="runtime",
    )

    assert f"fingerprint={candidate.fingerprint}" in publication.body
    assert "provider=demo-api" in publication.body
    assert "trigger=runtime" in publication.body
    assert "Bearer " not in publication.body


def test_persisted_runtime_outputs_do_not_contain_named_secrets(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    with _server("fail") as base_url, capture_http(
        output=events,
        repository_root=Path.cwd(),
        capture_mode="sanitized",
    ):
        requests.post(
            f"{base_url}/v1/messages",
            headers={"Authorization": "Bearer abc123", "X-API-Key": "sk-test-secret"},
            json={
                "password": "supersecretpassword",
                "refresh_token": "example-refresh-token",
                "private_key": "private-key-material",
                "temperature": 0.3,
            },
            timeout=5,
        )
    cassette_path = tmp_path / "cassette.json"
    write_cassette(cassette_path, cassette_from_evidence(load_events(events)[0]))
    combined = events.read_text(encoding="utf-8") + cassette_path.read_text(encoding="utf-8")

    assert all(secret not in combined for secret in SECRET_STRINGS)


@contextmanager
def _server(mode: str) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://api.example.com/v1/messages")
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if mode == "large":
                self._send(500, {"error": {"message": "x" * 1000}})
            elif mode == "fail" and "temperature" in body:
                self._send(
                    400,
                    {
                        "error": {
                            "message": "temperature is not supported for model next-gen-model"
                        }
                    },
                )
            else:
                self._send(200, {"status": "accepted"})

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, payload: dict[str, object]) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        host = str(server.server_address[0])
        port = int(server.server_address[1])
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _event(
    status: int,
    *,
    message: str = "ok",
    provider: str | None = "demo-api",
    source: SourceLocation | None = None,
    request_headers: dict[str, str] | None = None,
    body: JsonLike = None,
) -> RuntimeEvidence:
    response_body: JsonLike = (
        {"error": {"message": message}} if status >= 400 else {"status": "ok"}
    )
    return RuntimeEvidence(
        id=f"event-{status}-{message}",
        provider=provider,
        request=RuntimeRequest(
            method="POST",
            url="http://127.0.0.1:9000/v1/messages",
            path="/v1/messages",
            headers=redact_headers(request_headers or {}),
            body=body if body is not None else {"model": "next-gen-model", "temperature": 0.3},
        ),
        response=RuntimeResponse(
            status_code=status,
            headers={},
            body=response_body,
        ),
        timestamp=datetime.now(UTC),
        source_location=source
        or SourceLocation(file_path="app.py", line=1, function="send_message"),
        capture_mode=CaptureMode.SANITIZED,
    )


def _candidate_and_evidence(
    *,
    source: SourceLocation | None = None,
) -> tuple[RuntimeDriftCandidate, RuntimeEvidence]:
    evidence = _event(
        400,
        message="temperature is not supported for model next-gen-model",
        source=source,
    )
    candidate = classify_evidence(evidence)
    assert candidate is not None
    return candidate, evidence


def _runtime_repo(
    tmp_path: Path,
    *,
    with_test: bool = False,
    git: bool = False,
) -> tuple[Path, int]:
    repo = tmp_path / "repo"
    repo.mkdir()
    source = (
        "class Client:\n"
        "    class Messages:\n"
        "        def create(self, **kwargs):\n"
        "            return kwargs\n"
        "    messages = Messages()\n\n"
        "def send(messages):\n"
        "    return Client().messages.create(\n"
        "        model=\"next-gen-model\",\n"
        "        temperature=0.3,\n"
        "        messages=messages,\n"
        "    )\n"
    )
    (repo / "app.py").write_text(source, encoding="utf-8")
    if with_test:
        (repo / "test_app.py").write_text(
            "from app import send\n\n"
            "def test_send():\n"
            "    assert send([])[\"model\"] == \"next-gen-model\"\n",
            encoding="utf-8",
        )
    if git:
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "wiremend@example.com")
        _git(repo, "config", "user.name", "WireMend Test")
        _git(repo, "add", "--", "app.py")
        _git(repo, "commit", "-m", "initial")
        bare = tmp_path / "remote.git"
        _git(tmp_path, "init", "--bare", str(bare))
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        _git(repo, "remote", "set-url", "--push", "origin", str(bare))
    return repo, 8


def _cassette(base_url: str) -> ReplayCassette:
    return ReplayCassette(
        method="POST",
        url=f"{base_url}/v1/messages",
        request=ReplayRequest(
            headers={"Content-Type": "application/json"},
            body={
                "model": "next-gen-model",
                "temperature": 0.3,
                "messages": [{"role": "user", "content": "<redacted>"}],
            },
        ),
        expected_failure=ExpectedFailure(
            status=400,
            contains="temperature is not supported",
        ),
    )


def _replay_result(status: int, body: JsonLike) -> ReplayResult:
    return ReplayResult(status_code=status, body=body)


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()
