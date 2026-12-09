"""Batch scoring engine proofs (issue #18, D7–D12).

The engine runs against the real migrated PostgreSQL through the real
model gates and persistence services; candidates are synthetic
contract-shaped mappings injected by the test — the engine never
touches a dataset or the network (ADR-0016: acquisition is the
caller's job). Rows are cleaned up in FK order after each test.
"""

import hashlib
import json
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.models import (
    Batch,
    BatchItem,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    Customer,
    DataOrigin,
    JsonValue,
)
from app.schemas.explanation import factors_schema_digest
from app.schemas.features import feature_schema_digest
from app.services import batch_scoring
from app.services.batch_scoring import (
    SCORING_NAMESPACE,
    BatchCandidate,
    BatchReport,
    batch_payload_digest,
    run_scoring_batch,
)
from app.services.customers import register_customer
from app.services.errors import BatchConflictError, ConcurrencyConflictError
from app.services.model_loader import LoadedModel, load_active_model
from app.services.predictions import record_prediction
from app.services.scoring import score_customer
from tests.conftest import statement_capture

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


def _expected_batch_id(model_version: str, key: str) -> uuid.UUID:
    return uuid.uuid5(
        SCORING_NAMESPACE, f"predict-flow:scoring:{ORIGIN.value}:{model_version}:{key}"
    )


def _seed_current(
    maker: sessionmaker[Session], customer_id: uuid.UUID, *, score_at: datetime
) -> ChurnPrediction:
    """A prior current prediction for (customer, prospective origin)."""
    with maker() as session:
        return record_prediction(
            session,
            customer_id=customer_id,
            batch_id=None,
            model_version="v1",
            churn_probability=0.5,
            decision_threshold=0.5,
            risk_band="high",
            factors={},
            feature_snapshot={},
            feature_schema_version="1",
            feature_schema_digest=feature_schema_digest(),
            factors_schema_digest=factors_schema_digest(),
            data_origin=ORIGIN,
            score_at=score_at,
        )


def _customer_predictions(
    maker: sessionmaker[Session], customer_id: uuid.UUID
) -> Sequence[ChurnPrediction]:
    with maker() as session:
        return session.scalars(
            select(ChurnPrediction)
            .where(ChurnPrediction.customer_id == customer_id)
            .where(ChurnPrediction.data_origin == ORIGIN)
            .execution_options(populate_existing=True)
        ).all()


def _batch_row(maker: sessionmaker[Session], batch_id: uuid.UUID) -> Batch:
    with maker() as session:
        row = session.get(Batch, batch_id)
        assert row is not None
        return row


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


