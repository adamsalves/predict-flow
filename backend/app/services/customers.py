"""Customer identity and origin-scoped service snapshots (issue #7).

Two layers share the module (issue #22, D11): the no-commit primitives
(``_register_customer``/``_upsert_service_snapshot``) compose into a
caller-owned unit of work — the CSV import engine writes customer and
snapshot inside one transaction per chunk — while the public wrappers
keep delimiting their own transaction (ADR-0012) for the single-row
callers. The partial unique index on current snapshots is the final race
protection (ADR-0014): a concurrent upsert loses at commit with an
integrity error instead of silently overwriting state, and translating
that loss into a domain outcome is the caller's duty.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Customer, CustomerService, DataOrigin, JsonValue


def _register_customer(session: Session, customer_id_ext: str) -> tuple[Customer, bool]:
    """Get-or-create the global identity for an external id, WITHOUT commit.

    Same lookup, insert and race absorption as ``register_customer``: a
    concurrent insert of the same id is absorbed by the unique constraint
    (the savepoint is already rolled back by ``begin_nested``) and resolved
    by re-reading the existing row. The commit belongs to the caller, so
    customer and snapshot can land in one transaction (issue #22, D11/D21).
    ``created`` distinguishes a freshly inserted identity from a get — the
    import engine counts the first as ``inserted`` and the second as
    ``updated``.
    """
    normalized = customer_id_ext.strip()
    existing = session.scalar(
        select(Customer).where(Customer.customer_id_ext == normalized)
    )
    if existing is not None:
        return existing, False
    customer = Customer(customer_id_ext=normalized)
    session.add(customer)
    try:
        with session.begin_nested():
            session.flush()
    except IntegrityError:
        # The savepoint is already rolled back by begin_nested; re-read the
        # row committed by the concurrent transaction.
        found = session.scalar(
            select(Customer).where(Customer.customer_id_ext == normalized)
        )
        if found is None:
            raise
        return found, False
    return customer, True


def register_customer(session: Session, customer_id_ext: str) -> Customer:
    """Get-or-create the global identity for an external customer id.

    The database enforces normalization (trimmed, non-empty) and global
    uniqueness; a concurrent insert of the same id is absorbed by the
    unique constraint and resolved by re-reading the existing row. The
    transaction is delimited here exactly as before the primitive split
    (issue #22, D11): only a freshly created identity commits — a get or
    a race re-read leaves the transaction boundary to the caller.
    """
    customer, created = _register_customer(session, customer_id_ext)
    if created:
        session.commit()
    return customer


def _upsert_service_snapshot(
    session: Session,
    *,
    customer_id: uuid.UUID,
    data_origin: DataOrigin,
    service_type: str,
    attributes: dict[str, JsonValue],
) -> CustomerService:
    """Close the current snapshot and insert the new one, WITHOUT commit.

    The previous snapshot is closed (``valid_to`` set) instead of updated,
    preserving the state that fed older predictions; the new snapshot only
    supersedes the same origin — other origins keep their own currency
    (ADR-0015). The commit and the translation of the current-snapshot
    race (the partial unique index rejects the second current row at
    commit) belong to the caller (issue #22, D11/D22).
    """
    now = datetime.now(UTC)
    current = session.scalar(
        select(CustomerService).where(
            CustomerService.customer_id == customer_id,
            CustomerService.data_origin == data_origin,
            CustomerService.service_type == service_type,
            CustomerService.valid_to.is_(None),
        )
    )
    if current is not None:
        current.valid_to = now
    snapshot = CustomerService(
        customer_id=customer_id,
        data_origin=data_origin,
        service_type=service_type,
        attributes=attributes,
        valid_from=now,
    )
    session.add(snapshot)
    return snapshot


def upsert_service_snapshot(
    session: Session,
    *,
    customer_id: uuid.UUID,
    data_origin: DataOrigin,
    service_type: str,
    attributes: dict[str, JsonValue],
) -> CustomerService:
    """Replace the current snapshot for (customer, origin, service type).

    The previous snapshot is closed (``valid_to`` set) instead of updated,
    preserving the state that fed older predictions; the new snapshot only
    supersedes the same origin — other origins keep their own currency
    (ADR-0015).
    """
    snapshot = _upsert_service_snapshot(
        session,
        customer_id=customer_id,
        data_origin=data_origin,
        service_type=service_type,
        attributes=attributes,
    )
    session.commit()
    return snapshot
