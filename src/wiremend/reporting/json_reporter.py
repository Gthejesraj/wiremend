from __future__ import annotations

import json

from wiremend.models import ScanResult


def render_json(result: ScanResult) -> str:
    return json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
