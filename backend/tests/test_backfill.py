"""Telco backfill: labeled history with split provenance (issue #10, D4/D5/D6).

The service is exercised through the real model gates and persistence
services against a real PostgreSQL; the dataset is a synthetic
contract-shaped frame injected by the test, so nothing touches the
network (ADR-0016: the caller owns acquisition). Rows are cleaned up in
FK order after each test — the migrated database is session-scoped and
shared.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    Batch,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    Customer,
    DataOrigin,
)
from app.schemas.explanation import factors_schema_digest
from app.schemas.features import FEATURE_SCHEMA_VERSION, feature_schema_digest
from app.schemas.pagination import PageParams
from app.services.backfill import (
    BACKFILL_NAMESPACE,
    BackfillDataset,
    run_backfill,
)
from app.services.customers import register_customer
from app.services.errors import BackfillAlreadyRunError
from app.services.model_loader import LoadedModel, load_active_model
from app.services.prediction_queries import list_predictions
from app.services.predictions import record_prediction
from training.features import ID_COLUMN, TARGET
from training.splits import split_dataset
from training.tests.conftest import synthetic_frame

TEST_SEED = 42  # the published v1's manifest seed


@pytest.fixture(scope="session")
def backfill_model(published_models_dir: Path) -> LoadedModel:
    return load_active_model(model_path=published_models_dir, model_version="v1")


@pytest.fixture
def backfill_sessions(migrated_db_url: str) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(migrated_db_url)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield maker
    finally:
        engine.dispose()


@pytest.fixture
def backfill_batches(migrated_db_url: str) -> Iterator[list[uuid.UUID]]:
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
                            select(ChurnPrediction.customer_id).where(
                                ChurnPrediction.batch_id.in_(batches)
                            )
                        ).all()
                    )
                    session.execute(
                        sa.delete(ChurnPrediction).where(
                            ChurnPrediction.batch_id.in_(batches)
                        )
                    )
                    # Registry rows go after the predictions they anchor.
                    session.execute(sa.delete(Batch).where(Batch.id.in_(batches)))
                    if customer_ids:
                        session.execute(
                            sa.delete(Customer).where(Customer.id.in_(customer_ids))
                        )
                    session.commit()
        finally:
            engine.dispose()


def _dataset(marker: str, *, sha256: str | None = None) -> BackfillDataset:
    """A contract-shaped frame with test-unique customer ids (no network).

    Rows are shuffled deterministically so frame order diverges from
    customerID order — the service must sort before limiting.
    """
    frame = synthetic_frame(80, 40)
    frame[ID_COLUMN] = [f"{marker}-{i:05d}" for i in range(len(frame))]
    frame = frame.sample(frac=1.0, random_state=0).reset_index(drop=True)
    return BackfillDataset(frame=frame, sha256=sha256 or ("b" * 64))


def _batch_rows(
    maker: sessionmaker[Session], batch_id: uuid.UUID
) -> list[tuple[ChurnPrediction, str]]:
    """The batch's rows with their external customer ids (backfill rows
    always carry an identity)."""
    with maker() as session:
        found = session.execute(
            select(ChurnPrediction, Customer.customer_id_ext)
            .join(Customer, ChurnPrediction.customer_id == Customer.id)
            .where(ChurnPrediction.batch_id == batch_id)
            .execution_options(populate_existing=True)
        ).all()
        return [(row, ext) for row, ext in found]


def _expected_batch_id(
    loaded: LoadedModel,
    dataset: BackfillDataset,
    origin: DataOrigin,
    source_split_sha256: str,
) -> uuid.UUID:
    name = (
        f"predict-flow:backfill:{origin.value}:{dataset.sha256}:"
        f"{source_split_sha256}:{loaded.model_version}:{loaded.manifest.seed}"
    )
    return uuid.uuid5(BACKFILL_NAMESPACE, name)


def test_historical_test_scores_only_the_frozen_test_split(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """Criterion 3: the historical backfill scores the frozen test split
    under the manifest seed and records its digest — training and
    validation customers are never reused as evaluation evidence
    (ADR-0009)."""
    dataset = _dataset("hist")
    result = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
    )
    backfill_batches.append(result.batch_id)
    split = split_dataset(dataset.frame, TEST_SEED)
    assert result.source_split_sha256 == split.test_meta.ids_sha256
    assert result.batch_id == _expected_batch_id(
        backfill_model, dataset, DataOrigin.HISTORICAL_TEST, split.test_meta.ids_sha256
    )
    assert result.scored == len(split.test)
    assert result.with_churn == int(split.test[TARGET].eq("Yes").sum())
    assert result.dry_run is False

    rows = _batch_rows(backfill_sessions, result.batch_id)
    scored_ext = {ext for _, ext in rows}
    assert scored_ext == set(split.test[ID_COLUMN])
    assert scored_ext.isdisjoint(set(split.train[ID_COLUMN]))  # criterion 3
    assert scored_ext.isdisjoint(set(split.val[ID_COLUMN]))  # criterion 3
    labels = dict(zip(split.test[ID_COLUMN], split.test[TARGET], strict=True))
    for row, ext in rows:
        assert row.data_origin is DataOrigin.HISTORICAL_TEST
        assert row.outcome_origin is DataOrigin.HISTORICAL_TEST  # D6
        assert row.model_version == "v1"
        assert row.source_split_sha256 == split.test_meta.ids_sha256
        assert row.is_current is True
        # Literal, not the imported constant: a tautological assertion
        # would survive an author swap in the service.
        assert row.outcome_recorded_by == "backfill-cli"
        assert row.outcome_observed_at is None  # Telco has no event moment
        assert row.outcome_version == 1
        # the persisted outcome mirrors the dataset label, never guessed
        assert row.actual_churn is (labels[ext] == "Yes")
    # every scored row carries the same run moment and survives the JSONB
    # CHECKs with the blank TotalCharges cells stored as missing (null)
    assert len({row.score_at for row, _ in rows}) == 1
    assert any(row.feature_snapshot.get("TotalCharges") is None for row, _ in rows)


def test_demo_backfill_scores_the_whole_dataset(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """``demo_backfill`` is the whole-dataset demonstration: its split
    digest is the dataset digest itself (D5)."""
    dataset = _dataset("demo", sha256="c" * 64)
    result = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.DEMO_BACKFILL,
        limit=6,
    )
    backfill_batches.append(result.batch_id)
    assert result.origin is DataOrigin.DEMO_BACKFILL
    assert result.source_split_sha256 == "c" * 64
    assert result.scored == 6
    rows = _batch_rows(backfill_sessions, result.batch_id)
    assert {row.data_origin for row, _ in rows} == {DataOrigin.DEMO_BACKFILL}
    assert all(row.source_split_sha256 == "c" * 64 for row, _ in rows)


def test_batch_id_is_deterministic_across_dry_runs(
    backfill_model: LoadedModel, backfill_sessions: sessionmaker[Session]
) -> None:
    """The same inputs always resolve to the same batch id (D5); a dry run
    persists nothing, so repeating it never aborts."""
    dataset = _dataset("det")
    first = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=2,
        dry_run=True,
    )
    second = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=2,
        dry_run=True,
    )
    assert first.batch_id == second.batch_id
    assert _batch_rows(backfill_sessions, first.batch_id) == []
    assert first.scored == 2 and first.dry_run is True


def test_rerun_of_same_batch_aborts_without_duplicates(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """Retry of the same batch never duplicates history (ADR-0014): the
    deterministic batch id makes a partial run mark the batch as done,
    even when the re-run asks for a different limit."""
    dataset = _dataset("rerun")
    first = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=3,
    )
    backfill_batches.append(first.batch_id)
    with pytest.raises(BackfillAlreadyRunError) as excinfo:
        run_backfill(
            backfill_sessions,
            backfill_model,
            dataset,
            origin=DataOrigin.HISTORICAL_TEST,
            limit=5,
        )
    assert str(first.batch_id) in str(excinfo.value)
    assert len(_batch_rows(backfill_sessions, first.batch_id)) == 3
    # a dry run remains an inspection tool after the batch is recorded:
    # it reports what would be scored and never hits the duplicate guard
    inspection = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=5,
        dry_run=True,
    )
    assert inspection.batch_id == first.batch_id
    assert inspection.scored == 5 and inspection.dry_run is True


def test_limit_takes_first_n_in_customer_id_order(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    dataset = _dataset("limit")
    result = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=4,
    )
    backfill_batches.append(result.batch_id)
    split = split_dataset(dataset.frame, TEST_SEED)
    expected = sorted(split.test[ID_COLUMN])[:4]
    rows = _batch_rows(backfill_sessions, result.batch_id)
    assert {ext for _, ext in rows} == set(expected)


def test_default_listing_excludes_backfill(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """Regression for the reporting default (D7): a backfill run never
    surfaces in the prospective default page."""
    dataset = _dataset("default")
    demo = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.DEMO_BACKFILL,
        limit=3,
    )
    backfill_batches.append(demo.batch_id)
    historical = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=3,
    )
    backfill_batches.append(historical.batch_id)
    with backfill_sessions() as session:
        page, _total, _identities = list_predictions(
            session,
            params=PageParams(limit=100),
            origin=DataOrigin.PROSPECTIVE,
        )
    assert all(item.data_origin is DataOrigin.PROSPECTIVE for item in page)
    backfill_ids = {
        str(row.id)
        for batch in (demo.batch_id, historical.batch_id)
        for row, _ in _batch_rows(backfill_sessions, batch)
    }
    assert not {str(item.id) for item in page} & backfill_ids


def test_invalid_inputs_are_rejected(
    backfill_model: LoadedModel, backfill_sessions: sessionmaker[Session]
) -> None:
    dataset = _dataset("guard")
    with pytest.raises(ValueError, match="backfill origins"):
        run_backfill(
            backfill_sessions,
            backfill_model,
            dataset,
            origin=DataOrigin.PROSPECTIVE,
        )
    with pytest.raises(ValueError, match="frozen test split"):
        run_backfill(
            backfill_sessions,
            backfill_model,
            dataset,
            origin=DataOrigin.DEMO_BACKFILL,
            split="train",
        )
    with pytest.raises(ValueError, match="limit"):
        run_backfill(
            backfill_sessions,
            backfill_model,
            dataset,
            origin=DataOrigin.DEMO_BACKFILL,
            limit=0,
        )


def test_mid_run_crash_aborts_retry_and_keeps_row_pending(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """A crash after the first rows committed (≥1 prediction, registry
    row still ``pending``) is the honest mid-run state: a retry aborts on
    the duplicate guard — never duplicating — and the row stays pending
    (issue #18: real status recording starts with the scoring engine)."""
    dataset = _dataset("midcrash")
    split = split_dataset(dataset.frame, TEST_SEED)
    batch_id = _expected_batch_id(
        backfill_model, dataset, DataOrigin.HISTORICAL_TEST, split.test_meta.ids_sha256
    )
    score_at = datetime.now(UTC)
    backfill_batches.append(batch_id)  # FK-ordered cleanup of the seeded run
    with backfill_sessions() as session:
        session.add(
            Batch(
                id=batch_id,
                kind=BatchKind.BACKFILL,
                model_version="v1",
                data_origin=DataOrigin.HISTORICAL_TEST,
                status=BatchStatus.PENDING,
                total_items=3,
                payload_digest=split.test_meta.ids_sha256,
                started_at=score_at,
            )
        )
        session.commit()
        # one prediction already committed by the crashed attempt
        first_ext = sorted(split.test[ID_COLUMN])[0]
        customer = register_customer(session, first_ext)
        record_prediction(
            session,
            customer_id=customer.id,
            batch_id=batch_id,
            model_version="v1",
            churn_probability=0.5,
            decision_threshold=0.5,
            risk_band="high",
            factors={},
            feature_snapshot={},
            feature_schema_version=FEATURE_SCHEMA_VERSION,
            feature_schema_digest=feature_schema_digest(),
            factors_schema_digest=factors_schema_digest(),
            data_origin=DataOrigin.HISTORICAL_TEST,
            score_at=score_at,
            source_split_sha256=split.test_meta.ids_sha256,
        )
    with pytest.raises(BackfillAlreadyRunError) as excinfo:
        run_backfill(
            backfill_sessions,
            backfill_model,
            dataset,
            origin=DataOrigin.HISTORICAL_TEST,
            limit=3,
        )
    assert str(batch_id) in str(excinfo.value)
    rows = _batch_rows(backfill_sessions, batch_id)
    assert len(rows) == 1  # zero duplicates
    row = _batch_registry_row(backfill_sessions, batch_id)
    assert row.status is BatchStatus.PENDING  # never a fake completion


def test_source_split_column_and_check_in_the_catalog(
    migrated_db_url: str, backfill_sessions: sessionmaker[Session]
) -> None:
    """The provenance column and its hex CHECK exist in the database, and
    a malformed digest is rejected by the final protection (ADR-0014)."""
    engine = create_engine(migrated_db_url)
    try:
        with Session(engine) as session:
            column = session.scalar(
                sa.text(
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_name = 'churn_predictions'"
                    " AND column_name = 'source_split_sha256'"
                )
            )
            assert column == "source_split_sha256"
            constraint = session.scalar(
                sa.text(
                    "SELECT conname FROM pg_constraint"
                    " WHERE conname = 'ck_churn_predictions_source_split_sha256_hex'"
                )
            )
            assert constraint == "ck_churn_predictions_source_split_sha256_hex"
    finally:
        engine.dispose()
    malformed = ChurnPrediction(
        customer_id=None,
        batch_id=None,
        model_version="v1",
        churn_probability=0.5,
        factors={},
        feature_snapshot={},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=DataOrigin.DEMO_BACKFILL,
        score_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_split_sha256="not-a-digest",
    )
    with pytest.raises(sa.exc.IntegrityError, match="source_split_sha256_hex"):
        with backfill_sessions() as session:
            session.add(malformed)
            session.commit()


def _batch_registry_row(maker: sessionmaker[Session], batch_id: uuid.UUID) -> Batch:
    with maker() as session:
        row = session.get(Batch, batch_id)
        assert row is not None
        return row


def test_backfill_registers_completed_batch_row(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """The FK demands the registry row (issue #18): born pending, it is
    completed with the run's honest counts only after every row
    committed — and a dry run persists nothing at all."""
    dataset = _dataset("registry")
    inspection = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=2,
        dry_run=True,
    )
    with backfill_sessions() as session:
        assert session.get(Batch, inspection.batch_id) is None
    result = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=2,
    )
    backfill_batches.append(result.batch_id)
    row = _batch_registry_row(backfill_sessions, result.batch_id)
    assert row.kind is BatchKind.BACKFILL
    assert row.status is BatchStatus.COMPLETED
    assert row.model_version == "v1"
    assert row.data_origin is DataOrigin.HISTORICAL_TEST
    assert row.total_items == 2 and row.processed_items == 2
    assert row.failed_items == 0
    split = split_dataset(dataset.frame, TEST_SEED)
    # The scored payload's digest (the frozen test split's customer set).
    assert row.payload_digest == split.test_meta.ids_sha256
    assert row.started_at is not None and row.finished_at is not None
    assert row.finished_at >= row.started_at


