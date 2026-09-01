# WireMend Roadmap

WireMend is starting with a narrow, working wedge: repair Python API
integrations from OpenAPI contract changes and sanitized runtime evidence.

The long-term goal is a self-maintaining API repair layer: when an external API
changes behavior, WireMend should help identify affected call sites, propose a
small fix, validate it, and prepare a reviewable pull request.

## Current Focus

- Python-first impact scanning and source mapping.
- OpenAPI 3.x compatibility analysis.
- Deterministic migrations for high-confidence request payload changes.
- Runtime capture for `requests` and `httpx`.
- Runtime evidence classification, clustering, and replay.
- Temporary workspace validation before applying edits.
- Explicit GitHub PR publishing.

## Near-Term

- More runtime repair rules for common provider errors.
- Better provider examples for real-world API drift.
- Richer OpenTelemetry import coverage and provenance.
- GitHub Action examples for scheduled OpenAPI watching.
- More focused test fixtures for popular API client patterns.

## Later

- Provider-specific adapters for high-volume APIs.
- Changelog and documentation ingestion.
- More languages beyond Python.
- Hosted provider feeds or team workflows.
- Review workflows for multi-file migrations.

## Contribution Areas

Good first contributions:

- Add sanitized examples of API compatibility failures.
- Add regression tests for provider error message patterns.
- Improve docs for real-world integration setup.
- Extend Python source scanning for common HTTP wrapper patterns.

Larger contributions:

- Add a new deterministic migration rule.
- Improve OpenTelemetry span normalization.
- Add support for another language ecosystem.
- Build a provider adapter with safe, reproducible fixtures.

## Non-Goals

- No auto-merge.
- No silent production replay.
- No raw credential persistence.
- No broad AI rewrite without validation.
- No claim that replay proves full semantic correctness.
