"""Scoring batch CLI proofs (issue #18, D15–D18).

The CLI is exercised in-process through ``main(argv)`` — real exit
codes, real stdout/stderr — against the real migrated PostgreSQL with
the real published model: the ``SessionLocal`` binding is repointed to
the throwaway database and settings come from the environment like in
production (the env→settings→behavior wiring is itself under test).
Snapshots and customers are seeded through the same services
production uses; committed rows are cleaned in FK order after each
test. The abrupt-interruption proof injects the crash in window A
(after the prediction committed, before its ledger mark) with a
target-string patch on the engine's own binding (lesson of #9); the
real SIGKILL is live validation, not a suite test (D18).
"""

import uuid
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.cli import batch as cli_batch
from app.core.config import get_settings
from app.models import (
    Batch,
    BatchItem,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    Customer,
    CustomerService,
    DataOrigin,
    JsonValue,
)
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.schemas.explanation import factors_schema_digest
from app.schemas.features import FEATURE_SCHEMA_VERSION, feature_schema_digest
from app.services import batch_scoring
from app.services.batch_scoring import (
    BatchCandidate,
    batch_payload_digest,
)
from app.services.customers import register_customer, upsert_service_snapshot
from app.services.model_loader import LoadedModel
from app.services.predictions import record_prediction

ORIGIN = DataOrigin.PROSPECTIVE

# Independent recomputation source: the literal namespace and name
# format, not the module's constant — a changed namespace or uuid5 input
# must break the expected identity.
_EXPECTED_NAMESPACE = uuid.UUID("7e2b4d9a-1c6f-4a3e-9b8d-2f5c6e7a4b13")


class InterruptedRunError(Exception):
    """Simulated abrupt interruption raised from window A."""


class Configure(Protocol):
    """The ``cli_env`` fixture's callable: point settings at one version."""

    def __call__(self, *, model_version: str = "v1") -> None: ...


def _expected_batch_id(origin: DataOrigin, model_version: str, key: str) -> uuid.UUID:
    return uuid.uuid5(
        _EXPECTED_NAMESPACE,
        f"predict-flow:scoring:{origin.value}:{model_version}:{key}",
    )


