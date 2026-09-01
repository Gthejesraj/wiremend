# WireMend

Repair API integrations from contracts and runtime evidence.

WireMend is an open-source developer tool for API breakage repair. It detects
third-party API changes, maps affected Python call sites, proposes conservative
patches, validates them in temporary workspaces, and can prepare reviewable
GitHub pull requests.

Most API migration tools start from a changed specification. WireMend can also
start from the failure itself.

```text
API contract diff  ----+
                       +--> source impact --> patch --> validation --> PR
Runtime failure   -----+
```

## Why WireMend

External APIs do not always break cleanly through a changelog or OpenAPI diff.
Sometimes production behavior changes first: the contract looks unchanged, but
your application starts getting 400s.

WireMend helps answer the questions developers ask in that moment:

- What changed?
- Where is my code affected?
- Is there a narrow safe patch?
- Did the observed failure actually go away?
- Can this become a reviewable PR?

## One-Command Demo

Run the polished local demo:

```bash
./scripts/demo.sh --recording
```

Fast mode for verification:

```bash
./scripts/demo.sh --fast
```

The demo uses only localhost. It makes no OpenAI, GitHub, external API, or LLM
calls and requires no credentials.

Demo proof:

```text
OpenAPI hash before: 7f6b04f3
OpenAPI hash after:  7f6b04f3

CONTRACT CHANGED: NO

Before provider behavior change:
HTTP 200

After provider behavior change:
HTTP 400

WireMend diagnosis:
CONTRACT_MISMATCH

Source:
examples/runtime_demo/client_app.py:26

Patch:
- temperature=0.3

Replay:
400 -> 200

Observed failure reproduced and removed:
YES
```

Voiceover notes for a screen recording are in
[`docs/yc-demo-voiceover.md`](docs/yc-demo-voiceover.md).

## Install

WireMend requires Python 3.12 or newer.

```bash
git clone https://github.com/Gthejesraj/wiremend.git
cd wiremend
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Optional OpenAI provider support:

```bash
python -m pip install -e '.[openai]'
```

## Quick Start

Scan an application against two OpenAPI specs:

```bash
wiremend scan \
  --old-spec examples/stripe_old.yaml \
  --new-spec examples/stripe_new.yaml \
  --repo examples/sample_app
```

Plan deterministic migrations without editing the repo:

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

Inspect captured runtime evidence:

```bash
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

Plan a runtime migration:

```bash
wiremend runtime migrate \
  --events .wiremend/runtime/events.jsonl \
  --repo .
```

Replay a sanitized cassette against localhost or explicitly allowlisted hosts:

```bash
wiremend runtime replay --cassette .wiremend/runtime/cassette.json
```

## What It Does

- Loads and normalizes OpenAPI 3.x YAML/JSON specs.
- Diffs endpoints, methods, parameters, request bodies, response schemas, and
  local `$ref` references.
- Scans Python repositories for likely affected HTTP calls.
- Produces console and JSON reports with CI-friendly exit codes.
- Plans deterministic migrations for narrow, high-confidence cases.
- Uses an optional agent fallback only for unresolved migrations.
- Validates proposed edits in temporary workspaces before application.
- Publishes reviewable GitHub PRs only when explicitly requested.
- Watches configured HTTPS OpenAPI URLs from local runs or CI.
- Captures opt-in runtime HTTP evidence from `requests` and synchronous
  `httpx`.
- Redacts credentials and secret-like runtime fields before persistence.
- Imports OpenTelemetry HTTP client spans into the runtime evidence pipeline.
- Replays sanitized cassettes with localhost defaults and explicit remote
  allowlisting.

## Safety Model

WireMend is intentionally conservative:

- No raw runtime capture mode.
- Runtime capture is opt-in.
- Credentials are redacted before persistence.
- Authorization, Cookie, and API-key headers are removed.
- Replay does not reuse captured credentials.
- Remote replay requires explicit host allowlisting.
- Agent-generated edits require validation and explicit approval before
  application.
- GitHub PR creation requires `--pr`; WireMend never publishes silently.
- WireMend never auto-merges, auto-deploys, or runs production replay.

## Runtime-Grounded Repair

WireMend can capture a failing HTTP interaction and turn it into migration
evidence:

```python
from pathlib import Path

from wiremend.runtime import capture_http

with capture_http(
    output=Path(".wiremend/runtime/events.jsonl"),
    repository_root=Path("."),
):
    run_application()
```

The first deterministic runtime autofix is intentionally narrow: if a 400
response explicitly names an unsupported parameter and the mapped Python call
has that exact keyword argument, WireMend may remove only that keyword.

Vague errors remain review-only.

## OpenTelemetry Ingestion

WireMend can import existing OpenTelemetry HTTP client spans and normalize them
into the same `RuntimeEvidence` pipeline used by native capture.

