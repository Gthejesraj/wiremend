from __future__ import annotations

from examples.runtime_demo.client_app import DemoClient


def test_demo_client_exposes_messages() -> None:
    client = DemoClient("http://127.0.0.1:9000")

    assert client.messages.base_url == "http://127.0.0.1:9000"
