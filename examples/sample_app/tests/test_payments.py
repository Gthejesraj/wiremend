from __future__ import annotations

import requests


def test_create_payment_contract() -> None:
    response = requests.post("https://api.example.com/v1/payments", json={"amount": 100})
    assert response.status_code == 200