```bash
wiremend runtime import-otel \
  --input examples/otel_demo/traces.json \
  --output .wiremend/runtime/events.jsonl
```

Inspect without writing events:

```bash
wiremend runtime inspect --otel examples/otel_demo/traces.json
```

OTel traces often do not contain complete request bodies, so replay may be
unavailable from trace evidence. WireMend reports that explicitly instead of
fabricating request data.

## GitHub PR Publishing

WireMend can publish validated migrations as pull requests when `--pr` is
supplied.

Requirements:

- Git repository rooted at `--repo`
- GitHub `origin` remote
- clean working tree
- passing temporary validation through `--test --test-command`
- `GITHUB_TOKEN` for real GitHub publication
- `--approve-agent` for any agent-generated migration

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

WireMend stages only files it intentionally modified. It never runs
`git add .` or `git add -A`.

## Remote OpenAPI Watch

Initialize a checked-in watch config:

```bash
wiremend init --github-actions
```

Run a watch:

```bash
wiremend watch --config wiremend.yaml
```

Preview without writing snapshots, branches, commits, or PRs:

```bash
wiremend watch --config wiremend.yaml --dry-run
```

Remote fetch safety:

- Only HTTPS spec URLs are accepted.
- Localhost, loopback, private, link-local, multicast, reserved, and
  unspecified IP targets are rejected.
- Redirects are bounded and each redirect target is revalidated.
- Fetches are size-limited and timeout-bounded.

## CLI Reference

Exit codes:

- `0`: no change, compatible change, validated migration, PR created, or
  duplicate already reported
- `1`: breaking changes, review required, validation failed, or publication
  conflict
- `2`: execution or input error

Common commands:

```bash
wiremend scan --old-spec OLD.yaml --new-spec NEW.yaml --repo .
wiremend migrate --old-spec OLD.yaml --new-spec NEW.yaml --repo .
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
wiremend runtime migrate --events .wiremend/runtime/events.jsonl --repo .
wiremend runtime import-otel --input traces.json --output .wiremend/runtime/events.jsonl
wiremend watch --config wiremend.yaml
wiremend retry-pr --api payments --fingerprint d41a31fe
```

## Architecture

- `wiremend.openapi`: OpenAPI loading, normalization, and diffing.
- `wiremend.impact`: Python impact scanning.
- `wiremend.migration`: deterministic planning, patching, and validation.
- `wiremend.runtime`: capture, redaction, classification, source mapping,
  replay, OTel import, and runtime migration planning.
- `wiremend.agent`: optional provider-backed fallback for unresolved
  migrations.
- `wiremend.git` and `wiremend.github`: branch, commit, push, PR creation, and
  remote PR recovery.
- `wiremend.monitoring`: watch configuration, snapshots, fingerprinting, and
  scheduled orchestration.
- `wiremend.reporting`: console and JSON rendering.
- `wiremend.cli`: command-line interface and exit-code behavior.

## Deterministic Migration Rules

- Add a required request property when the OpenAPI schema provides a default.
- Add a required request property when the schema has exactly one enum value.
- Report `NEEDS_REVIEW` when no deterministic value exists.
- Report `ALREADY_COMPATIBLE` when the payload already supplies a newly
  required property.
- Remove a removed request property from direct dictionary payloads.
- Remove an unsupported runtime keyword only when the provider error explicitly
  names that keyword.
- Report `UNSUPPORTED` for complex runtime payload construction.

Agent fallback adds:

- `AGENT_VALIDATED`: exact edit passed path, syntax, and optional test
  validation.
- `AGENT_REJECTED`: proposed edit failed validation or tests.
- `NEEDS_HUMAN_REVIEW`: provider declined to migrate safely.

## Known Limitations

- Python-first in v0.1.0.
- Runtime autofix rules intentionally cover a narrow set of high-confidence
  cases.
- Python impact scanning is conservative and does not perform full data-flow
  analysis.
- Remote HTTP `$ref`, `oneOf`, `anyOf`, and `allOf` are not fully supported.
- Runtime capture targets `requests`, synchronous `httpx`, and best-effort
  `httpx.AsyncClient`.
- Runtime replay proves the observed failure was reproduced and removed, not
  complete semantic correctness.
- WireMend is not a hosted collector, production observability backend, full PII
  detector, auto-merge system, or deployment tool.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'

pytest
ruff check .
mypy
```

Run the launch demo:

```bash
./scripts/demo.sh --fast
./scripts/demo.sh --recording
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for contribution rules and testing
expectations.

See [`SECURITY.md`](SECURITY.md) for responsible reporting and sensitive runtime
evidence guidelines.

## Contributing

Bug reports, focused feature requests, and sanitized runtime compatibility
reports are welcome through the GitHub issue templates.

Please do not include credentials, tokens, raw runtime payloads, or private API
data.

## License

WireMend is released under the MIT License.
