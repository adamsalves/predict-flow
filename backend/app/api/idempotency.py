"""Shared ``Idempotency-Key`` header annotation (issues #9/#10/#19).

Every mutating route binds its operation to the same client-supplied
key (ADR-0014): required, trimmed and never blank. The annotation lives
next to ``pagination`` as a cross-cutting HTTP convention — routers
import it, never reimplement it.
"""

from typing import Annotated

from fastapi import Header
from pydantic import AfterValidator


def _normalized_key(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("idempotency key must not be blank")
    return normalized


IdempotencyKey = Annotated[
    str,
    Header(min_length=1, description="Client-generated key for safe retries"),
    AfterValidator(_normalized_key),
]
