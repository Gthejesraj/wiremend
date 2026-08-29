# WireMend

Repair API integrations from contracts and runtime evidence.

WireMend detects third-party API breakages, traces them to affected source code,
generates conservative migrations, validates them through tests and replay, and
prepares reviewable GitHub pull requests.

Most API migration tooling starts from a changed specification or changelog. WireMend can also start from the failure itself.

Flagship runtime proof:

```text
OpenAPI hash before: 7f6b04f3
OpenAPI hash after:  7f6b04f3

Contract changed: NO

Application before provider behavior change:
200

Application after provider behavior change:
400

WireMend:
CONTRACT_MISMATCH

Source:
examples/runtime_demo/client_app.py:26

Patch:
- temperature=0.3

Replay:
400 -> 200

Observed failure removed:
YES
```

```text
                  WireMend

          +-----------+-----------+
          |                       |
 Contract change          Runtime failure
          |                       |
          +-----------+-----------+
                      |
              Impact analysis
                      |
             Migration planner
                /          \
       deterministic        AI
                \          /
                      |
             Safety validation
                      |
          Temporary workspace
                      |
              Tests + Replay
                      |
                GitHub PR
```

Contract-driven:

```text
API specification changed -> migration
```

Runtime-driven:

```text
real integration failed -> migration
```

The long-term vision is:

```text
Remote API Contract
        |
Compatibility Diff
        |
Impact Analysis
        |
Deterministic Planner
        |
Optional Agent Fallback
        |
Safety Validation
        |
Temporary Workspace
        |
Tests
        |
GitHub PR
```

WireMend is currently focused on:

```text
API diff + impact analysis + runtime capture + conservative migration planning + remote watch + idempotent PR publishing
```

WireMend does not perform hosted monitoring, automatic merging, or fully autonomous API maintenance. Remote watch runs locally or in your own CI.

## Why It Exists

External APIs change. Sometimes the contract changes first. Sometimes production behavior changes while the OpenAPI document stays exactly the same.

WireMend is built around that second case as much as the first: it can repair API integrations from the failure itself, using sanitized runtime evidence to locate the source call, generate a narrow migration, and replay the observed failure before claiming improvement.

## Current Capabilities

- Load OpenAPI 3.x specs from YAML or JSON.
- Normalize paths, HTTP methods, parameters, request bodies, responses, schemas, required fields, and local `$ref` references.
- Diff old and new specs for endpoint, method, parameter, request schema, and response schema changes.
- Classify changes as breaking, non-breaking, or warning.
- Scan local Python repositories for likely impacted HTTP calls.
- Produce readable console output or stable JSON.
- Return CI-friendly exit codes.
- Plan a small set of deterministic local Python migrations.
- Dry-run migration proposals by default.
- Apply only safe autofixes when explicitly requested.
- Validate safe migrations in a temporary workspace with an explicit test command.
- Publish validated migrations as reviewable GitHub pull requests when `--pr` is explicitly supplied.
- Watch configured HTTPS OpenAPI URLs and store canonical snapshots in the repository.
- Open snapshot-updating migration PRs for supported breaking changes from `wiremend watch`.
- Capture opt-in runtime HTTP evidence from `requests` and synchronous `httpx`.
- Redact secrets, classify runtime failures, cluster repeated failures, and build safe replay cassettes.
- Propose a runtime evidence autofix for explicit unsupported keyword-parameter failures.

## V2 Deterministic Migration Workflow

```text
API Change
    |
Compatibility Diff
    |
Repository Impact
    |
Migration Planner
    |
Safety Classification
    |
Proposed Patch
    |
Temporary Validation
    |
Apply
```

WireMend currently performs only limited deterministic migrations. It does not claim general automatic API migration. When WireMend cannot derive a value from the OpenAPI specification or cannot safely preserve source structure, it reports that human review is required.

## Deterministic vs Agent Migrations

WireMend always attempts deterministic migration first. AI is optional and is used only for unresolved migrations.

```text
OpenAPI Diff
     |
Impact Analysis
     |
Deterministic Planner
     |
 unresolved only
     |
Agent Planner
     |
Safety Validator
     |
Temporary Workspace
     |
Syntax + Tests
     |
Human Approval
```