def test_happy_path_scores_activates_and_freezes_the_universe(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 1: create → score → activate → completed with honest
    counts, frozen items and the digest recorded on the row."""
    entries = _registered(batch_sessions, ["batch-000", "batch-001", "batch-002"])
    candidates = [_candidate(ext, cid) for ext, cid in entries]
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        candidates,
        origin=ORIGIN,
        batch_key="happy",
    )
    batch_cleanup.append(result.batch_id)
    assert result.batch_id == _expected_batch_id("v1", "happy")
    assert result.status is BatchStatus.COMPLETED
    assert result.total == 3 and result.processed == 3
    assert result.failed == [] and result.activated == 3
    assert result.duration >= timedelta(0)

    row = _batch_row(batch_sessions, result.batch_id)
    assert row.kind is BatchKind.SCORING
    assert row.model_version == "v1" and row.data_origin is ORIGIN
    assert row.total_items == 3 and row.processed_items == 3
    assert row.failed_items == 0
    assert row.started_at is not None and row.finished_at is not None
    assert row.payload_digest == batch_payload_digest(
        origin=ORIGIN,
        model_version="v1",
        customer_ids=[ext for ext, _ in entries],
    )
    items = _ledger(batch_sessions, result.batch_id)
    assert [(item.customer_id_ext, item.status) for item, _ in items] == [
        ("batch-000", BatchItemStatus.SCORED),
        ("batch-001", BatchItemStatus.SCORED),
        ("batch-002", BatchItemStatus.SCORED),
    ]
    for item, prediction in items:
        assert item.failure_reason is None and prediction is not None
        assert prediction.is_current is True
        assert (
            prediction.idempotency_key == f"batch:{result.batch_id}:{item.customer_id}"
        )
        assert prediction.batch_id == result.batch_id


def test_duplicate_candidates_are_rejected(
    batch_model: LoadedModel, batch_sessions: sessionmaker[Session]
) -> None:
    """The universe is a set: a duplicate identity is a caller bug and is
    rejected before anything is written (issue #18, D10)."""
    cid = uuid.uuid4()  # the rejection fires before any FK use
    with pytest.raises(ValueError, match="duplicate customer"):
        run_scoring_batch(
            batch_sessions,
            batch_model,
            [_candidate("dup-000", cid), _candidate("dup-000", cid)],
            origin=ORIGIN,
            batch_key="dup",
        )
    with batch_sessions() as session:
        assert session.get(Batch, _expected_batch_id("v1", "dup")) is None


def test_chunk_size_must_be_positive(
    batch_model: LoadedModel, batch_sessions: sessionmaker[Session]
) -> None:
    with pytest.raises(ValueError, match="chunk_size"):
        run_scoring_batch(
            batch_sessions,
            batch_model,
            [],
            origin=ORIGIN,
            batch_key="chunk-guard",
            chunk_size=0,
        )
    assert Settings().BATCH_CHUNK_SIZE == 200
    with pytest.raises(ValidationError):
        Settings(BATCH_CHUNK_SIZE=0)


def test_resumed_run_with_changed_universe_conflicts(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 2: the universe is frozen at creation — a resumed run
    with a grown payload conflicts and writes nothing (ADR-0014)."""
    entries = _registered(batch_sessions, ["digest-000", "digest-001"])
    first = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid) for ext, cid in entries],
        origin=ORIGIN,
        batch_key="digest",
    )
    batch_cleanup.append(first.batch_id)
    row = _batch_row(batch_sessions, first.batch_id)
    before_count = len(_ledger(batch_sessions, first.batch_id))
    before_updated = row.updated_at

    grown_exts = [ext for ext, _ in entries] + ["digest-002"]
    grown = [
        _candidate(ext, uuid.uuid4())  # the conflict fires before any FK use
        for ext in grown_exts
    ]
    with pytest.raises(BatchConflictError, match="different payload"):
        run_scoring_batch(
            batch_sessions,
            batch_model,
            grown,
            origin=ORIGIN,
            batch_key="digest",
        )
    after = _batch_row(batch_sessions, first.batch_id)
    assert after.updated_at == before_updated
    assert len(_ledger(batch_sessions, first.batch_id)) == before_count


def test_completed_batch_replays_without_writes(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 5: a completed batch re-run with the same payload is a
    replay of the recorded state — same report, zero writes."""
    entries = _registered(batch_sessions, ["replay-000", "replay-001"])
    first = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid) for ext, cid in entries],
        origin=ORIGIN,
        batch_key="replay",
    )
    batch_cleanup.append(first.batch_id)
    row = _batch_row(batch_sessions, first.batch_id)
    before_ledger = len(_ledger(batch_sessions, first.batch_id))
    before_predictions = sum(
        len(_customer_predictions(batch_sessions, cid)) for _, cid in entries
    )

    replay = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid) for ext, cid in entries],
        origin=ORIGIN,
        batch_key="replay",
    )
    # the recorded state replays identically; only the wall time of the
    # invocation itself is the replay's own
    assert replay.batch_id == first.batch_id
    assert replay.status is first.status
    assert (replay.total, replay.processed, replay.failed, replay.activated) == (
        first.total,
        first.processed,
        first.failed,
        first.activated,
    )
    assert replay.duration >= timedelta(0)
    after = _batch_row(batch_sessions, first.batch_id)
    assert after.updated_at == row.updated_at
    assert after.finished_at == row.finished_at
    assert len(_ledger(batch_sessions, first.batch_id)) == before_ledger
    assert (
        sum(len(_customer_predictions(batch_sessions, cid)) for _, cid in entries)
        == before_predictions
    )


