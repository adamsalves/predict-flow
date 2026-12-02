"""Batch universe proofs (issue #18, D13/D14).

The universe is a real query against the real migrated PostgreSQL, seeded
through the same services production uses (``register_customer`` +
``upsert_service_snapshot``); the assertions pin the filters that make
the batch's universe explicit — currency (``valid_to IS NULL``), origin
(ADR-0015) and service type (the ``feature_snapshot`` convention) — plus
the deterministic order and the candidate shape the engine consumes.
"""

import random
import uuid

from sqlalchemy.orm import Session

from app.models import DataOrigin, JsonValue
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.services.batch_scoring import BatchCandidate
from app.services.batch_universe import fetch_batch_candidates
from app.services.customers import register_customer, upsert_service_snapshot

ORIGIN = DataOrigin.PROSPECTIVE


def _attributes() -> dict[str, JsonValue]:
    """Stored snapshot attributes: contract features plus one extra key.

    Extras are part of the D13 pass-through contract (the engine ignores
    them; only completeness of required features can fail an item).
    """
    return {
        "gender": "Female",
        "tenure": 12,
        "MonthlyCharges": 89.5,
        "loaded_at": "2026-12-02T00:00:00Z",
    }


def _seed_snapshot(
    session: Session,
    customer_id_ext: str,
    *,
    origin: DataOrigin = ORIGIN,
    service_type: str = FEATURE_SNAPSHOT_SERVICE_TYPE,
    attributes: dict[str, JsonValue] | None = None,
) -> uuid.UUID:
    """Register the customer and seed one current snapshot for it."""
    customer = register_customer(session, customer_id_ext)
    upsert_service_snapshot(
        session,
        customer_id=customer.id,
        data_origin=origin,
        service_type=service_type,
        attributes=attributes if attributes is not None else _attributes(),
    )
    return customer.id


def test_empty_origin_yields_no_candidates(db_session: Session) -> None:
    """An origin with no snapshots has no universe — no guessing from
    other origins, no fabrication of candidates."""
    assert fetch_batch_candidates(db_session, ORIGIN) == []


def test_universe_contains_only_current_snapshots_of_the_origin(
    db_session: Session,
) -> None:
    """A closed snapshot (``valid_to`` set) is history: only the current
    snapshot of (customer, origin, service type) enters the universe, so
    a re-loaded customer is never scored twice (ADR-0015)."""
    customer_id = _seed_snapshot(db_session, "uni-currency-000")
    # A second upsert closes the first snapshot (valid_to set) and
    # creates the new current one — history must stay out.
    upsert_service_snapshot(
        db_session,
        customer_id=customer_id,
        data_origin=ORIGIN,
        service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
        attributes=_attributes(),
    )
    candidates = fetch_batch_candidates(db_session, ORIGIN)
    assert [candidate.customer_id_ext for candidate in candidates] == [
        "uni-currency-000"
    ]
    assert candidates[0].customer_id == customer_id


def test_other_origin_snapshot_is_excluded(db_session: Session) -> None:
    """Origins are explicit and separate (ADR-0015): a current snapshot
    of another origin never feeds this batch's universe."""
    _seed_snapshot(db_session, "uni-other-000", origin=DataOrigin.DEMO_BACKFILL)
    assert fetch_batch_candidates(db_session, ORIGIN) == []


def test_other_service_type_snapshot_is_excluded(db_session: Session) -> None:
    """Only the ``feature_snapshot`` convention carries batch features:
    any other service type (e.g. a future operational record) is not a
    feature source and must not leak into the universe."""
    _seed_snapshot(db_session, "uni-service-000", service_type="billing_state")
    assert fetch_batch_candidates(db_session, ORIGIN) == []


def test_universe_order_is_deterministic(db_session: Session) -> None:
    """Deterministic order (D14): rows are inserted in an order that
    diverges from ``customer_id_ext`` (lesson of #58 — ordering is only
    proved when input order and key order disagree), and the fetch must
    still return the key order."""
    exts = [f"uni-order-{i:03d}" for i in range(5)]
    shuffled = list(exts)
    random.Random(0).shuffle(shuffled)
    assert shuffled != exts  # precondition: input order diverges from keys
    for ext in shuffled:
        _seed_snapshot(db_session, ext)
    candidates = fetch_batch_candidates(db_session, ORIGIN)
    assert [candidate.customer_id_ext for candidate in candidates] == exts


def test_candidate_carries_stored_attributes_and_join_identity(
    db_session: Session,
) -> None:
    """Candidate shape (D13/D14): features are the stored ``attributes``
    as-is (including extra keys) and both ids come from the join —
    ``customer_id`` is the registered identity, no registration step."""
    attributes = _attributes()
    customer_id = _seed_snapshot(db_session, "uni-shape-000", attributes=attributes)
    (candidate,) = fetch_batch_candidates(db_session, ORIGIN)
    assert isinstance(candidate, BatchCandidate)
    assert candidate.customer_id == customer_id
    assert candidate.customer_id_ext == "uni-shape-000"
    assert candidate.features == attributes