Agent-generated changes are proposed, validated, reviewable, and explicitly approved. They are never silently applied.

## Pull Request Publishing

WireMend never publishes a pull request unless `--pr` is supplied. PR publication requires:

- a Git repository rooted at `--repo`
- a GitHub `origin` remote
- a clean working tree
- passing temporary validation through `--test --test-command`
- `GITHUB_TOKEN` for real GitHub publication
- `--approve-agent` for any agent-generated migration

WireMend never runs `git add .` or `git add -A`. It stages only files that WireMend intentionally modified.

If `--pr-dry-run` is supplied, WireMend shows the planned branch, commit, PR title/body, and file list without creating a branch, committing, pushing, or calling GitHub.

Before publishing, WireMend queries GitHub for the deterministic branch derived from the migration fingerprint. Remote GitHub state is treated as authoritative, which keeps scheduled CI runs idempotent even from fresh checkouts:

- an open matching PR returns `already_reported`
- a pushed WireMend branch with no PR is recovered with `pr_recovered`
- a closed matching PR returns `previous_report_closed` and is not recreated
- a merged matching PR returns `previous_report_merged` and is not duplicated
- multiple matching PRs return `publication_conflict`
- unknown GitHub state returns `remote_state_unknown` and blocks publication

Generated PR bodies include a small metadata marker such as:

```html
<!-- wiremend
api=payments
fingerprint=d41a31fe
trigger=contract
-->
```

The marker contains no credentials, prompts, raw runtime payloads, or tokens.

Recover a PR when a WireMend branch was pushed but PR creation failed:

```bash
wiremend retry-pr --api payments --fingerprint d41a31fe
```

Runtime equivalent:

```bash
wiremend retry-pr --runtime-provider demo-api --fingerprint 8e34a921
```

Preview recovery without mutation:

```bash
wiremend retry-pr --api payments --fingerprint d41a31fe --dry-run
```

## Remote OpenAPI Watch

WireMend can monitor remote OpenAPI specs through a checked-in `wiremend.yaml` file:

```bash
wiremend init --github-actions
```

This creates:

- `wiremend.yaml`
- `.wiremend/specs/`
- `.github/workflows/wiremend-watch.yml` when `--github-actions` is supplied

Example config:

```yaml
version: 1

apis:
  payments:
    spec_url: https://api.example.com/openapi.json
    snapshot: .wiremend/specs/payments.json
    test_command: pytest -q

    agent:
      enabled: false

    pull_request:
      enabled: true
      draft: true
```

Run a watch:

```bash
wiremend watch --config wiremend.yaml
```

Run one configured API:

```bash
wiremend watch --config wiremend.yaml --api payments
```

Preview without writing snapshots, branches, commits, or PRs:

```bash
wiremend watch --config wiremend.yaml --dry-run
```

JSON output:

```bash
wiremend watch --config wiremend.yaml --format json
```

Watch behavior:

- First run creates a canonical snapshot under `.wiremend/specs/`.
- No-change runs compare canonical SHA-256 hashes and make no edits.
- Non-breaking changes update the local snapshot when not in dry-run mode.
- Breaking changes run impact scanning and migration planning.
- If `pull_request.enabled` is true and validation passes, WireMend creates a branch named `wiremend/<api>-<fingerprint>`.
- Before planning in scheduled PR mode, WireMend checks GitHub for matching remote PRs and remote branches.
- The migration PR includes both source edits and the updated snapshot, so merging the PR advances the baseline.
- If the same fingerprint was already reported remotely, WireMend reports `already_reported` instead of creating duplicate work.

Remote fetch safety:

- Only HTTPS spec URLs are accepted.
- Localhost, loopback, private, link-local, multicast, reserved, and unspecified IP targets are rejected.
- Redirects are followed only up to a small limit and each redirect target is revalidated.
- Fetches are size-limited and timeout-bounded.

Snapshot format is canonical pretty JSON. The hash ignores YAML/JSON formatting and object key ordering, so cosmetic spec formatting changes do not create noise.