def _attributes(
    *,
    drop: str | None = None,
    overrides: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """A contract-shaped snapshot with typed JSON values (D13)."""
    features: dict[str, JsonValue] = {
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
    if drop is not None:
        del features[drop]
    if overrides is not None:
        features.update(overrides)
    return features


def _seed_customer(
    maker: sessionmaker[Session],
    ext: str,
    attributes: dict[str, JsonValue],
    *,
    origin: DataOrigin = ORIGIN,
) -> uuid.UUID:
    """Register the identity and seed its current feature_snapshot."""
    with maker() as session:
        customer = register_customer(session, ext)
        upsert_service_snapshot(
            session,
            customer_id=customer.id,
            data_origin=origin,
            service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
            attributes=attributes,
        )
        return customer.id


def _seed_prior_current(
    maker: sessionmaker[Session], customer_id: uuid.UUID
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
            feature_schema_version=FEATURE_SCHEMA_VERSION,
            feature_schema_digest=feature_schema_digest(),
            factors_schema_digest=factors_schema_digest(),
            data_origin=ORIGIN,
            score_at=datetime.now(UTC),
        )


def _register_only(maker: sessionmaker[Session], ext: str) -> uuid.UUID:
    """A registered identity with no feature_snapshot: outside the
    batch universe by construction (the join needs a snapshot)."""
    with maker() as session:
        return register_customer(session, ext).id


def _batch_row(maker: sessionmaker[Session], batch_id: uuid.UUID) -> Batch:
    with maker() as session:
        row = session.get(Batch, batch_id)
        assert row is not None
        return row


def _exists_batch(maker: sessionmaker[Session], batch_id: uuid.UUID) -> bool:
    with maker() as session:
        return session.get(Batch, batch_id) is not None


def _items(maker: sessionmaker[Session], batch_id: uuid.UUID) -> list[BatchItem]:
    with maker() as session:
        return list(
            session.scalars(
                select(BatchItem)
                .where(BatchItem.batch_id == batch_id)
                .order_by(BatchItem.customer_id_ext)
            ).all()
        )


def _batch_predictions(
    maker: sessionmaker[Session], batch_id: uuid.UUID
) -> list[ChurnPrediction]:
    with maker() as session:
        return list(
            session.scalars(
                select(ChurnPrediction)
                .where(ChurnPrediction.batch_id == batch_id)
                .order_by(ChurnPrediction.customer_id)
            ).all()
        )


def _current(
    maker: sessionmaker[Session], customer_id: uuid.UUID
) -> ChurnPrediction | None:
    """The current projection row for (customer, batch origin), if any."""
    with maker() as session:
        return session.scalar(
            select(ChurnPrediction).where(
                ChurnPrediction.customer_id == customer_id,
                ChurnPrediction.data_origin == ORIGIN,
                ChurnPrediction.is_current.is_(True),
            )
        )


def _row_counts(maker: sessionmaker[Session], batch_id: uuid.UUID) -> tuple[int, int]:
    """Ledger and prediction row counts anchored to one batch id."""
    with maker() as session:
        items = session.scalar(
            select(func.count())
            .select_from(BatchItem)
            .where(BatchItem.batch_id == batch_id)
        )
        predictions = session.scalar(
            select(func.count())
            .select_from(ChurnPrediction)
            .where(ChurnPrediction.batch_id == batch_id)
        )
        return items or 0, predictions or 0


@pytest.fixture
def cli_env(
    published_models_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Configure]:
    """Point settings at the published models like production env does."""

    def configure(*, model_version: str = "v1") -> None:
        monkeypatch.setenv("MODEL_PATH", str(published_models_dir))
        monkeypatch.setenv("MODEL_VERSION", model_version)
        monkeypatch.delenv("MODEL_REGISTRY_PATH", raising=False)
        get_settings.cache_clear()

    try:
        yield configure
    finally:
        get_settings.cache_clear()


@pytest.fixture
def cli_sessions(migrated_db_url: str) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(migrated_db_url)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield maker
    finally:
        engine.dispose()


@pytest.fixture
def cli_db(
    cli_sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> sessionmaker[Session]:
    """Repoint the CLI's SessionLocal binding to the throwaway database."""
    monkeypatch.setattr("app.cli.batch.SessionLocal", cli_sessions)
    return cli_sessions


class Cleanup:
    """Committed rows of one CLI test, deleted in FK order afterwards."""

    def __init__(self) -> None:
        self.batches: list[uuid.UUID] = []
        self.customers: list[uuid.UUID] = []


@pytest.fixture
def cli_cleanup(migrated_db_url: str) -> Iterator[Cleanup]:
    cleanup = Cleanup()
    try:
        yield cleanup
    finally:
        engine = create_engine(migrated_db_url)
        try:
            with Session(engine) as session:
                customer_ids = set(cleanup.customers)
                if cleanup.batches:
                    customer_ids.update(
                        session.scalars(
                            select(BatchItem.customer_id).where(
                                BatchItem.batch_id.in_(cleanup.batches)
                            )
                        ).all()
                    )
                if customer_ids:
                    session.execute(
                        sa.delete(BatchItem).where(
                            BatchItem.customer_id.in_(customer_ids)
                        )
                    )
                    session.execute(
                        sa.delete(ChurnPrediction).where(
                            ChurnPrediction.customer_id.in_(customer_ids)
                        )
                    )
                    session.execute(
                        sa.delete(CustomerService).where(
                            CustomerService.customer_id.in_(customer_ids)
                        )
                    )
                    session.execute(
                        sa.delete(Customer).where(Customer.id.in_(customer_ids))
                    )
                if cleanup.batches:
                    session.execute(
                        sa.delete(Batch).where(Batch.id.in_(cleanup.batches))
                    )
                session.commit()
        finally:
            engine.dispose()


def test_cli_scores_universe_to_completion(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Happy path (prova 2): exit 0, batch completed with the printed
    identity, predictions activated only at completion — the prior
    current of the batch's customers is superseded, the outsider's is
    untouched."""
    cli_env()
    exts = ["cli-000", "cli-001"]
    ids = {ext: _seed_customer(cli_db, ext, _attributes()) for ext in exts}
    prior = _seed_prior_current(cli_db, ids["cli-000"])
    outsider_id = _register_only(cli_db, "cli-out-000")
    outsider_prior = _seed_prior_current(cli_db, outsider_id)
    key = "cli-happy"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    cli_cleanup.customers.append(outsider_id)
    argv = ["--batch-key", key, "--origin", ORIGIN.value]

    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert "batch completed" in out
    assert f"batch_id={batch_id}" in out
    assert "items: 2/2 scored, 0 failed, 2 activated" in out
    assert "duration:" in out

    row = _batch_row(cli_db, batch_id)
    assert row.id == batch_id
    assert row.kind is BatchKind.SCORING
    assert row.status is BatchStatus.COMPLETED
    assert row.data_origin is ORIGIN
    assert row.model_version == "v1"
    assert row.payload_digest == batch_payload_digest(
        origin=ORIGIN, model_version="v1", customer_ids=sorted(exts)
    )
    items = _items(cli_db, batch_id)
    assert {item.customer_id_ext for item in items} == set(exts)
    assert all(item.status is BatchItemStatus.SCORED for item in items)
    predictions = _batch_predictions(cli_db, batch_id)
    assert len(predictions) == 2
    for prediction in predictions:
        assert prediction.is_current is True
        assert prediction.feature_snapshot == _attributes()
    # activation superseded only the batch's own customers' currencies
    current = _current(cli_db, ids["cli-000"])
    assert current is not None
    assert current.batch_id == batch_id
    with cli_db() as session:
        prior_now = session.get(ChurnPrediction, prior.id)
        assert prior_now is not None
        assert prior_now.is_current is False
        outsider_now = session.get(ChurnPrediction, outsider_prior.id)
        assert outsider_now is not None
        assert outsider_now.is_current is True


def test_cli_replay_of_completed_batch_writes_nothing(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Replay of a ``completed`` batch (prova 2): exit 0, the report is
    derived from the recorded state and nothing is written — the ledger
    and prediction counts and the row's ``finished_at`` do not move."""
    cli_env()
    exts = ["cli-rp-000", "cli-rp-001"]
    ids = {ext: _seed_customer(cli_db, ext, _attributes()) for ext in exts}
    key = "cli-replay"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    argv = ["--batch-key", key]

    assert cli_batch.main(argv) == 0
    items_before, predictions_before = _row_counts(cli_db, batch_id)
    finished_first = _batch_row(cli_db, batch_id).finished_at

    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert out.count("batch completed") == 2
    assert "items: 2/2 scored, 0 failed, 2 activated" in out
    items_after, predictions_after = _row_counts(cli_db, batch_id)
    assert items_after == items_before == 2
    assert predictions_after == predictions_before == 2
    assert _batch_row(cli_db, batch_id).finished_at == finished_first


def test_cli_resume_with_changed_universe_conflicts(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A grown universe on a resume (prova 2): the digest diverges from
    the recorded payload — exit 2 with the domain message, nothing
    written (ADR-0014; a changed universe needs a new batch key)."""
    cli_env()
    exts = ["cli-cf-000", "cli-cf-001"]
    ids = {ext: _seed_customer(cli_db, ext, _attributes()) for ext in exts}
    key = "cli-conflict"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    argv = ["--batch-key", key]

    assert cli_batch.main(argv) == 0
    grown_id = _seed_customer(cli_db, "cli-cf-002", _attributes())
    cli_cleanup.customers.append(grown_id)

    assert cli_batch.main(argv) == 2
    err = capsys.readouterr().err
    assert "batch aborted" in err
    assert "different payload" in err
    items_after, predictions_after = _row_counts(cli_db, batch_id)
    assert items_after == predictions_after == 2
    row = _batch_row(cli_db, batch_id)
    assert row.status is BatchStatus.COMPLETED
    assert row.total_items == 2


def test_cli_missing_batch_key_is_usage_error(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
) -> None:
    """argparse usage error (prova 7): ``--batch-key`` is required and
    the usage failure exits 2 (D16)."""
    cli_env()
    with pytest.raises(SystemExit) as excinfo:
        cli_batch.main([])
    assert excinfo.value.code == 2


def test_cli_model_load_failure_is_usage_error(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Model activation failure (prova 2): exit 2 with the classified
    message and nothing persisted — no batch row is created."""
    cli_env()
    monkeypatch.setenv("MODEL_PATH", "/nonexistent-models-root")
    get_settings.cache_clear()
    seeded = _seed_customer(cli_db, "cli-load-000", _attributes())
    cli_cleanup.customers.append(seeded)
    key = "cli-loadfail"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)

    assert cli_batch.main(["--batch-key", key]) == 2
    err = capsys.readouterr().err
    assert "batch aborted" in err
    assert _exists_batch(cli_db, batch_id) is False


def test_cli_incomplete_item_fails_and_resumes_after_fix(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Item without a required feature (prova 3): the loader's reason
    becomes a ledger fact, the run ends ``failed`` (exit 3), nothing is
    activated; after the snapshot is corrected the same command resumes
    the failed item and completes with activation."""
    cli_env()
    ids = {
        "cli-inc-000": _seed_customer(cli_db, "cli-inc-000", _attributes()),
        "cli-inc-001": _seed_customer(
            cli_db, "cli-inc-001", _attributes(drop="tenure")
        ),
    }
    priors = {ext: _seed_prior_current(cli_db, cid) for ext, cid in ids.items()}
    key = "cli-incomplete"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    argv = ["--batch-key", key]

    assert cli_batch.main(argv) == 3
    out = capsys.readouterr().out
    assert "batch failed" in out
    assert "items: 1/2 scored, 1 failed, 0 activated" in out
    assert "failed customer=cli-inc-001" in out
    assert "missing contract features" in out
    row = _batch_row(cli_db, batch_id)
    assert row.status is BatchStatus.FAILED
    for ext, prior in priors.items():
        current = _current(cli_db, ids[ext])
        assert current is not None
        assert current.id == prior.id  # prior currency intact

    _seed_customer(cli_db, "cli-inc-001", _attributes())  # corrected snapshot
    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert "batch completed" in out
    assert "items: 2/2 scored, 0 failed, 2 activated" in out
    for cid in ids.values():
        current = _current(cli_db, cid)
        assert current is not None
        assert current.batch_id == batch_id


def test_cli_invalid_value_interrupts_write_path_and_resumes(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Write-path failure (prova 4, measured): a boolean MonthlyCharges
    scores — the transform coerces it — but the generated column cast
    rejects it with DataError. Exit 4 with the classified message: the
    batch row stays ``scoring``, the earlier item is marked scored
    without activation, and the same command resumes after the snapshot
    is corrected."""
    cli_env()
    ids = {
        "cli-err-000": _seed_customer(cli_db, "cli-err-000", _attributes()),
        "cli-err-001": _seed_customer(
            cli_db, "cli-err-001", _attributes(overrides={"MonthlyCharges": True})
        ),
    }
    priors = {ext: _seed_prior_current(cli_db, cid) for ext, cid in ids.items()}
    key = "cli-dataerror"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    argv = ["--batch-key", key]

    assert cli_batch.main(argv) == 4
    err = capsys.readouterr().err
    assert "batch interrupted by a database error" in err
    assert "Re-running the SAME command" in err
    assert "keeps its batch row in 'scoring'" in err
    row = _batch_row(cli_db, batch_id)
    assert row.status is BatchStatus.SCORING
    items = {item.customer_id_ext: item for item in _items(cli_db, batch_id)}
    assert items["cli-err-000"].status is BatchItemStatus.SCORED
    assert items["cli-err-001"].status is BatchItemStatus.PENDING
    for ext, prior in priors.items():
        current = _current(cli_db, ids[ext])
        assert current is not None
        assert current.id == prior.id  # no premature activation

    _seed_customer(cli_db, "cli-err-001", _attributes())  # corrected snapshot
    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert "batch completed" in out
    assert "items: 2/2 scored, 0 failed, 2 activated" in out
    for cid in ids.values():
        current = _current(cli_db, cid)
        assert current is not None
        assert current.batch_id == batch_id


def test_cli_numeric_string_attribute_scores_and_completes(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Measured reality of the transform (prova 4 companion): a numeric
    string like \"89.5\" scores — the pipeline coerces it — and the
    generated column casts the stored text to numeric, so the batch
    completes with exit 0. The typed-values convention (D13) is contract
    honesty, not a runtime guarantee."""
    cli_env()
    seeded = _seed_customer(
        cli_db, "cli-str-000", _attributes(overrides={"MonthlyCharges": "89.5"})
    )
    key = "cli-numeric-string"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.append(seeded)

    assert cli_batch.main(["--batch-key", key]) == 0
    out = capsys.readouterr().out
    assert "batch completed" in out
    row = _batch_row(cli_db, batch_id)
    assert row.status is BatchStatus.COMPLETED
    (prediction,) = _batch_predictions(cli_db, batch_id)
    assert prediction.monthly_charges == Decimal("89.5")


def test_cli_dry_run_persists_nothing_and_matches_real_identity(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Dry-run (prova 5, D17): the model is loaded and the batch
    identity is computed and printed — id and digest derived from the
    loaded artifact — with zero persistence; the real run with the same
    key lands exactly on the printed identity."""
    cli_env()
    exts = ["cli-dr-000", "cli-dr-001"]
    ids = {ext: _seed_customer(cli_db, ext, _attributes()) for ext in exts}
    key = "cli-dryrun"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    expected_digest = batch_payload_digest(
        origin=ORIGIN, model_version="v1", customer_ids=sorted(exts)
    )
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())

    assert cli_batch.main(["--batch-key", key, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"batch_id={batch_id}" in out
    assert f"digest={expected_digest}" in out
    assert "universe: 2 candidates" in out
    assert "nothing was persisted" in out
    with cli_db() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(Batch).where(Batch.id == batch_id)
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(BatchItem)
                .where(BatchItem.batch_id == batch_id)
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(ChurnPrediction)
                .where(ChurnPrediction.customer_id.in_(list(ids.values())))
            )
            == 0
        )

    assert cli_batch.main(["--batch-key", key]) == 0
    row = _batch_row(cli_db, batch_id)
    assert row.id == batch_id
    assert row.payload_digest == expected_digest


def test_cli_origin_flag_selects_the_universe_and_labels_rows(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--origin`` wiring (prova 2/7): the flag selects the universe of
    that origin only and labels every recorded row with it — a
    prospective snapshot never leaks into a demo_backfill batch."""
    cli_env()
    demo_id = _seed_customer(
        cli_db, "cli-og-000", _attributes(), origin=DataOrigin.DEMO_BACKFILL
    )
    prospective_id = _seed_customer(cli_db, "cli-og-001", _attributes())
    key = "cli-origin-flag"
    batch_id = _expected_batch_id(DataOrigin.DEMO_BACKFILL, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend([demo_id, prospective_id])
    argv = ["--batch-key", key, "--origin", DataOrigin.DEMO_BACKFILL.value]

    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert "items: 1/1 scored, 0 failed, 1 activated" in out
    row = _batch_row(cli_db, batch_id)
    assert row.data_origin is DataOrigin.DEMO_BACKFILL
    (prediction,) = _batch_predictions(cli_db, batch_id)
    assert prediction.customer_id == demo_id
    assert prediction.data_origin is DataOrigin.DEMO_BACKFILL
    # history rows carry no simulated outcome window (D4/D6 of #10)
    assert prediction.outcome_window_start is None
    assert prediction.outcome_window_end is None


def test_cli_env_model_version_reaches_the_engine(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
) -> None:
    """Config wiring (prova 7): ``MODEL_VERSION`` travels env→settings→
    CLI default→loader→engine, and an explicit ``--model-version``
    overrides the default — the batch row records the artifact actually
    loaded and the identity derives from its manifest, not a flag."""
    cli_env(model_version="v2")
    env_seeded = _seed_customer(cli_db, "cli-env-000", _attributes())
    env_key = "cli-envmodel"
    env_batch = _expected_batch_id(ORIGIN, "v2", env_key)
    cli_cleanup.batches.append(env_batch)
    cli_cleanup.customers.append(env_seeded)

    assert cli_batch.main(["--batch-key", env_key]) == 0
    row = _batch_row(cli_db, env_batch)
    assert row.model_version == "v2"
    assert row.id == env_batch

    cli_env()  # back to the v1 default; the flag overrides it
    flag_seeded = _seed_customer(cli_db, "cli-flag-000", _attributes())
    flag_key = "cli-flagmodel"
    flag_batch = _expected_batch_id(ORIGIN, "v2", flag_key)
    cli_cleanup.batches.append(flag_batch)
    cli_cleanup.customers.append(flag_seeded)

    assert cli_batch.main(["--batch-key", flag_key, "--model-version", "v2"]) == 0
    flag_row = _batch_row(cli_db, flag_batch)
    assert flag_row.model_version == "v2"
    assert flag_row.id == flag_batch


def test_cli_env_chunk_size_reaches_the_engine(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Config wiring (prova 7): ``BATCH_CHUNK_SIZE`` travels env→
    settings→engine — the CLI passes no chunk flag, so the env knob
    alone decides how the universe is chunked."""
    cli_env()
    ids = {
        ext: _seed_customer(cli_db, ext, _attributes())
        for ext in ("cli-ch-000", "cli-ch-001", "cli-ch-002")
    }
    cli_cleanup.customers.extend(ids.values())
    real_chunk = batch_scoring._score_chunk
    sizes: list[int] = []

    def counting_chunk(
        session_factory: Callable[[], Session],
        *,
        batch_id: uuid.UUID,
        loaded: LoadedModel,
        origin: DataOrigin,
        digest: str,
        chunk: Sequence[BatchCandidate],
    ) -> None:
        sizes.append(len(chunk))
        real_chunk(
            session_factory,
            batch_id=batch_id,
            loaded=loaded,
            origin=origin,
            digest=digest,
            chunk=chunk,
        )

    monkeypatch.setattr(batch_scoring, "_score_chunk", counting_chunk)

    monkeypatch.setenv("BATCH_CHUNK_SIZE", "1")
    get_settings.cache_clear()
    first = _expected_batch_id(ORIGIN, "v1", "cli-chunk-1")
    cli_cleanup.batches.append(first)
    assert cli_batch.main(["--batch-key", "cli-chunk-1"]) == 0
    assert sizes == [1, 1, 1]

    monkeypatch.setenv("BATCH_CHUNK_SIZE", "2")
    get_settings.cache_clear()
    sizes.clear()
    second = _expected_batch_id(ORIGIN, "v1", "cli-chunk-2")
    cli_cleanup.batches.append(second)
    assert cli_batch.main(["--batch-key", "cli-chunk-2"]) == 0
    assert sizes == [2, 1]


def test_interrupted_run_resumes_without_duplicates_or_partial_activation(
    cli_env: Configure,
    cli_db: sessionmaker[Session],
    cli_cleanup: Cleanup,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Window A interruption and resume (prova 6, D18) — the central
    proof. The K-th ``record_prediction`` commits (its own transaction)
    and only then the wrapper raises, so the crash state is the worst
    honest one: batch ``scoring``, one committed prediction with an
    unmarked ledger item, zero activations. The resume with the SAME
    command self-heals through the idempotency constraint (D3): zero
    duplicates, activation only at completion, currencies outside the
    batch untouched."""
    cli_env()
    exts = ["cli-wa-000", "cli-wa-001", "cli-wa-002"]
    ids = {ext: _seed_customer(cli_db, ext, _attributes()) for ext in exts}
    priors = {ext: _seed_prior_current(cli_db, ids[ext]) for ext in exts}
    outsider_id = _register_only(cli_db, "cli-wa-out-000")
    outsider_prior = _seed_prior_current(cli_db, outsider_id)
    key = "cli-window-a"
    batch_id = _expected_batch_id(ORIGIN, "v1", key)
    cli_cleanup.batches.append(batch_id)
    cli_cleanup.customers.extend(ids.values())
    cli_cleanup.customers.append(outsider_id)
    argv = ["--batch-key", key, "--origin", ORIGIN.value]

    K = 2  # crash after the second customer's prediction committed
    real_record = record_prediction
    committed: list[uuid.UUID] = []

    def interrupting_record(
        session: Session,
        *,
        customer_id: uuid.UUID | None,
        batch_id: uuid.UUID | None,
        model_version: str,
        churn_probability: float,
        decision_threshold: float | None,
        risk_band: str | None,
        factors: dict[str, JsonValue],
        feature_snapshot: dict[str, JsonValue],
        feature_schema_version: str,
        feature_schema_digest: str,
        factors_schema_digest: str,
        data_origin: DataOrigin,
        score_at: datetime,
        feature_as_of: datetime | None = None,
        outcome_window_start: datetime | None = None,
        outcome_window_end: datetime | None = None,
        source_split_sha256: str | None = None,
        idempotency_key: str | None = None,
        request_payload_sha256: str | None = None,
        activate: bool = True,
    ) -> ChurnPrediction:
        result = real_record(
            session,
            customer_id=customer_id,
            batch_id=batch_id,
            model_version=model_version,
            churn_probability=churn_probability,
            decision_threshold=decision_threshold,
            risk_band=risk_band,
            factors=factors,
            feature_snapshot=feature_snapshot,
            feature_schema_version=feature_schema_version,
            feature_schema_digest=feature_schema_digest,
            factors_schema_digest=factors_schema_digest,
            data_origin=data_origin,
            score_at=score_at,
            feature_as_of=feature_as_of,
            outcome_window_start=outcome_window_start,
            outcome_window_end=outcome_window_end,
            source_split_sha256=source_split_sha256,
            idempotency_key=idempotency_key,
            request_payload_sha256=request_payload_sha256,
            activate=activate,
        )
        if customer_id is not None:
            committed.append(customer_id)
        if len(committed) == K:
            raise InterruptedRunError(
                "simulated abrupt interruption after the K-th prediction committed"
            )
        return result

    crash = pytest.MonkeyPatch()
    with crash.context() as crash_patch:
        crash_patch.setattr(
            "app.services.batch_scoring.record_prediction", interrupting_record
        )
        with pytest.raises(InterruptedRunError):
            cli_batch.main(argv)
    capsys.readouterr()  # drain whatever the crash path printed

    row = _batch_row(cli_db, batch_id)
    assert row.status is BatchStatus.SCORING
    items = {item.customer_id_ext: item for item in _items(cli_db, batch_id)}
    assert items["cli-wa-000"].status is BatchItemStatus.SCORED
    assert items["cli-wa-001"].status is BatchItemStatus.PENDING  # unmarked
    assert items["cli-wa-002"].status is BatchItemStatus.PENDING
    with cli_db() as session:
        crashed = session.scalar(
            select(ChurnPrediction).where(
                ChurnPrediction.batch_id == batch_id,
                ChurnPrediction.customer_id == ids["cli-wa-001"],
            )
        )
        assert crashed is not None
        assert crashed.is_current is False
    crashed_id = crashed.id
    # zero activations: every prior currency still holds
    for ext in exts:
        current = _current(cli_db, ids[ext])
        assert current is not None
        assert current.id == priors[ext].id

    assert cli_batch.main(argv) == 0
    out = capsys.readouterr().out
    assert "batch completed" in out
    assert "items: 3/3 scored, 0 failed, 3 activated" in out
    # zero duplicates: exactly one prediction per batch customer
    predictions = _batch_predictions(cli_db, batch_id)
    assert len(predictions) == 3
    items = {item.customer_id_ext: item for item in _items(cli_db, batch_id)}
    assert all(item.status is BatchItemStatus.SCORED for item in items.values())
    # the crashed prediction was adopted, not duplicated (D3 self-heal)
    assert items["cli-wa-001"].churn_prediction_id == crashed_id
    # activation only at completion: the batch's rows are now current
    for ext in exts:
        current = _current(cli_db, ids[ext])
        assert current is not None
        assert current.batch_id == batch_id
    outsider_current = _current(cli_db, outsider_id)
    assert outsider_current is not None
    assert outsider_current.id == outsider_prior.id
