# WireMend 60-Second Demo Script

Purpose: show that WireMend can repair an API integration from runtime evidence
when the provider OpenAPI contract has not changed.

## Recommended YC / Launch Demo

For a polished screen-recording version, run the one-command local demo:

```bash
./scripts/demo.sh --recording
```

For instant verification with no presentation pauses:

```bash
./scripts/demo.sh --fast
```

For optional narration prompts while practicing:

```bash
./scripts/demo.sh --recording --voiceover-cues
```

The demo uses only localhost servers. It does not call OpenAI, GitHub, external
APIs, or an LLM, and it requires no credentials.

## 0-5s: Show the Contract Did Not Change

```bash
python - <<'PY'
from pathlib import Path
from wiremend.monitoring.fingerprint import canonical_spec_hash

spec = Path("examples/runtime_demo/openapi.json").read_text(encoding="utf-8")
print(canonical_spec_hash(spec)[:8])
print(canonical_spec_hash(spec)[:8])
PY
```

Narration: "The provider contract hash is identical before and after."

## 5-12s: Old API Behavior

```bash
python examples/runtime_demo/server.py --mode old --port 9000
python examples/runtime_demo/client_app.py --base-url http://127.0.0.1:9000
```

Show:

```text
HTTP 200
```

## 12-18s: Switch API Behavior

Stop the old server.

```bash
python examples/runtime_demo/server.py --mode new --port 9000
```

Narration: "The OpenAPI file stays untouched."

## 18-24s: Same Client Now Fails

```bash
python examples/runtime_demo/client_app.py \
  --base-url http://127.0.0.1:9000 \
  --capture \
  --events .wiremend/runtime/events.jsonl
```

Show:

```text
HTTP 400
```

## 24-32s: Inspect Runtime Evidence

```bash
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

Show:

```text
CONTRACT_MISMATCH
examples/runtime_demo/client_app.py:26
```

## 32-40s: Show the Generated Diff

```bash
wiremend runtime migrate \
  --events .wiremend/runtime/events.jsonl \
  --repo .
```

Show:

```diff
-        temperature=0.3,
```

## 40-48s: Replay Before and After

```bash
python examples/runtime_demo/run_demo.py
```

Show:

```text
"before_replay": 400
"after_replay": 200
```

## 48-55s: Name the Proof Carefully

Show:

```text
Observed failure reproduced and removed.
```

Narration: "This proves the observed failure disappears, not full semantic
correctness."

## 55-60s: Close with Quality Gate

```bash
pytest
ruff check .
mypy
```

Show:

```text
216+ tests passing
github.com/Gthejesraj/wiremend
```