## Runtime-Grounded Repair

When an external API changes behavior without updating its OpenAPI contract, WireMend can capture sanitized runtime evidence, map the failure back to source, propose a conservative migration, replay the failing interaction, and validate that the observed failure is removed.

Instrumentation is explicit:

```python
from wiremend.runtime import capture_http

with capture_http(
    output=".wiremend/runtime/events.jsonl",
    repository_root=".",
):
    run_application()
```

Capture modes:

- `structure`: stores shapes and types, not arbitrary request values.
- `sanitized`: stores safe values after recursive redaction.

WireMend never offers a raw/unredacted capture mode. Runtime events are append-only JSON Lines at `.wiremend/runtime/events.jsonl`.

Runtime security properties:

- Runtime capture is opt-in.
- Structure mode is the default.
- Credentials are redacted before persistence.
- Authorization, Cookie, and API-key headers are removed.
- Nested secret-like JSON fields are redacted.
- Binary bodies are not stored raw.
- Replay does not reuse captured credentials.
- Replay defaults to localhost.
- Remote replay requires explicit allowlisting.
- Agent context receives sanitized evidence only.

Inspect captured evidence:

```bash
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

Inspect an OpenTelemetry file without persisting events:

```bash
wiremend runtime inspect --otel examples/otel_demo/traces.json
```

Replay a safe cassette only against local or explicitly allowlisted hosts:

```bash
wiremend runtime replay --cassette .wiremend/runtime/cassette.json
```

Plan a runtime migration:

```bash
wiremend runtime migrate \
  --events .wiremend/runtime/events.jsonl \
  --repo .
```

## OpenTelemetry Ingestion

WireMend does not require applications to use its native HTTP capture. Existing
OpenTelemetry HTTP client spans can be imported and normalized into the same
runtime evidence pipeline.

```text
Native capture --------+
                       |
OpenTelemetry spans ---+--> RuntimeEvidence
                       |
Future evidence sources+
                             |
                       classification
                             |
                       source mapping
                             |
                       migration
                             |
                       tests / replay
                             |
                          PR
```

Import an offline OTLP JSON file:

```bash
wiremend runtime import-otel \
  --input examples/otel_demo/traces.json \
  --output .wiremend/runtime/events.jsonl
```

Inspect an OTel file without writing events:

```bash
wiremend runtime inspect --otel examples/otel_demo/traces.json
```

Example output:

```text
WireMend OpenTelemetry Import

Spans read: 12
HTTP client spans: 12
Imported evidence: 12
Runtime failures: 8

Runtime drift candidate:

POST /v1/messages
HTTP 400

Classification:
CONTRACT_MISMATCH

Historical successes:
4

Source:
examples/runtime_demo/client_app.py:26
```

OTel traces often do not contain complete request bodies. WireMend can still
diagnose and plan a migration when the error and source evidence are sufficient,
but replay may be unavailable from trace evidence. WireMend reports that
capability explicitly instead of fabricating request data.

The first deterministic runtime rule is intentionally narrow: if a 400 response explicitly names an unsupported parameter and the mapped Python call has that exact keyword argument, WireMend may propose removing only that keyword. Vague errors remain `NEEDS_REVIEW`.

Replay results use precise language. `Observed failure reproduced and removed.` means the local replay changed from the captured failure to a 2xx response with the observed error gone; it does not prove complete semantic correctness.

Limitations:

- Python-first runtime instrumentation.
- Narrow deterministic runtime autofix rules.
- No hosted collector.
- No production-wide observability backend.
- No automatic production replay.
- No auto-merge.
- Runtime replay proves removal of the observed failure, not full semantic correctness.

## Installation

WireMend requires Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## CLI Usage

```bash
wiremend scan \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/sample_app
```

JSON output:

```bash
wiremend scan \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/sample_app \
  --format json
```

Plan migrations without modifying the repository:

```bash
wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new_default.yaml \
  --repo examples/sample_app
```

Validate safe migrations in a temporary workspace:

```bash
wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new_default.yaml \
  --repo examples/sample_app \
  --test \
  --test-command "python -m pytest -q"
