"""Generated exposure column and batch ledger behavior (issue #18).

``monthly_charges`` is generated from the stored snapshot on every write
and ``batch_items`` enforces one ledger entry per (batch, customer);
both are exercised through the ORM against the schema the migration
produced.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Batch,
    BatchItem,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    Customer,
    DataOrigin,
)

SCORE_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _customer(session: Session, ext_id: str) -> Customer:
    customer = Customer(customer_id_ext=ext_id)
    session.add(customer)
    session.flush()
    return customer


def _prediction(customer_id: uuid.UUID, **overrides: object) -> ChurnPrediction:
    prediction = ChurnPrediction(
        customer_id=customer_id,
        model_version="v1",
        churn_probability=0.5,
        factors={"method": "linear"},
        feature_snapshot={"tenure": 12, "MonthlyCharges": 89.5},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=DataOrigin.PROSPECTIVE,
        score_at=SCORE_AT,
    )
    for key, value in overrides.items():
        setattr(prediction, key, value)
    return prediction


def test_monthly_charges_generated_from_the_snapshot(db_session: Session) -> None:
    customer = _customer(db_session, "C-MC")
    prediction = _prediction(customer.id)
    db_session.add(prediction)
    db_session.flush()
    assert prediction.monthly_charges == Decimal("89.5")


def test_monthly_charges_stays_null_without_the_feature(db_session: Session) -> None:
    customer = _customer(db_session, "C-MN")
    prediction = _prediction(customer.id, feature_snapshot={"tenure": 12})
    db_session.add(prediction)
    db_session.flush()
    assert prediction.monthly_charges is None


def test_monthly_charges_rejects_non_numeric_feature(db_session: Session) -> None:
    """A non-numeric value fails the write loudly (22P02 → DataError):
    live data is proven numeric (1407/1407 + 2/2), so silence would hide
    a contract break, not a known value."""
    customer = _customer(db_session, "C-MX")
    prediction = _prediction(customer.id, feature_snapshot={"MonthlyCharges": "abc"})
    db_session.add(prediction)
    with pytest.raises(DataError):
        db_session.flush()


def test_exposure_orders_missing_feature_last(db_session: Session) -> None:
    """The semantic half of NULLS LAST: with DESC, a positive exposure
    outranks the missing-feature row (mutant watch: without the explicit
    clause the NULL exposure would rank first)."""
    scored = _customer(db_session, "C-EX-S")
    missing = _customer(db_session, "C-EX-M")
    scored_prediction = _prediction(
        scored.id, is_current=True, feature_snapshot={"MonthlyCharges": 100.0}
    )
    missing_prediction = _prediction(
        missing.id, is_current=True, churn_probability=0.9, feature_snapshot={}
    )
    db_session.add_all([scored_prediction, missing_prediction])
    db_session.flush()
    rows = (
        db_session.execute(
            sa.text(
                "SELECT id FROM churn_predictions"
                " WHERE is_current AND customer_id IS NOT NULL"
                " AND data_origin = 'prospective'"
                " ORDER BY churn_probability * monthly_charges DESC NULLS LAST, id"
            )
        )
        .scalars()
        .all()
    )
    assert rows == [scored_prediction.id, missing_prediction.id]


def test_batch_items_reject_duplicate_customer_per_batch(db_session: Session) -> None:
    batch = Batch(
        kind=BatchKind.SCORING,
        model_version="v1",
        data_origin=DataOrigin.PROSPECTIVE,
        status=BatchStatus.PENDING,
        total_items=1,
    )
    customer = _customer(db_session, "C-BI")
    db_session.add(batch)
    db_session.flush()
    db_session.add(
        BatchItem(
            batch_id=batch.id,
            customer_id=customer.id,
            customer_id_ext=customer.customer_id_ext,
            status=BatchItemStatus.PENDING,
        )
    )
    db_session.flush()
    db_session.add(
        BatchItem(
            batch_id=batch.id,
            customer_id=customer.id,
            customer_id_ext=customer.customer_id_ext,
            status=BatchItemStatus.PENDING,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
