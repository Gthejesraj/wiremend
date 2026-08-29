from __future__ import annotations

import requests

PAYMENT_URL = "https://api.example.com/v1/payments"


def create_payment(amount: int, currency: str) -> dict[str, object]:
    payload = {
        "amount": amount,
    }

    response = requests.post(
        PAYMENT_URL,
        json=payload,
    )
    return response.json()