```

Apply safe migrations to the original repository:

```bash
wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new_default.yaml \
  --repo examples/sample_app \
  --apply
```

Use the optional agent planner for unresolved migrations:

```bash
OPENAI_API_KEY=... wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/agent_app \
  --agent \
  --provider openai \
  --model gpt-5.1
```

Validate agent proposals in a temporary workspace:

```bash
OPENAI_API_KEY=... wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/agent_app \
  --agent \
  --test \
  --test-command "python -m pytest -q"
```

Apply a validated agent proposal only with explicit approval:

```bash
OPENAI_API_KEY=... wiremend migrate \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/agent_app \
  --agent \
  --test \
  --test-command "python -m pytest -q" \
  --apply \
  --approve-agent
```

Publish a validated deterministic migration as a GitHub pull request:

```bash
GITHUB_TOKEN=... wiremend migrate \
  --old-spec stripe-v1.yaml \
  --new-spec stripe-v2.yaml \
  --repo . \
  --test \
  --test-command "pytest -q" \
  --pr
```

Publish an agent-assisted migration as a draft pull request:

```bash
OPENAI_API_KEY=... GITHUB_TOKEN=... wiremend migrate \
  --old-spec stripe-v1.yaml \
  --new-spec stripe-v2.yaml \
  --repo . \
  --agent \
  --test \
  --test-command "pytest -q" \
  --approve-agent \
  --pr \
  --draft-pr
```

Preview PR publication without creating a branch, commit, push, or network call:

```bash
wiremend migrate \
  --old-spec stripe-v1.yaml \
  --new-spec stripe-v2.yaml \
  --repo . \
  --test \
  --test-command "pytest -q" \
  --pr \
  --pr-dry-run
```

Agent controls:

- `--agent`: enable optional agent fallback for unresolved migrations
- `--provider`: choose the agent provider
- `--model`: choose the provider model
- `--max-agent-migrations`: cap model calls, default `5`
- `--approve-agent`: allow validated agent edits to be applied with `--apply`

PR controls:

- `--pr`: publish validated migrations to a GitHub pull request
- `--pr-dry-run`: preview branch, commit, PR title/body, and files with no mutation
- `--draft-pr`: create a draft pull request
- `--branch`: override the generated branch name
- `--pr-title`: override the generated pull request title

Exit codes:

For `scan`:

- `0`: no breaking changes
- `1`: breaking changes detected
- `2`: execution or input error

For `migrate`:

- `0`: all detected migrations are compatible or safely handled
- `1`: migrations require human review, are unsupported, or validation failed
- `2`: execution or input error

For `watch`:

- `0`: baseline created, no change, non-breaking change, migration proposed, PR created, PR recovered, or duplicate already reported
- `1`: fetched API changes require review, validation failed, remote publication conflicted, remote state was unknown, or a previous report was closed/merged
- `2`: execution or input error

For `runtime migrate`:

- `0`: runtime migration was safely planned and validated
- `1`: evidence requires review or validation failed
- `2`: execution or input error

## Example Output

```text
WireMend
API compatibility scan

Scanned Python files: 2
Breaking changes: 2
Non-breaking changes: 0
Warnings: 0

1. POST /v1/payments
   BREAKING
   Request property requirement changed: currency False -> True
   Location: currency
   Previous: False
   New: True

   Impacted locations:
   - src/payments.py:12   MEDIUM
   - tests/test_payments.py:7   HIGH