def test_resume_retries_only_failed_items_then_activates(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 3: an injected scoring failure marks one item failed and
    the batch failed without activating; the clean retry re-scores only
    the retryable items, never duplicates, then completes and activates."""
    entries = _registered(batch_sessions, ["retry-000", "retry-001", "retry-002"])
    victim = "retry-001"
    candidates = [
        _candidate(ext, cid, gender="Male" if ext == victim else "Female")
        for ext, cid in entries
    ]

    original_proba = LoadedModel.predict_proba

    def failing(self: LoadedModel, features: Mapping[str, object]) -> float:
        if features.get("gender") == "Male":
            raise ValueError("injected scoring failure")
        return original_proba(self, features)

    monkeypatch.setattr(LoadedModel, "predict_proba", failing)
    first = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="retry"
    )
    batch_cleanup.append(first.batch_id)
    monkeypatch.undo()
    assert first.status is BatchStatus.FAILED
    assert first.processed == 2 and first.activated == 0
    assert first.failed == [(victim, "injected scoring failure")]
    ledger = _ledger(batch_sessions, first.batch_id)
    scored_before = {
        item.churn_prediction_id
        for item, _ in ledger
        if item.status is BatchItemStatus.SCORED
    }
    assert len(scored_before) == 2
    assert all(
        prediction is not None and not prediction.is_current
        for item, prediction in ledger
        if item.customer_id_ext != victim
    )

    final = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="retry"
    )
    assert final.status is BatchStatus.COMPLETED
    assert final.processed == 3 and final.failed == [] and final.activated == 3
    ledger = _ledger(batch_sessions, first.batch_id)
    assert all(item.status is BatchItemStatus.SCORED for item, _ in ledger)
    # zero duplicates: the two earlier predictions are the same rows, and
    # exactly one prediction exists per customer
    kept = {
        item.churn_prediction_id for item, _ in ledger if item.customer_id_ext != victim
    }
    assert kept == scored_before
    for _, cid in entries:
        assert len(_customer_predictions(batch_sessions, cid)) == 1
        assert all(
            prediction.is_current
            for prediction in _customer_predictions(batch_sessions, cid)
        )


def test_missing_feature_fails_item_and_keeps_prior_currents(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 4: a candidate without a required feature fails its item
    (not the batch machinery), the run activates nothing — prior vigências
    stay intact — and the clean retry completes and activates."""
    entries = _registered(batch_sessions, ["missing-000", "missing-001"])
    prior = [
        _seed_current(batch_sessions, cid, score_at=datetime(2026, 1, 1, tzinfo=UTC))
        for _, cid in entries
    ]
    candidates = [
        _candidate(ext, cid, drop="tenure" if ext == "missing-000" else None)
        for ext, cid in entries
    ]
    first = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="missing"
    )
    batch_cleanup.append(first.batch_id)
    assert first.status is BatchStatus.FAILED
    assert first.failed == [
        ("missing-000", "prediction input is missing contract features: ['tenure']")
    ]
    # the previous current predictions are untouched: a failed run
    # activates nothing, not even a partial set
    with batch_sessions() as session:
        for row in prior:
            reloaded = session.get(ChurnPrediction, row.id)
            assert reloaded is not None and reloaded.is_current is True

    # the clean retry carries the repaired payload: the digest covers
    # the customer universe (identical), so the resume scores the fixed
    # feature and the failed item lands
    fixed = [_candidate(ext, cid) for ext, cid in entries]
    final = run_scoring_batch(
        batch_sessions, batch_model, fixed, origin=ORIGIN, batch_key="missing"
    )
    assert final.status is BatchStatus.COMPLETED and final.activated == 2
    for _, cid in entries:
        predictions = _customer_predictions(batch_sessions, cid)
        assert len(predictions) == 2  # prior + batch row
        assert sum(prediction.is_current for prediction in predictions) == 1
        current = next(p for p in predictions if p.is_current)
        assert current.batch_id == first.batch_id


