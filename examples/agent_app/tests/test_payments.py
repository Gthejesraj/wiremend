from __future__ import annotations

from src.payments import create_payment


def test_create_payment_signature() -> None:
    assert callable(create_payment)