```

## Architecture

- `wiremend.openapi.loader`: reads YAML/JSON specs and validates basic OpenAPI 3.x structure.
- `wiremend.openapi.normalizer`: converts supported OpenAPI structures into typed internal models.
- `wiremend.openapi.diff`: compares normalized specs and emits deterministic change objects.
- `wiremend.impact.python_scanner`: scans Python AST for likely HTTP calls.
- `wiremend.impact.scanner`: attaches impact locations to API changes.
- `wiremend.migration.python_analyzer`: analyzes matched Python HTTP call sites.
- `wiremend.migration.planner`: classifies deterministic migration proposals.
- `wiremend.migration.patcher`: creates unified diffs and applies source edits.
- `wiremend.migration.workspace`: creates temporary validation workspaces and runs tests.
- `wiremend.agent.context`: retrieves focused, secret-aware source context.
- `wiremend.agent.planner`: calls a provider only for unresolved migrations.
- `wiremend.agent.validator`: validates exact edits in a temporary workspace.
- `wiremend.agent.providers`: isolates optional provider transports.
- `wiremend.git`: validates Git state, creates branches, stages owned files, commits, and pushes.
- `wiremend.github`: authenticates with `GITHUB_TOKEN`, checks remote PR/branch state, creates GitHub pull requests, and recovers missing PRs.
- `wiremend.monitoring.config`: loads strict `wiremend.yaml` watch configuration.
- `wiremend.monitoring.fetcher`: fetches HTTPS OpenAPI specs with SSRF-oriented URL checks.
- `wiremend.monitoring.fingerprint`: computes canonical spec hashes and change fingerprints.
- `wiremend.monitoring.snapshot`: reads and writes canonical checked-in snapshots.
- `wiremend.monitoring.watcher`: orchestrates fetch, diff, remote publication idempotency, migration planning, and PR publication.
- `wiremend.runtime.capture`: explicitly instruments `requests` and `httpx` inside a context manager.
- `wiremend.runtime.redaction`: redacts credentials and applies structure/sanitized capture modes.
- `wiremend.runtime.recorder`: appends and loads runtime JSONL evidence.
- `wiremend.runtime.classifier`: deterministically classifies HTTP failures and drift candidates.
- `wiremend.runtime.clustering`: groups repeated failures and correlates historical successes.
- `wiremend.runtime.cassette`: creates safe replay cassettes.
- `wiremend.runtime.replay`: replays cassettes only to local or allowlisted hosts.
- `wiremend.runtime.comparison`: compares before/after replay behavior.
- `wiremend.runtime.planner`: turns explicit runtime drift evidence into existing migration proposals.
- `wiremend.reporting`: renders console and JSON reports.
- `wiremend.cli`: wires loading, diffing, impact scanning, reporting, and exit codes.

## Deterministic Migration Rules

- `SAFE_AUTOFIX`: a required request property has an OpenAPI `default`.
- `SAFE_AUTOFIX`: a required request property has exactly one enum value.
- `NEEDS_REVIEW`: a required request property has no deterministic value.
- `ALREADY_COMPATIBLE`: the payload already supplies a newly required property.
- `SAFE_AUTOFIX`: a removed request property is sent directly in a statically identified dictionary and can be removed with a minimal source edit.
- `RUNTIME_EVIDENCE_AUTOFIX`: runtime evidence explicitly names an unsupported keyword argument and WireMend can remove that exact keyword safely.
- `UNSUPPORTED`: the request payload comes from complex runtime logic.

Agent fallback adds these review states:

- `AGENT_VALIDATED`: exact edit passed path, syntax, and optional test validation.
- `AGENT_REJECTED`: the proposed edit failed validation or tests.
- `NEEDS_HUMAN_REVIEW`: the provider declined to migrate safely.

## V3 Agent Demo

If `currency` becomes required but the OpenAPI schema has no default, deterministic migration reports `NEEDS_REVIEW`. In `examples/agent_app`, the affected function already has a `currency` parameter:

```python
def create_payment(amount: int, currency: str) -> dict[str, object]:
    payload = {
        "amount": amount,
    }
```

With `--agent`, a provider can propose this exact edit:

```diff
 payload = {
     "amount": amount,
+    "currency": currency,
 }
```

WireMend validates the edit in a temporary workspace, checks Python syntax, optionally runs tests, and still leaves the original repository untouched unless `--apply --approve-agent` is supplied.

## V4 PR Demo

After a migration validates, WireMend can publish a reviewable pull request:

```text
WireMend

Migration:
AGENT VALIDATED

Validation:
Tests: PASS

Publication:
Provider: github
Status: created
Branch: wiremend/post-v1/payments-currency
Commit: 31ac92f

PR #42
https://github.com/acme/widgets/pull/42
```

## V5 Watch Demo

```text
WireMend Watch