def test_idempotency_key_binds_batch_and_customer(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 7: the item key is (batch, customer) — two customers of
    the same batch produce two predictions, and each item anchors its
    own customer's row, not its neighbor's."""
    entries = _registered(batch_sessions, ["key-000", "key-001"])
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid) for ext, cid in entries],
        origin=ORIGIN,
        batch_key="keys",
    )
    batch_cleanup.append(result.batch_id)
    items = _ledger(batch_sessions, result.batch_id)
    assert len(items) == 2
    keys = set()
    for item, prediction in items:
        assert prediction is not None
        assert prediction.customer_id == item.customer_id
        keys.add(prediction.idempotency_key)
    assert keys == {f"batch:{result.batch_id}:{cid}" for _, cid in entries}


def test_item_count_and_failure_parity_checks_are_enforced(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
    migrated_db_url: str,
) -> None:
    """Criterion 8: both D7 CHECKs exist in the catalog and a direct SQL
    violation is rejected by the database on both sides of the parity."""
    ext, cid = _registered(batch_sessions, ["check-000"])[0]
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid)],
        origin=ORIGIN,
        batch_key="checks",
    )
    batch_cleanup.append(result.batch_id)
    engine = create_engine(migrated_db_url)
    try:
        with Session(engine) as session:
            names = set(
                session.scalars(
                    sa.text(
                        "SELECT conname FROM pg_constraint WHERE conname IN"
                        " ('ck_batches_item_counts', 'ck_batch_items_failure_parity')"
                    )
                ).all()
            )
            assert names == {
                "ck_batches_item_counts",
                "ck_batch_items_failure_parity",
            }
            batch = session.get(Batch, result.batch_id)
            assert batch is not None
            item = session.scalar(
                select(BatchItem).where(BatchItem.batch_id == result.batch_id)
            )
            assert item is not None
            with pytest.raises(IntegrityError, match="ck_batches_item_counts"):
                batch.total_items = batch.processed_items + batch.failed_items - 1
                session.commit()
            session.rollback()
            with pytest.raises(IntegrityError, match="ck_batch_items_failure_parity"):
                item.failure_reason = "reason without a failure"
                session.commit()
            session.rollback()
            with pytest.raises(IntegrityError, match="ck_batch_items_failure_parity"):
                item.status = BatchItemStatus.FAILED
                session.commit()
            session.rollback()
    finally:
        engine.dispose()


def test_payload_digest_is_the_versioned_canonical_form() -> None:
    """The digest pins the versioned canonical payload shape: the expected
    hex is rebuilt independently, so a dropped field, a reordered set or
    an unsorted universe moves the digest and fails here."""
    digest = batch_payload_digest(
        origin=ORIGIN, model_version="v1", customer_ids=["b", "a"]
    )
    payload = {
        "customer_ids": ["a", "b"],  # sorted: candidate order never moves it
        "hash_version": 1,
        "model_version": "v1",
        "origin": "prospective",
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    assert digest == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    # any semantic difference — universe, version or origin — moves it
    assert (
        batch_payload_digest(origin=ORIGIN, model_version="v1", customer_ids=["a"])
        != digest
    )
    assert (
        batch_payload_digest(origin=ORIGIN, model_version="v2", customer_ids=["a", "b"])
        != digest
    )
    assert (
        batch_payload_digest(
            origin=DataOrigin.HISTORICAL_TEST,
            model_version="v1",
            customer_ids=["a", "b"],
        )
        != digest
    )


def test_score_customer_uses_the_manifest_threshold(batch_model: LoadedModel) -> None:
    """Criterion 9: one scoring path — probability in range, threshold
    straight from the manifest, band derived from the pair, explanation
    bound to the model version."""
    scored = score_customer(batch_model, _features())
    assert 0.0 <= scored.probability <= 1.0
    assert scored.threshold == batch_model.manifest.model.threshold.value
    assert scored.risk_band == (
        "high" if scored.probability >= scored.threshold else "low"
    )
    assert scored.explanation.model_version == batch_model.model_version
    assert scored.explanation.factors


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
        assert prediction.outcome_window_end - prediction.score_at == timedelta(days=90)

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
        assert prediction.outcome_window_end - prediction.score_at == timedelta(days=7)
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


def test_resume_scores_only_the_retryable_items(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resume re-scores exactly the pending/failed ledger items: a
    scored item keeps its committed row without re-running the scorer.
    The deterministic item key makes a re-scored row a self-heal no-op,
    but the wasted scoring work is observable — and here it is none."""
    entries = _registered(batch_sessions, ["scope-000", "scope-001"])
    candidates = [
        _candidate(ext, cid, gender="Male" if ext == "scope-000" else "Female")
        for ext, cid in entries
    ]
    original_proba = LoadedModel.predict_proba

    def failing(self: LoadedModel, features: Mapping[str, object]) -> float:
        if features.get("gender") == "Male":
            raise ValueError("injected scoring failure")
        return original_proba(self, features)

    monkeypatch.setattr(LoadedModel, "predict_proba", failing)
    first = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="scope"
    )
    batch_cleanup.append(first.batch_id)
    monkeypatch.undo()
    assert first.status is BatchStatus.FAILED

    calls: list[str] = []

    def counting(self: LoadedModel, features: Mapping[str, object]) -> float:
        calls.append(str(features.get("gender")))
        return original_proba(self, features)

    monkeypatch.setattr(LoadedModel, "predict_proba", counting)
    final = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="scope"
    )
    monkeypatch.undo()
    assert final.status is BatchStatus.COMPLETED
    # the failed item re-scored (its gender marker); the scored one did
    # not — its row was reused untouched
    assert calls == ["Male"]


