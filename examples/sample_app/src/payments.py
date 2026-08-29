from __future__ import annotations

import requests

BASE_URL = "https://api.example.com"


def create_payment(amount: int) -> dict[str, object]:
    payload = {
        "amount": amount,
    }
    response = requests.post(
        BASE_URL + "/v1/payments",
        json=payload,
    )
    return response.json()