payments
--------

Remote: https://api.example.com/openapi.json
Snapshot: .wiremend/specs/payments.json
Status: pr_created
Previous: 8bb2f6b4
Current: 62f1a9c0
Fingerprint: d41a31fe
Breaking changes: 1
Non-breaking changes: 0
Migration proposals: 1
Tests: PASS
Publication: created
Branch: wiremend/payments-d41a31fe
PR: #42
https://github.com/acme/widgets/pull/42
```

## V6 Runtime Demo

The runtime demo in `examples/runtime_demo/` keeps `openapi.json` unchanged while server behavior changes:

```text
OpenAPI hash before:
7f6b04f3

OpenAPI hash after:
7f6b04f3

Contract changed:
NO

Application before behavioral change:
HTTP 200

Application after behavioral change:
HTTP 400

WireMend:
CONTRACT_MISMATCH detected

Source:
examples/runtime_demo/client_app.py:26

Patch:
remove unsupported temperature parameter

Replay before:
400

Replay after:
200

Observed failure removed:
YES
```

Run the complete local proof:

```bash
python examples/runtime_demo/run_demo.py
```

Example PR body:

```markdown
## API Migration

WireMend detected a breaking API contract change.

### `POST /v1/payments`

Change: `Request property requirement changed: currency False -> True`

Planner:
- Deterministic

### Validation

- Tests: PASS
- Python syntax: PASS
- compileall: PASS
```

## Supported OpenAPI Features

V1 supports a focused OpenAPI 3.x subset:

- `paths`
- HTTP methods
- path-level and operation-level `parameters`
- `requestBody`
- `responses`
- object schemas
- schema `properties`
- schema `required` fields
- local `$ref` references such as `#/components/schemas/Payment`

## Known Limitations

- Remote HTTP `$ref` references are not resolved; WireMend reports a warning.
- Composed schemas such as `oneOf`, `anyOf`, and `allOf` are not fully supported.
- The Python scanner does not perform full data-flow analysis.
- WireMend is Python-first in v0.1.0.
- Impact results are likely matches, not proof that a migration is required.
- Migration patches are limited to direct dictionary payloads and local dictionary assignments.
- `dict(...)` payload rewriting is not implemented yet.
- PR publishing supports GitHub token authentication only in v0.1.0.
- WireMend can run remote watches locally or from generated GitHub Actions, but it is not a hosted monitoring service.
- Remote duplicate detection depends on GitHub API availability; unknown remote state blocks publication.
- Runtime capture currently targets `requests`, synchronous `httpx`, and best-effort `httpx.AsyncClient`.
- Runtime replay defaults to local/test hosts only and does not persist replay credentials.
- Runtime autofix currently supports one narrow unsupported-keyword removal rule.
- WireMend is not a full PII detection system.
- A successful replay proves the observed failure was reproduced and removed, not complete application correctness.
- WireMend never merges PRs or deploys code.

## Roadmap

- Broader OpenAPI schema coverage.
- More deterministic Python migration rules.
- Richer runtime replay comparison reports.
- Better source mapping for layered client wrappers.
- More complete documentation for provider-specific API drift patterns.

## Development

Local setup:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Run tests:

```bash
pytest
```

Run linting:

```bash
ruff check .
```

Run type checks:

```bash
mypy
```

See `CONTRIBUTING.md` for contributor expectations and test rules.

## Contributing

Bug reports, focused feature requests, and sanitized runtime compatibility
reports are welcome through the GitHub issue templates. Please do not include
credentials, tokens, raw runtime payloads, or private API data.

See `CONTRIBUTING.md` for local setup, testing expectations, architecture, and
security rules for contributions.

## Release Preparation

Release notes draft: `docs/release-notes-v0.1.0.md`.

Screen-recording demo script: `docs/demo-script.md`.

Recommended GitHub description:

```text
Repair API integrations from contracts and runtime evidence.
```

Recommended topics:

```text
api, openapi, developer-tools, api-migration, runtime, python, observability, code-repair, ai-agents, github-actions
```

## License

WireMend is released under the MIT License.
