from __future__ import annotations

import argparse
from pathlib import Path

import requests

from wiremend.runtime import capture_http


class DemoClient:
    def __init__(self, base_url: str) -> None:
        self.messages = Messages(base_url)


class Messages:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def create(self, **payload: object) -> requests.Response:
        return requests.post(f"{self.base_url}/v1/messages", json=payload, timeout=5)


def run_application(base_url: str) -> int:
    client = DemoClient(base_url)
    response = client.messages.create(
        model="next-gen-model",
        temperature=0.3,
        messages=[{"role": "user", "content": "demo"}],
    )
    print(f"HTTP {response.status_code}")
    return response.status_code


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:9000")
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--events", default=".wiremend/runtime/events.jsonl")
    args = parser.parse_args()

    if args.capture:
        with capture_http(
            output=Path(args.events),
            repository_root=Path(__file__).resolve().parents[2],
            provider="demo-api",
            capture_mode="sanitized",
        ):
            run_application(args.base_url)
    else:
        run_application(args.base_url)


if __name__ == "__main__":
    main()
