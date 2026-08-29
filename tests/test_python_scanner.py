from __future__ import annotations

from pathlib import Path

from wiremend.impact.python_scanner import scan_python_files
from wiremend.models import HttpMethod, ImpactConfidence


def test_python_exact_endpoint_detection(tmp_path: Path) -> None:
    source = tmp_path / "app.py"
    source.write_text(
        'import requests\nrequests.post("https://api.example.com/v1/payments", json={})\n',
        encoding="utf-8",
    )

    scanned_files, calls = scan_python_files(tmp_path)

    assert scanned_files == 1
    assert calls[0].method is HttpMethod.POST
    assert calls[0].matches("/v1/payments", HttpMethod.POST)
    assert calls[0].confidence is ImpactConfidence.HIGH


def test_python_scanner_resolves_basic_concatenation(tmp_path: Path) -> None:
    source = tmp_path / "app.py"
    source.write_text(
        "\n".join(
            [
                "import requests",
                'BASE_URL = "https://api.example.com"',
                'requests.post(BASE_URL + "/v1/payments")',
                "",
            ]
        ),
        encoding="utf-8",
    )

    _scanned_files, calls = scan_python_files(tmp_path)

    assert calls[0].matches("/v1/payments", HttpMethod.POST)
    assert calls[0].confidence is ImpactConfidence.MEDIUM


def test_scanner_ignores_virtual_environments(tmp_path: Path) -> None:
    app = tmp_path / "app.py"
    app.write_text('import requests\nrequests.get("/v1/visible")\n', encoding="utf-8")
    venv = tmp_path / ".venv" / "ignored.py"
    venv.parent.mkdir()
    venv.write_text('import requests\nrequests.get("/v1/hidden")\n', encoding="utf-8")

    scanned_files, calls = scan_python_files(tmp_path)

    assert scanned_files == 1
    assert len(calls) == 1
    assert calls[0].matches("/v1/visible", HttpMethod.GET)
