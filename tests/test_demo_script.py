from __future__ import annotations

import subprocess
from pathlib import Path


def test_launch_demo_script_fast_mode() -> None:
    before = _git_status()

    result = subprocess.run(
        ["./scripts/demo.sh", "--fast"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    output = result.stdout
    assert "\x1b" not in output
    assert "\r" not in output
    assert "$ wiremend runtime inspect" in output
    assert "$ wiremend runtime migrate" in output
    assert "$ wiremend runtime replay" in output
    assert "OpenAPI hash before: 7f6b04f3" in output
    assert "OpenAPI hash after:  7f6b04f3" in output
    assert "CONTRACT CHANGED: NO" in output
    assert "HTTP 200" in output
    assert "HTTP 400" in output
    assert "CONTRACT_MISMATCH" in output
    assert "examples/runtime_demo/client_app.py:26" in output
    assert "temperature=0.3" in output
    assert "Before repair: HTTP 400" in output
    assert "After repair:  HTTP 200" in output
    assert "400  ->  200" in output
    assert "Observed failure reproduced and removed: YES" in output
    assert "Demo PASS" in output
    assert _git_status() == before


def _git_status() -> str:
    return subprocess.check_output(
        ["git", "status", "--short"],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
    )
