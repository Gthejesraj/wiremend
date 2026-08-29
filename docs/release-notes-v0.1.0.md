# WireMend v0.1.0 - Runtime-grounded API repair

WireMend v0.1.0 is the first public release preparation milestone.

WireMend repairs API integrations from contracts and runtime evidence. It
detects third-party API breakages, maps likely source impact, proposes
conservative migrations, validates changes in temporary workspaces, and prepares
reviewable GitHub pull requests.

## Highlights

- Contract-driven API change detection from OpenAPI 3.x specs.
- OpenAPI compatibility analysis for endpoints, methods, parameters, request bodies, response shapes, and local `$ref` references.
- Python impact mapping for likely affected HTTP call sites.
- Deterministic migration rules for high-confidence Python payload updates.
- Optional agent fallback for unresolved migrations with focused context.
- Temporary workspace validation with syntax checks and explicit test execution.
- Git/GitHub PR publishing with clean working-tree checks and owned-file staging.
- Remote PR idempotency for scheduled runs and fresh CI checkouts.
- Recovery for pushed WireMend branches when PR creation previously failed.
- Scheduled API monitoring with canonical snapshots and deterministic fingerprints.
- Opt-in runtime HTTP capture for `requests` and `httpx`.
- Secret redaction for headers and nested secret-like body fields.
- Runtime failure classification and clustering.
- Repo-relative source mapping for captured failures.
- Safe replay cassettes with localhost defaults and explicit remote allowlisting.
- Unchanged-OpenAPI behavioral drift demo: old API returns 200, new behavior returns 400, WireMend removes the observed failure, and replay changes from 400 to 200.

## Known Limitations

- WireMend is Python-first in v0.1.0.
- Runtime autofix rules intentionally cover a narrow set of high-confidence cases.
- The Python scanner does not perform full data-flow analysis.
- Remote HTTP `$ref` references are not resolved.
- Composed schemas such as `oneOf`, `anyOf`, and `allOf` are not fully supported.
- WireMend is not a hosted collector or production-wide observability backend.
- WireMend is not a full PII detection system.
- Runtime replay proves removal of the observed failure, not full semantic correctness.
- WireMend does not auto-merge, auto-deploy, or publish packages.

## Release Checklist

- `pytest`
- `ruff check .`
- `mypy`
- clean editable install
- optional OpenAI extra install smoke test
- flagship runtime demo
- secret scan
- stale legacy branding scan