def test_activation_never_touches_other_origins(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """A batch's activation is scoped to its own (customer, origin): a
    current prediction of the SAME customer in another origin keeps the
    marker (ADR-0006 — origins are explicit and never mixed; ADR-0015 —
    the scored history stays intact). Mutant M19: without the
    ``data_origin`` filter in the deactivation UPDATE, the batch steals
    the current marker from the historical row."""
    ext, cid = _registered(batch_sessions, ["xorigin-000"])[0]
    with batch_sessions() as session:
        prior = record_prediction(
            session,
            customer_id=cid,
            batch_id=None,
            model_version="v1",
            churn_probability=0.5,
            decision_threshold=0.5,
            risk_band="high",
            factors={},
            feature_snapshot={},
            feature_schema_version="1",
            feature_schema_digest=feature_schema_digest(),
            factors_schema_digest=factors_schema_digest(),
            data_origin=DataOrigin.HISTORICAL_TEST,
            score_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    result = run_scoring_batch(
        batch_sessions,
        batch_model,
        [_candidate(ext, cid)],
        origin=ORIGIN,
        batch_key="xorigin",
    )
    batch_cleanup.append(result.batch_id)
    assert result.status is BatchStatus.COMPLETED
    assert result.activated == 1
    # the historical current row is reloaded and still current
    with batch_sessions() as session:
        historical = session.get(ChurnPrediction, prior.id)
        assert historical is not None
        assert historical.is_current is True
    # the new prospective current anchors to this batch
    for _, prediction in _ledger(batch_sessions, result.batch_id):
        assert prediction is not None
        assert prediction.is_current is True
        assert prediction.batch_id == result.batch_id


def test_concurrent_batches_arbitrated_by_the_current_constraint(
    migrated_db_url: str,
    batch_model: LoadedModel,
    batch_cleanup: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 6a: two batches racing to activate the same customer —
    the partial unique index arbitrates, the loser conflicts and its
    batch never reports completion; both predictions stay in history."""
    engine = create_engine(migrated_db_url)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        ext, cid = _registered(factory, ["race-000"])[0]
        candidate = _candidate(ext, cid)
        batch_ids = [_expected_batch_id("v1", key) for key in ("race-a", "race-b")]
        batch_cleanup.extend(batch_ids)
        barrier = threading.Barrier(2)
        real_activate = batch_scoring._activate

        def barrier_activate(
            session: Session, origin: DataOrigin, items: Sequence[BatchItem]
        ) -> None:
            # Rendezvous inside both activation transactions, before the
            # UPDATE that inserts into the partial unique index (lesson
            # from #55/#56: the conflicting statement must run after the
            # barrier, or the index wait deadlocks against it).
            barrier.wait(timeout=10)
            real_activate(session, origin, items)

        monkeypatch.setattr("app.services.batch_scoring._activate", barrier_activate)

        def run(key: str) -> object:
            return run_scoring_batch(
                factory, batch_model, [candidate], origin=ORIGIN, batch_key=key
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, "race-a"), pool.submit(run, "race-b")]
            outcomes: list[object] = []
            for future in futures:
                try:
                    outcomes.append(future.result())
                except ConcurrencyConflictError as exc:
                    outcomes.append(exc)
        reports = [o for o in outcomes if isinstance(o, BatchReport)]
        conflicts = [o for o in outcomes if isinstance(o, ConcurrencyConflictError)]
        assert len(reports) == 1 and len(conflicts) == 1
        winner_id = reports[0].batch_id
        assert reports[0].status is BatchStatus.COMPLETED
        predictions = _customer_predictions(factory, cid)
        assert len(predictions) == 2  # both rows persist in history
        assert sum(p.is_current for p in predictions) == 1
        statuses = {
            batch_id: _batch_row(factory, batch_id).status for batch_id in batch_ids
        }
        assert statuses[winner_id] is BatchStatus.COMPLETED
        assert any(status is not BatchStatus.COMPLETED for status in statuses.values())
    finally:
        engine.dispose()


def test_sequential_batches_activate_benign(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    batch_cleanup: list[uuid.UUID],
) -> None:
    """Criterion 6b: sequential batches over the same customers complete
    both runs — full history, exactly one current each, and a control
    customer outside the batch keeps its current row."""
    entries = _registered(batch_sessions, ["benign-000", "benign-001"])
    _, control_cid = _registered(batch_sessions, ["benign-ctrl"])[0]
    control = _seed_current(
        batch_sessions, control_cid, score_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    candidates = [_candidate(ext, cid) for ext, cid in entries]
    first = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="benign-a"
    )
    second = run_scoring_batch(
        batch_sessions, batch_model, candidates, origin=ORIGIN, batch_key="benign-b"
    )
    batch_cleanup.extend([first.batch_id, second.batch_id])
    assert first.status is BatchStatus.COMPLETED
    assert second.status is BatchStatus.COMPLETED
    for _, cid in entries:
        predictions = _customer_predictions(batch_sessions, cid)
        assert len(predictions) == 2  # full history, one per batch
        assert sum(p.is_current for p in predictions) == 1
        current = next(p for p in predictions if p.is_current)
        assert current.batch_id == second.batch_id
    with batch_sessions() as session:
        reloaded = session.get(ChurnPrediction, control.id)
        assert reloaded is not None and reloaded.is_current is True
    # the control has no ledger item, so the fixture cannot capture it —
    # the test removes its own rows (prediction, then identity)
    with batch_sessions() as session:
        anchored = session.get(ChurnPrediction, control.id)
        assert anchored is not None
        session.delete(anchored)
        identity = session.get(Customer, control_cid)
        assert identity is not None
        session.delete(identity)
        session.commit()


def test_batch_demotion_and_report_compile_the_bare_column(
    batch_model: LoadedModel,
    batch_sessions: sessionmaker[Session],
    migrated_db_url: str,
    batch_cleanup: list[uuid.UUID],
) -> None:
    """The batch write path keeps the bare ``is_current`` column (issue #71):
    the ``_activate`` demotion targets exactly the predicate the partial
    unique index proves and the ``_report`` count is uniform with it — no
    statement of the run compiles ``IS true``. A customer with a prior
    current prediction (seeded outside the window, on its own engine as in
    the HTTP captures) is scored once: the run demotes the prior through
    the per-item record and the set-based activation, then reports one
    activation."""
    ext, customer_id = _registered(batch_sessions, ["bare-000"])[0]
    _seed_current(batch_sessions, customer_id, score_at=datetime.now(UTC))
    engine = create_engine(migrated_db_url)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with statement_capture(engine) as capture:
            result = run_scoring_batch(
                maker,
                batch_model,
                [_candidate(ext, customer_id)],
                origin=ORIGIN,
                batch_key="bare",
            )
        batch_cleanup.append(result.batch_id)
        assert result.status is BatchStatus.COMPLETED
        assert result.activated == 1  # the prior was demoted, the new is current
        updates = [
            s for s in capture.statements if s.startswith("UPDATE churn_predictions")
        ]
        demotions = [s for s in updates if "NOT IN" in s]
        assert len(demotions) == 1
        assert "AND churn_predictions.is_current" in demotions[0]
        counts = [s for s in capture.statements if s.startswith("SELECT count(")]
        assert len(counts) == 1
        assert "AND churn_predictions.is_current" in counts[0]
        assert "IS true" not in capture.joined()
        assert "IS false" not in capture.joined()
    finally:
        engine.dispose()
