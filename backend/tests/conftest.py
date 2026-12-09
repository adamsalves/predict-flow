"""Shared fixtures: throwaway databases built by the real migration (issue #7).

Constraint and concurrency behavior is tested against a real PostgreSQL,
never against ORM mocks (ADR-0012) and never via ``create_all``: the schema
under test is the one the Alembic migration produces. Each database is
created fresh and dropped afterwards, so the developer database is never
touched. Without a reachable Postgres every fixture skips, like the health
check test.

Issue #8 adds ``published_models_dir``: two real training runs on synthetic
data whose digests land in the trusted publication registry, so the model
loader tests exercise the actual cross-package contract — training
publishes, serving verifies.
"""

import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection, ExecutionContext
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import register_error_handlers
from app.api.middleware import RequestContextMiddleware
from app.core.config import get_settings
from app.db.session import database_available, to_psycopg_dsn
from app.main import app
from app.models import ChurnPrediction, Customer, DataOrigin, JsonValue
from app.services.customers import register_customer
from app.services.model_loader import REGISTRY_FILENAME
from app.services.predictions import record_outcome, record_prediction
from training.dataset import DatasetProvenance
from training.tests.conftest import synthetic_frame
from training.train import train

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Shared scoring stamp for seeded predictions: every row lands on the same
# instant unless a test overrides ``score_at``, so ordering tests exercise
# only the keys they care about.
SCORE_BASE = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

