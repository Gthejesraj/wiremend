# WireMend Runtime Demo

This demo shows WireMend repairing an API integration from runtime evidence even
when the provider OpenAPI contract does not change.

The demo API has two behavior modes:

- `old`: accepts the client request and returns HTTP 200
- `new`: rejects `temperature` for `next-gen-model` and returns HTTP 400

`openapi.json` is identical in both modes.

## One-Command Proof

From the repository root:

```bash
python examples/runtime_demo/run_demo.py
```

Expected highlights:

```text
OpenAPI hash before: 7f6b04f3
OpenAPI hash after:  7f6b04f3
Old server: HTTP 200
New server: HTTP 400
WireMend: CONTRACT_MISMATCH
Source: examples/runtime_demo/client_app.py:26
Patch: remove temperature=0.3
Replay before: 400
Replay after: 200
Observed failure reproduced and removed.
```

## Manual Walkthrough

Use two terminals from the repository root.

### 1. Start Old Server Behavior

Terminal A:

```bash
python examples/runtime_demo/server.py --mode old --port 9000
```

### 2. Run the Client with Capture

Terminal B:

```bash
python examples/runtime_demo/client_app.py \
  --base-url http://127.0.0.1:9000 \
  --capture \
  --events .wiremend/runtime/events.jsonl
```

Expected:

```text
HTTP 200
```

### 3. Switch to New Server Behavior

Stop the old server, then in Terminal A:

```bash
python examples/runtime_demo/server.py --mode new --port 9000
```

Do not edit `examples/runtime_demo/openapi.json`.

### 4. Confirm the Contract Hash Is Unchanged

```bash
python - <<'PY'
from pathlib import Path
from wiremend.monitoring.fingerprint import canonical_spec_hash

spec = Path("examples/runtime_demo/openapi.json").read_text(encoding="utf-8")
print(canonical_spec_hash(spec)[:8])
PY
```

Expected:

```text
7f6b04f3
```

### 5. Run the Same Client Again

Terminal B:

```bash
python examples/runtime_demo/client_app.py \
  --base-url http://127.0.0.1:9000 \
  --capture \
  --events .wiremend/runtime/events.jsonl
```

Expected:

```text
HTTP 400
```

### 6. Inspect Runtime Evidence

```bash
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

Look for:

```text
CONTRACT_MISMATCH
examples/runtime_demo/client_app.py:26
```

### 7. Generate the Runtime Migration

```bash
wiremend runtime migrate \
  --events .wiremend/runtime/events.jsonl \
  --repo .
```

Look for the minimal patch removing:

```diff
-        temperature=0.3,
```

### 8. Replay Before and After

The one-command proof performs replay automatically:

```bash
python examples/runtime_demo/run_demo.py
```

It verifies:

```text
Replay before: 400
Replay after: 200
Observed failure reproduced and removed.
```

That phrase means WireMend reproduced the captured failure and confirmed the
observed error disappeared after the proposed edit. It does not claim full
semantic correctness for the application.

## Generated Files

Runtime evidence is written under `.wiremend/runtime/`. Those generated JSONL
events, cassettes, logs, and demo workspaces are ignored by Git.