def test_pending_registry_row_from_crashed_run_is_reused(
    backfill_model: LoadedModel,
    backfill_sessions: sessionmaker[Session],
    backfill_batches: list[uuid.UUID],
) -> None:
    """A crash between the registry row and the first prediction leaves a
    ``pending`` row with zero predictions: a retry reuses it instead of
    breaking the PK on the deterministic id (the rerun guard only aborts
    once predictions exist) — and completion repairs a stale count."""
    dataset = _dataset("crashed")
    split = split_dataset(dataset.frame, TEST_SEED)
    batch_id = _expected_batch_id(
        backfill_model, dataset, DataOrigin.HISTORICAL_TEST, split.test_meta.ids_sha256
    )
    with backfill_sessions() as session:
        session.add(
            Batch(
                id=batch_id,
                kind=BatchKind.BACKFILL,
                model_version="v1",
                data_origin=DataOrigin.HISTORICAL_TEST,
                status=BatchStatus.PENDING,
                total_items=99,  # stale count from the crashed attempt
                # A real crashed row already knew the payload digest: the
                # creation happens with the run's identity in hand.
                payload_digest=split.test_meta.ids_sha256,
            )
        )
        session.commit()
    result = run_backfill(
        backfill_sessions,
        backfill_model,
        dataset,
        origin=DataOrigin.HISTORICAL_TEST,
        limit=3,
    )
    backfill_batches.append(result.batch_id)
    assert result.batch_id == batch_id
    row = _batch_registry_row(backfill_sessions, batch_id)
    assert row.status is BatchStatus.COMPLETED
    assert row.total_items == 3 and row.processed_items == 3
    assert row.payload_digest == split.test_meta.ids_sha256