SAMPLE_INPUT: dict[str, object] = {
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


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def build_conventions_app() -> FastAPI:
    """A bare app wired with the cross-cutting conventions (issue #40).

    Test-only routes exercise the real middleware and exception handlers
    without shipping fake endpoints in the production application.
    """
    test_app = FastAPI()
    test_app.add_middleware(RequestContextMiddleware)
    register_error_handlers(test_app)
    return test_app


@pytest.fixture
def predict_client(
    monkeypatch: pytest.MonkeyPatch,
    published_models_dir: Path,
    migrated_db_url: str,
) -> Iterator[TestClient]:
    """Live-lifespan client with the real published model (issue #9).

    ``SessionLocal`` is repointed to the throwaway database so persistence
    paths exercise the real wiring; the model is the actual training
    artifact published by ``training.train``.
    """
    monkeypatch.setenv("MODEL_PATH", str(published_models_dir))
    monkeypatch.setenv("MODEL_VERSION", "v1")
    monkeypatch.delenv("MODEL_REGISTRY_PATH", raising=False)
    get_settings.cache_clear()
    engine = create_engine(migrated_db_url)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr("app.db.session.SessionLocal", maker)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.fixture(scope="session")
def published_models_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two published model versions (v1, v2) trained on synthetic data.

    ``training.train`` writes artifacts, manifests and the trusted
    publication registry exactly as in production, so loader tests verify
    the real registry written by the training package.
    """
    output_dir = tmp_path_factory.mktemp("models")
    df = synthetic_frame(120, 60)
    provenance = DatasetProvenance(
        name="synthetic mini dataset",
        source_url="local://synthetic",
        license="synthetic, no license",
        sha256="0" * 64,
        n_rows=len(df),
        unit="one synthetic record per customer",
    )
    for version, seed in (("v1", 42), ("v2", 43)):
        train(
            df=df,
            provenance=provenance,
            seed=seed,
            version=version,
            output_dir=output_dir,
        )
    return output_dir


@pytest.fixture
def sample_input() -> dict[str, object]:
    return dict(SAMPLE_INPUT)


def stage_versions(
    published: Path,
    dest: Path,
    versions: tuple[str, ...],
    *,
    with_registry: bool = True,
) -> Path:
    """Copy published version directories (and the trusted registry) to dest.

    Tampering tests mutate the copies, never the session-scoped originals.
    """
    dest.mkdir(parents=True, exist_ok=True)
    for version in versions:
        shutil.copytree(published / version, dest / version)
    if with_registry:
        shutil.copy(published / REGISTRY_FILENAME, dest / REGISTRY_FILENAME)
    return dest


def _alembic_config(url: str) -> AlembicConfig:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def _admin_dsn() -> str:
    url = make_url(get_settings().DATABASE_URL).set(database="postgres")
    return to_psycopg_dsn(url.render_as_string(hide_password=False))


def _create_database() -> tuple[str, str]:
    name = f"pf_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(_admin_dsn(), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = (
        make_url(get_settings().DATABASE_URL)
        .set(database=name)
        .render_as_string(hide_password=False)
    )
    return name, url


def _drop_database(name: str) -> None:
    with psycopg.connect(_admin_dsn(), autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        conn.execute(f'DROP DATABASE "{name}"')


def _require_postgres() -> None:
    if not database_available():
        pytest.skip("Postgres indisponível neste ambiente")


@pytest.fixture
def fresh_db_url() -> Iterator[str]:
    """A clean database without any schema (for migration tests)."""
    _require_postgres()
    name, url = _create_database()
    try:
        yield url
    finally:
        _drop_database(name)


@pytest.fixture(scope="session")
def migrated_db_url() -> Iterator[str]:
    """A session-wide database whose schema was built by the migration."""
    _require_postgres()
    name, url = _create_database()
    command.upgrade(_alembic_config(url), "head")
    try:
        yield url
    finally:
        _drop_database(name)


@pytest.fixture
def db_session(migrated_db_url: str) -> Iterator[Session]:
    """A session inside an outer transaction rolled back after each test.

    ``create_savepoint`` makes service-level ``commit()`` release savepoints
    only and ``rollback()`` undo just the current unit of work, so every
    test leaves the shared database untouched. (The default
    ``conditional_savepoint`` would join the outer transaction directly and
    a service rollback would destroy it.)
    """
    engine = create_engine(migrated_db_url)
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()
        engine.dispose()


class PredictionSeeder:
    """Seed predictions through the real services, tracked for cleanup.

    Shared by every API test that lists predictions (issue #10 listing and
    the issue #18 worklist): each instance carries its own marker so tests
    address a private universe inside the session-scoped database.

    Defaults reproduce the historical seed shape; the optional knobs let a
    test vary exactly one trait (probability, band or the snapshot's
    ``MonthlyCharges`` — absent by default, which keeps the generated
    exposure column NULL).
    """

    def __init__(self, db_url: str) -> None:
        self._db_url = db_url
        self.marker = f"m-{uuid.uuid4().hex[:8]}"  # per-test universe key
        self.predictions: list[uuid.UUID] = []
        self._customers: list[uuid.UUID] = []

    def add(
        self,
        *,
        customer_id_ext: str | None,
        origin: DataOrigin = DataOrigin.PROSPECTIVE,
        score_at: datetime | None = None,
        model_version: str | None = None,
        actual_churn: bool | None = None,
        activate: bool = True,
        churn_probability: float = 0.8,
        risk_band: Literal["high", "low"] = "high",
        monthly_charges: float | None = None,
    ) -> uuid.UUID:
        engine = create_engine(self._db_url)
        try:
            with Session(engine) as session:
                customer_id: uuid.UUID | None = None
                if customer_id_ext is not None:
                    customer = register_customer(session, customer_id_ext)
                    customer_id = customer.id
                    self._customers.append(customer.id)
                snapshot: dict[str, JsonValue] = {"tenure": 12}
                if monthly_charges is not None:
                    snapshot["MonthlyCharges"] = monthly_charges
                prediction = record_prediction(
                    session,
                    customer_id=customer_id,
                    batch_id=None,
                    model_version=model_version or self.marker,
                    churn_probability=churn_probability,
                    decision_threshold=0.34,
                    risk_band=risk_band,
                    factors={"method": "linear"},
                    feature_snapshot=snapshot,
                    feature_schema_version="1",
                    feature_schema_digest="a" * 64,
                    factors_schema_digest="b" * 64,
                    data_origin=origin,
                    score_at=score_at or SCORE_BASE,
                    activate=activate,
                )
                if actual_churn is not None:
                    record_outcome(
                        session,
                        prediction.id,
                        expected_version=0,
                        actual_churn=actual_churn,
                        origin=origin,
                        recorded_by="seeder",
                    )
                self.predictions.append(prediction.id)
                return prediction.id
        finally:
            engine.dispose()

    def cleanup(self) -> None:
        engine = create_engine(self._db_url)
        try:
            with Session(engine) as session:
                session.execute(
                    sa.delete(ChurnPrediction).where(
                        ChurnPrediction.id.in_(self.predictions)
                    )
                )
                session.execute(
                    sa.delete(Customer).where(Customer.id.in_(self._customers))
                )
                session.commit()
        finally:
            engine.dispose()


@pytest.fixture
def seeder(migrated_db_url: str) -> Iterator[PredictionSeeder]:
    seeder = PredictionSeeder(migrated_db_url)
    yield seeder
    seeder.cleanup()


class StatementCounter:
    """The statement count accumulated by ``statement_counter`` (issue #24)."""

    def __init__(self) -> None:
        self.statements = 0


@contextmanager
def statement_counter(engine: sa.Engine) -> Iterator[StatementCounter]:
    """Count the SQL statements executed through ``engine`` (issue #24, D12).

    The first N+1 instrument of the codebase: it listens on the
    ``before_cursor_execute`` event and counts every statement the engine
    runs, so a test can prove a fixed statement cost independent of row
    volume (the listing costs exactly three statements and the 360 view
    exactly six — the contracts ``app.services.customer_queries``
    documents and the HTTP tests pin).

    Only cursor statements are counted: connection checkouts, rollbacks
    and the session-level BEGIN/COMMIT never pass through
    ``before_cursor_execute``, so the number is statements, not
    connections. Seeding must happen outside the ``with`` window (the
    seeder runs its own engine anyway) so only the operation under test
    is inside it.
    """

    counter = StatementCounter()

    def _increment(
        conn: Connection,
        cursor: DBAPICursor,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        counter.statements += 1

    event.listen(engine, "before_cursor_execute", _increment)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _increment)


class StatementCapture:
    """The statement texts captured by ``statement_capture`` (issue #71)."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def joined(self) -> str:
        """Every captured statement, newline-joined (substring scans)."""
        return "\n".join(self.statements)


@contextmanager
def statement_capture(engine: sa.Engine) -> Iterator[StatementCapture]:
    """Capture the SQL texts executed through ``engine`` (issue #71).

    The SQL-text sibling of ``statement_counter`` (same
    ``before_cursor_execute`` hook, statements instead of a count): a test
    asserts on the shape of the compiled SQL — e.g. the bare ``is_current``
    column, whose partial index predicate PostgreSQL proves, versus the
    ``IS true``/``IS false`` rendering that hides the predicate from the
    planner — the invariant the listing and the demotion writes pin.

    Only cursor statements are captured: connection checkouts, rollbacks
    and session-level BEGIN/COMMIT never pass through
    ``before_cursor_execute``. Seeding must happen outside the ``with``
    window (the seeder runs its own engine anyway) so only the operation
    under test is inside it.
    """

    capture = StatementCapture()

    def _record(
        conn: Connection,
        cursor: DBAPICursor,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        capture.statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield capture
    finally:
        event.remove(engine, "before_cursor_execute", _record)
