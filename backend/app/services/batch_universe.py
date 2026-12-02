"""Batch candidate universe assembled from ``customer_services`` (issue #18).

The batch CLI (ADR-0016: a CLI outside the serving process) owns data
acquisition, so it must not re-derive features from a dataset or from
past predictions. The operational feature source is the convention of
``FEATURE_SNAPSHOT_SERVICE_TYPE`` (issue #18, D13): one *current*
snapshot per customer in the batch's origin, its ``attributes`` carrying
the serving contract's features. The universe is therefore every
customer with such a snapshot at fetch time — a snapshot closed
(``valid_to`` set), another origin's snapshot or another service type
never joins the universe (ADR-0015: origins are explicit and separate).

Identity is resolved by the join itself: ``batch_items.customer_id`` is
``NOT NULL FK RESTRICT``, so the universe only contains registered
customers — registering identities is not a caller step. Features are
passed through as stored (D13): completeness is the scoring layer's
concern, and a missing or non-numeric feature becomes a failed ledger
item with its reason, never a silent drop or a rejected batch.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Customer, CustomerService, DataOrigin
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.services.batch_scoring import BatchCandidate


def fetch_batch_candidates(
    session: Session, origin: DataOrigin
) -> list[BatchCandidate]:
    """Collect the batch candidates of one origin from current snapshots.

    Ordered by ``customer_id_ext`` so the caller's universe is already in
    the engine's deterministic scoring order; duplicate external ids
    cannot occur (``customers.customer_id_ext`` is globally unique). The
    snapshot's ``attributes`` is passed as-is — the caller's mapping duty
    is satisfied by the convention writers adopt (issue #22).
    """
    rows = session.execute(
        select(
            CustomerService.customer_id,
            Customer.customer_id_ext,
            CustomerService.attributes,
        )
        .join(Customer, Customer.id == CustomerService.customer_id)
        .where(
            CustomerService.data_origin == origin,
            CustomerService.service_type == FEATURE_SNAPSHOT_SERVICE_TYPE,
            CustomerService.valid_to.is_(None),
        )
        .order_by(Customer.customer_id_ext)
    ).all()
    return [
        BatchCandidate(
            customer_id=customer_id,
            customer_id_ext=customer_id_ext,
            features=dict(attributes),
        )
        for customer_id, customer_id_ext, attributes in rows
    ]
