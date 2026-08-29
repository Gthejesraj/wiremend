# Contributing to WireMend

Thanks for helping make API integration repair more boring, reviewable, and
safe.

## Local Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

Optional OpenAI provider support can be installed with:

```bash
python -m pip install -e '.[openai]'
```

Do not make real provider calls in automated tests.

## Development Commands

```bash
pytest
ruff check .
mypy
```

Run the flagship runtime demo from the repository root:

```bash
python examples/runtime_demo/run_demo.py
```

## Project Map

- `src/wiremend/openapi`: OpenAPI loading, normalization, and diffing.
- `src/wiremend/impact`: Python impact scanning.
- `src/wiremend/migration`: deterministic migration planning, patching, and validation.
- `src/wiremend/agent`: optional provider-backed migration fallback and validation.
- `src/wiremend/runtime`: runtime capture, redaction, classification, source mapping, replay, and runtime migration planning.
- `src/wiremend/github`: GitHub PR creation, remote state lookup, and PR recovery.
- `src/wiremend/monitoring`: scheduled OpenAPI watch configuration, snapshots, fingerprinting, and orchestration.
- `src/wiremend/reporting`: console and JSON renderers.
- `tests`: unit and integration tests with fake providers/transports.

## Testing Expectations

- Add focused tests with every behavior change.
- Use fake GitHub clients, fake fetchers, and fake agent providers.
- No automated test should contact GitHub, OpenAI, or a third-party API.
- Keep generated runtime events, replay cassettes, logs, caches, and local workspaces out of commits.
- Preserve the flagship unchanged-OpenAPI runtime demo.

## Security Expectations

- Runtime capture must remain opt-in.
- No raw capture mode should be introduced.
- Credentials and secret-like values must be redacted before persistence.
- Agent context should receive sanitized, focused evidence only.
- Agent-generated edits require validation and explicit approval before application.
- If GitHub remote publication state cannot be determined, WireMend must not publish blindly.

## Pull Requests

Please include:

- a short summary of the change
- tests run
- any known limitation or follow-up

Avoid broad refactors unless they directly support the change being made.
