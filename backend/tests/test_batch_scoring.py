"""Outcome-window proofs of the batch engine (issue #18, scope close).

The engine is the write path of batch scoring: prospective rows must
carry the server-stamped outcome window — derived from each item's own
``score_at`` — or a future "did not churn" would be rejected forever by
the maturity CHECK (ADR-0005). Backfill origins stay windowless (D4/D6
of issue #10). The engine never touches a dataset or the network
(ADR-0016); rows are cleaned up in FK order after each test.
"""

import uuid
from collections.abc import Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.models import (
    Batch,
    BatchItem,
    BatchStatus,
    ChurnPrediction,
    Customer,
    DataOrigin,
    JsonValue,
)
from app.services.batch_scoring import BatchCandidate, run_scoring_batch
from app.services.customers import register_customer
from app.services.model_loader import LoadedModel, load_active_model

ORIGIN = DataOrigin.PROSPECTIVE


@pytest.fixture(scope="session")
def batch_model(published_models_dir: Path) -> LoadedModel:
    return load_active_model(model_path=published_models_dir, model_version="v1")


@pytest.fixture
def batch_sessions(migrated_db_url: str) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(migrated_db_url)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield maker
    finally:
        engine.dispose()


@pytest.fixture
def batch_cleanup(migrated_db_url: str) -> Iterator[list[uuid.UUID]]:
    """Batch ids to clean up in FK order after the test."""
    batches: list[uuid.UUID] = []
    try:
        yield batches
    finally:
        engine = create_engine(migrated_db_url)
        try:
            with Session(engine) as session:
                if batches:
                    customer_ids = set(
                        session.scalars(
                            select(BatchItem.customer_id).where(
                                BatchItem.batch_id.in_(batches)
                            )
                        ).all()
                    )
                    session.execute(
                        sa.delete(BatchItem).where(BatchItem.batch_id.in_(batches))
                    )
                    # every prediction of those customers — including
                    # prior seeded rows the batch never anchored
                    session.execute(
                        sa.delete(ChurnPrediction).where(
                            ChurnPrediction.customer_id.in_(customer_ids)
                        )
                    )
                    session.execute(sa.delete(Batch).where(Batch.id.in_(batches)))
                    if customer_ids:
                        session.execute(
                            sa.delete(Customer).where(Customer.id.in_(customer_ids))
                        )
                    session.commit()
        finally:
            engine.dispose()


def _features() -> Mapping[str, JsonValue]:
    """A contract-shaped JSONB-safe mapping (the caller's mapping duty)."""
    return {
        "gender": "Female",
        "SeniorCitizen": 0,
        "Partner": "Yes",
        "Dependents": "No",
        "tenure": 12,
        "PhoneService": "Yes",
        "MultipleLines": "No",
        "InternetService": "Fiber optic",
        "OnlineSecurity": "No",
        "OnlineBackup": "Yes",
        "DeviceProtection": "No",
        "TechSupport": "No",
        "StreamingTV": "Yes",
        "StreamingMovies": "No",
        "Contract": "Month-to-month",
        "PaperlessBilling": "Yes",
        "PaymentMethod": "Electronic check",
        "MonthlyCharges": 89.5,
        "TotalCharges": 1074.0,
    }


def _candidate(
    ext: str,
    customer_id: uuid.UUID,
    *,
    gender: str = "Female",
    drop: str | None = None,
) -> BatchCandidate:
    features = dict(_features())
    features["gender"] = gender
    if drop is not None:
        del features[drop]
    return BatchCandidate(
        customer_id=customer_id, customer_id_ext=ext, features=features
    )


def _registered(
    maker: sessionmaker[Session], exts: list[str]
) -> list[tuple[str, uuid.UUID]]:
    with maker() as session:
        return [(ext, register_customer(session, ext).id) for ext in exts]


def _ledger(
    maker: sessionmaker[Session], batch_id: uuid.UUID
) -> list[tuple[BatchItem, ChurnPrediction | None]]:
    """The batch's items joined with the predictions they anchor."""
    with maker() as session:
        items = session.scalars(
            select(BatchItem)
            .where(BatchItem.batch_id == batch_id)
            .order_by(BatchItem.customer_id_ext)
            .execution_options(populate_existing=True)
        ).all()
        joined: list[tuple[BatchItem, ChurnPrediction | None]] = []
        for item in items:
            prediction = (
                session.get(ChurnPrediction, item.churn_prediction_id)
                if item.churn_prediction_id is not None
                else None
            )
            joined.append((item, prediction))
        return joined


def test_prospective_batch_persists_simulated_outcome_window(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prospective batch rows carry the server-stamped window, derived
    from each item's own score_at — the same moment the row records
    (issue #10; #53: start and end share the recorded score_at). The
    length is configuration, not a constant: the engine reads the same
    OUTCOME_WINDOW_DAYS knob the API path reads."""
    entries = _registered(batch_sessions, ["window-000", "window-001"])
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid) for ext, cid in entries],
        origin=ORIGIN,
        batch_key="window",
    )
    batch_cleanup.append(result.batch_id)
    assert result.status is BatchStatus.COMPLETED
    for item, prediction in _ledger(batch_sessions, result.batch_id):
        assert prediction is not None
        # start is the row's own score_at, never a second clock reading
        assert prediction.outcome_window_start == prediction.score_at
        assert prediction.outcome_window_end is not None
        assert (
            prediction.outcome_window_end - prediction.score_at
            == timedelta(days=90)
        )

    monkeypatch.setenv("OUTCOME_WINDOW_DAYS", "7")
    get_settings.cache_clear()
    try:
        ext, cid = _registered(batch_sessions, ["windowcfg-000"])[0]
        result = run_scoring_batch(
            batch_sessions,
            batch_model,
            [_candidate(ext, cid)],
            origin=ORIGIN,
            batch_key="windowcfg",
        )
        batch_cleanup.append(result.batch_id)
        item, prediction = _ledger(batch_sessions, result.batch_id)[0]
        assert prediction is not None
        assert prediction.outcome_window_end is not None
        assert (
            prediction.outcome_window_end - prediction.score_at
            == timedelta(days=7)
        )
    finally:
        get_settings.cache_clear()


def test_non_prospective_batch_receives_no_outcome_window(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """demo_backfill/historical_test rows carry no window (D4/D6 of
    #10): the maturity CHECK is a prospective concept, and a window on
    history would fabricate an observation period that never existed."""
    ext, cid = _registered(batch_sessions, ["nowin-000"])[0]
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid)],
        origin=DataOrigin.DEMO_BACKFILL,
        batch_key="nowin",
    )
    batch_cleanup.append(result.batch_id)
    assert result.status is BatchStatus.COMPLETED
    for item, prediction in _ledger(batch_sessions, result.batch_id):
        assert prediction is not None
        assert prediction.outcome_window_start is None
        assert prediction.outcome_window_end is None
