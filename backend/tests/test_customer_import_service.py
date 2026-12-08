"""Engine-level proofs of the CSV import against a real database (issue #22).

These tests COMMIT rows — the engine persists registry rows, customers
and snapshots in real chunk transactions — so the module runs against
its OWN migrated database (the ``migrated_db_url`` fixture below shadows
the suite-wide one, the PR #75 pattern): a throwaway database per module
keeps every other suite's universe intact, because a crash simulation
and the races leave committed rows that nothing can roll back.

Each test owns a unique ``pf-imp-<hex8>`` marker prefix for external ids
and idempotency keys, and cleanup deletes its universe in FK order
(churn_predictions first — RESTRICT — then customer_services,
customers and the registry rows, which have no FK).
"""

import hashlib
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.models import (
    ChurnPrediction,
    Customer,
    CustomerImport,
    CustomerService,
    DataOrigin,
    ImportStatus,
)
from app.models.base import JsonValue
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.schemas.features import FEATURE_NAMES
from app.schemas.import_report import ImportReport
from app.services import customer_import
from app.services.batch_universe import fetch_batch_candidates
from app.services.customer_import import import_customers_csv
from app.services.customers import _upsert_service_snapshot as _customers_upsert
from app.services.customers import register_customer, upsert_service_snapshot
from app.services.errors import (
    ConcurrencyConflictError,
    IdempotencyConflictError,
    ImportInvalidFileError,
    ImportPayloadTooLargeError,
    ImportTooManyRowsError,
)
from app.services.explain import _transform_row, _unwrap_pipeline
from app.services.model_loader import load_active_model
from tests.conftest import (
    PredictionSeeder,
    _alembic_config,
    _create_database,
    _drop_database,
    _require_postgres,
)

TELCO_CACHE = (
    Path(__file__).resolve().parents[2] / "data" / "raw" / "Telco-Customer-Churn.csv"
)

HEADER = ["customerID", *FEATURE_NAMES]

# One Telco-shaped data row as CSV text cells (the same shape the
# validation suite pins); overridable per row.
_BASE_CELLS: dict[str, str] = {
    "gender": "Female",
    "SeniorCitizen": "0",
    "Partner": "Yes",
    "Dependents": "No",
    "tenure": "12",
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
    "MonthlyCharges": "89.5",
    "TotalCharges": "1074.0",
}

# The cell → contract dtype cast the engine applies (D19/D20).
_CASTERS: dict[str, Callable[[str], JsonValue]] = {
    "SeniorCitizen": int,
    "tenure": int,
    "MonthlyCharges": float,
    "TotalCharges": lambda text: None if text.strip() == "" else float(text),
}


def _row(ext: str, **overrides: object) -> list[str]:
    values = dict(_BASE_CELLS)
    values["customerID"] = ext
    values.update({key: str(value) for key, value in overrides.items()})
    return [values[name] for name in HEADER]


def _file(rows: list[list[str]]) -> bytes:
    lines = [",".join(HEADER)]
    lines.extend(",".join(row) for row in rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _canonical_attributes(**overrides: object) -> dict[str, JsonValue]:
    """The exact attributes dict one base row must produce (D20).

    Values follow the contract dtypes — the shape the batch universe
    passes as-is to the scorer — so the snapshot comparison in the tests
    asserts full equality, not a sample of keys.
    """
    values = dict(_BASE_CELLS)
    values.update({key: str(value) for key, value in overrides.items()})
    attributes: dict[str, JsonValue] = {}
    for name in FEATURE_NAMES:
        text = values[name].strip()
        caster = _CASTERS.get(name)
        attributes[name] = caster(text) if caster else text
    return attributes


@pytest.fixture(scope="module")
def migrated_db_url() -> Iterator[str]:
    """A module-wide migrated database, created and dropped here.

    The engine commits registry rows, customers and snapshots, and the
    crash simulation leaves committed rows behind on purpose — the
    suite-wide database must stay untouched (the PR #75 pattern).
    """
    _require_postgres()
    name, url = _create_database()
    command.upgrade(_alembic_config(url), "head")
    try:
        yield url
    finally:
        _drop_database(name)


@pytest.fixture(scope="module")
def import_maker(migrated_db_url: str) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(migrated_db_url)
    try:
        yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.fixture
def import_env(
    import_maker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> sessionmaker[Session]:
    """Repoint the engine's ``SessionLocal`` at the module database.

    The engine reads the factory lazily through the module (the same
    lazy-reference rule as ``predict``), so patching the attribute is
    enough — every session the engine opens lands in this database.
    """
    monkeypatch.setattr("app.db.session.SessionLocal", import_maker)
    return import_maker


class _Universe:
    """One test's private universe inside the module database.

    Everything the test creates carries the marker — external ids and
    idempotency keys — so cleanup deletes it in FK order without
    touching the other tests' rows.
    """

    def __init__(self, url: str) -> None:
        self._url = url
        self.marker = f"pf-imp-{uuid.uuid4().hex[:8]}"
        self._serial = 0

    def key(self) -> str:
        self._serial += 1
        return f"{self.marker}-k{self._serial}"

    def ext(self) -> str:
        self._serial += 1
        return f"{self.marker}-c{self._serial:04d}"

    def exts(self, count: int) -> list[str]:
        return [self.ext() for _ in range(count)]

    def cleanup(self) -> None:
        pattern = f"{self.marker}%"
        engine = create_engine(self._url)
        try:
            with Session(engine) as session:
                session.execute(
                    sa.delete(ChurnPrediction).where(
                        ChurnPrediction.customer_id.in_(
                            select(Customer.id).where(
                                Customer.customer_id_ext.like(pattern)
                            )
                        )
                    )
                )
                session.execute(
                    sa.delete(CustomerService).where(
                        CustomerService.customer_id.in_(
                            select(Customer.id).where(
                                Customer.customer_id_ext.like(pattern)
                            )
                        )
                    )
                )
                session.execute(
                    sa.delete(Customer).where(Customer.customer_id_ext.like(pattern))
                )
                session.execute(
                    sa.delete(CustomerImport).where(
                        CustomerImport.idempotency_key.like(pattern)
                    )
                )
                session.commit()
        finally:
            engine.dispose()


@pytest.fixture
def universe(migrated_db_url: str) -> Iterator[_Universe]:
    universe = _Universe(migrated_db_url)
    try:
        yield universe
    finally:
        universe.cleanup()


def _customer_exts(maker: sessionmaker[Session], marker: str) -> set[str]:
    with maker() as session:
        found: set[str] = set(
            session.scalars(
                select(Customer.customer_id_ext).where(
                    Customer.customer_id_ext.like(f"{marker}%")
                )
            ).all()
        )
    return found


def _count(maker: sessionmaker[Session], statement: sa.Select[int]) -> int:
    with maker() as session:
        total: int | None = session.scalar(statement)
        assert total is not None  # a count always yields one row
    return total


def _snapshot_count(maker: sessionmaker[Session], marker: str) -> int:
    return _count(
        maker,
        select(func.count(CustomerService.id))
        .join(Customer, Customer.id == CustomerService.customer_id)
        .where(Customer.customer_id_ext.like(f"{marker}%")),
    )


def _snapshots(maker: sessionmaker[Session], ext: str) -> list[CustomerService]:
    """Every snapshot row (any validity) of one external id, oldest first."""
    with maker() as session:
        rows: list[CustomerService] = list(
            session.scalars(
                select(CustomerService)
                .join(Customer, Customer.id == CustomerService.customer_id)
                .where(Customer.customer_id_ext == ext)
                .order_by(CustomerService.valid_from)
            ).all()
        )
    return rows


def _import_row(maker: sessionmaker[Session], key: str) -> CustomerImport | None:
    with maker() as session:
        row: CustomerImport | None = session.scalar(
            select(CustomerImport).where(CustomerImport.idempotency_key == key)
        )
    return row


def _registry_count(maker: sessionmaker[Session], marker: str) -> int:
    return _count(
        maker,
        select(func.count(CustomerImport.id)).where(
            CustomerImport.idempotency_key.like(f"{marker}%")
        ),
    )


def _prediction_count(maker: sessionmaker[Session], ext: str) -> int:
    return _count(
        maker,
        select(func.count(ChurnPrediction.id))
        .join(Customer, Customer.id == ChurnPrediction.customer_id)
        .where(Customer.customer_id_ext == ext),
    )


@contextmanager
def _settings(**env: int) -> Iterator[None]:
    """Patch import settings at the source; the cache clears both ways.

    Settings are cached process-wide (the batch CLI lesson), so the cache
    must be cleared after the environment is patched AND after it is
    restored — the next test must never inherit the patched values.
    """
    saved = {name: os.environ.get(name) for name in env}
    for name, value in env.items():
        os.environ[name] = str(value)
    get_settings.cache_clear()
    try:
        yield
    finally:
        for name, old in saved.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        get_settings.cache_clear()


def test_fresh_import_counts_writes_and_persists_the_report(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """A fresh import writes every line and completes with a report whose
    persisted JSONB equals the response's own dump — the byte-identical
    replay is by construction (issue #22, D2/D20/D23)."""
    exts = universe.exts(2)
    raw = _file([_row(exts[0]), _row(exts[1])])
    key = universe.key()
    report, created = import_customers_csv(
        raw, idempotency_key=f" {key} ", author="  analyst-a "
    )
    assert created is True  # a fresh run starts the writing path
    assert report.dry_run is False
    assert report.status is ImportStatus.COMPLETED
    assert report.import_id is not None
    assert report.origin is DataOrigin.DEMO_IMPORT
    assert report.author == "analyst-a"  # normalized (trimmed)
    assert report.file_sha256 == hashlib.sha256(raw).hexdigest()
    assert report.counts.total == 2
    assert report.counts.inserted == 2
    assert report.counts.updated == 0
    assert report.counts.unchanged == 0
    assert report.counts.invalid == 0
    assert report.counts.blank_skipped == 0
    assert report.errors == []
    assert report.errors_total == 0
    assert report.errors_truncated == 0
    assert report.completed_at is not None
    assert report.completed_at >= report.started_at

    row = _import_row(import_env, key)
    assert row is not None
    assert row.id == report.import_id
    assert row.status is ImportStatus.COMPLETED
    assert row.origin is DataOrigin.DEMO_IMPORT  # pinned, never from the file
    assert row.author == "analyst-a"
    assert row.file_sha256 == report.file_sha256
    assert row.report == report.model_dump(mode="json")

    assert _customer_exts(import_env, universe.marker) == set(exts)
    assert _snapshot_count(import_env, universe.marker) == 2
    snapshots = _snapshots(import_env, exts[0])
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot.service_type == FEATURE_SNAPSHOT_SERVICE_TYPE  # pinned
    assert snapshot.data_origin is DataOrigin.DEMO_IMPORT
    assert snapshot.valid_to is None
    assert snapshot.attributes == _canonical_attributes()


def test_dry_run_writes_nothing_at_all(
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dry run answers what the import WOULD do and writes NOTHING —
    not a customer, not a snapshot, not even a registry row (issue #22,
    D18): any commit is a violation, and the counts prove the read-only
    classification."""
    exts = universe.exts(2)
    raw = _file([_row(exts[0]), _row(exts[1], MonthlyCharges="999.5")])
    key = universe.key()

    def forbidden_commit(self: Session) -> None:
        raise AssertionError("a dry run must never commit")

    monkeypatch.setattr(Session, "commit", forbidden_commit)
    report, created = import_customers_csv(
        raw, idempotency_key=key, author="analyst", dry_run=True
    )
    monkeypatch.undo()
    assert created is False  # a dry run is never a writing path

    assert report.dry_run is True
    assert report.import_id is None
    assert report.status is None
    assert report.counts.total == 2
    assert report.counts.inserted == 2  # both identities absent
    assert report.counts.updated == 0
    assert report.counts.unchanged == 0
    assert report.counts.invalid == 0
    assert _customer_exts(import_env, universe.marker) == set()
    assert _snapshot_count(import_env, universe.marker) == 0
    assert _registry_count(import_env, universe.marker) == 0


def test_dry_run_counts_reflect_the_current_state(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """Against the current state a dry run classifies read-only: identical
    snapshots are ``unchanged``, divergent values ``updated`` — and it
    still writes nothing (issue #22, D18/D20)."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    import_customers_csv(raw, idempotency_key=universe.key(), author="a")
    same, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a", dry_run=True
    )
    assert same.counts.unchanged == 1
    assert same.counts.updated == 0
    divergent, _created = import_customers_csv(
        _file([_row(ext, MonthlyCharges="999.5")]),
        idempotency_key=universe.key(),
        author="a",
        dry_run=True,
    )
    assert divergent.counts.updated == 1
    assert divergent.counts.unchanged == 0
    assert _snapshot_count(import_env, universe.marker) == 1


def test_invalid_line_writes_nothing_but_reports(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """An invalid line produces its per-line errors and no partial state:
    validation happens before any write and the clean lines still land
    (issue #22, D3/D19 — client + snapshot in the same transaction)."""
    good, bad = universe.exts(2)
    raw = _file([_row(good), _row(bad, gender="Nonsense")])
    report, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a"
    )
    assert report.counts.total == 2
    assert report.counts.inserted == 1
    assert report.counts.invalid == 1
    assert report.errors_total == 1
    (error,) = report.errors
    assert error.line == 2
    assert error.customer_id_ext == bad
    assert [(field.field, field.code) for field in error.fields] == [
        ("gender", "vocabulary")
    ]
    assert _customer_exts(import_env, universe.marker) == {good}
    assert _snapshot_count(import_env, universe.marker) == 1


def test_replay_answers_the_persisted_report_byte_identically(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """Same key, same file, completed: the retry replays the persisted
    report without reprocessing — equal DTOs, one registry row, one
    snapshot (issue #22, D4/D22)."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key = universe.key()
    first, first_created = import_customers_csv(raw, idempotency_key=key, author="a")
    second, second_created = import_customers_csv(raw, idempotency_key=key, author="a")
    assert first_created is True  # the first call created the import
    assert second_created is False  # the retry replays: no new write
    assert second == first  # includes started_at/completed_at from the JSONB
    assert _registry_count(import_env, universe.marker) == 1
    assert _snapshot_count(import_env, universe.marker) == 1
    assert customer_import._INFLIGHT_KEYS == set()


def test_same_key_divergent_file_conflicts(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """Same key with a divergent file is an idempotency conflict (D4):
    the file IS the payload, and the first import's state stays final."""
    ext = universe.ext()
    key = universe.key()
    first, _created = import_customers_csv(
        _file([_row(ext)]), idempotency_key=key, author="a"
    )
    with pytest.raises(IdempotencyConflictError):
        import_customers_csv(
            _file([_row(ext, MonthlyCharges="1.0")]),
            idempotency_key=key,
            author="a",
        )
    assert _snapshot_count(import_env, universe.marker) == 1
    assert _import_row(import_env, key) is not None
    assert first.counts.inserted == 1
    assert customer_import._INFLIGHT_KEYS == set()


def test_reimport_same_file_new_key_all_unchanged(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """Reimporting the same file under a new key converges emergently:
    every line reads back as ``unchanged`` and writes NOTHING (issue #22,
    D2/D21) — no new customers, no new snapshots, a second registry row."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    first, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a"
    )
    second, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a"
    )
    assert second.counts.unchanged == 1
    assert second.counts.inserted == 0
    assert second.import_id is not None
    assert second.import_id != first.import_id
    assert _customer_exts(import_env, universe.marker) == {ext}
    assert _snapshot_count(import_env, universe.marker) == 1
    assert _registry_count(import_env, universe.marker) == 2


def test_divergent_attributes_update_with_history(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """A changed attribute closes the current snapshot and inserts a new
    one — validity history preserved, the current row carrying the new
    value (issue #22, D2/D20)."""
    ext = universe.ext()
    import_customers_csv(_file([_row(ext)]), idempotency_key=universe.key(), author="a")
    second, _created = import_customers_csv(
        _file([_row(ext, MonthlyCharges="999.5")]),
        idempotency_key=universe.key(),
        author="a",
    )
    assert second.counts.updated == 1
    snapshots = _snapshots(import_env, ext)
    assert len(snapshots) == 2
    current = [row for row in snapshots if row.valid_to is None]
    closed = [row for row in snapshots if row.valid_to is not None]
    assert len(current) == 1 and len(closed) == 1
    assert current[0].attributes["MonthlyCharges"] == 999.5
    assert closed[0].attributes["MonthlyCharges"] == 89.5
    assert current[0].valid_from is not None


class _Interrupted(Exception):
    """The crash a kill-switch simulates after the K-th chunk committed."""


def test_chunk_crash_keeps_previous_chunks_final_and_resume_converges(
    seeder: PredictionSeeder,
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The central D3/D21 proof (the crash-window shape of the batch CLI
    test): with 1-line chunks, the run dies after the K-th chunk COMMITTED
    — previous chunks stay final, the row stays ``running`` with no
    report, every committed import customer already owns its snapshot
    (customer and snapshot are one transaction), and a historical
    prediction is untouched. The retry with the SAME inputs reprocesses
    from line one: already-done lines read back as ``unchanged`` and
    write nothing, so history does not duplicate and the run completes."""
    exts = universe.exts(4)
    raw = _file([_row(ext) for ext in exts])
    key = universe.key()
    seeder.add(customer_id_ext=exts[0])

    real_chunk = customer_import._process_chunk
    committed: list[int] = []
    K = 2

    def interrupting_chunk(
        chunk: list[customer_import._ValidLine],
    ) -> tuple[int, int, int]:
        result = real_chunk(chunk)
        committed.append(len(chunk))
        if len(committed) == K:
            raise _Interrupted(
                "simulated abrupt interruption after the K-th chunk committed"
            )
        return result

    crash = pytest.MonkeyPatch()
    with _settings(IMPORT_CHUNK_SIZE=1), crash.context() as crash_patch:
        crash_patch.setattr(customer_import, "_process_chunk", interrupting_chunk)
        with pytest.raises(_Interrupted):
            import_customers_csv(raw, idempotency_key=key, author="a")
        assert committed == [1, 1]

        row = _import_row(import_env, key)
        assert row is not None
        assert row.status is ImportStatus.RUNNING
        assert row.report is None
        crashed_started_at = row.started_at
        assert _customer_exts(import_env, universe.marker) == set(exts[:2])
        for ext in exts[:2]:
            snapshots = _snapshots(import_env, ext)
            assert len(snapshots) == 1  # customer + snapshot committed together
            assert snapshots[0].valid_to is None
        assert _prediction_count(import_env, exts[0]) == 1  # untouched by the crash

        report, created = import_customers_csv(raw, idempotency_key=key, author="a")
        assert created is True  # the retry completes the crashed operation
        assert report.status is ImportStatus.COMPLETED
        assert report.import_id == row.id
        assert report.started_at == crashed_started_at  # the first attempt's start
        assert report.counts.total == 4
        assert report.counts.unchanged == 2  # the crashed attempt's final chunks
        assert report.counts.inserted == 2
        assert report.counts.updated == 0
        assert _customer_exts(import_env, universe.marker) == set(exts)
        for ext in exts:
            assert len(_snapshots(import_env, ext)) == 1  # no duplicated history
        assert _prediction_count(import_env, exts[0]) == 1
        assert customer_import._INFLIGHT_KEYS == set()  # released even on the crash


def test_import_leaves_other_origins_and_predictions_untouched(
    seeder: PredictionSeeder,
    universe: _Universe,
    import_env: sessionmaker[Session],
) -> None:
    """Origins are explicit and separate (ADR-0015): an import writes its
    own ``demo_import`` snapshot and never touches the customer's
    ``prospective`` prediction or another origin's current snapshot
    (issue #22, D1/D20)."""
    ext = universe.ext()
    prediction_id = seeder.add(customer_id_ext=ext)
    with import_env() as session:
        customer = session.scalar(
            select(Customer).where(Customer.customer_id_ext == ext)
        )
        assert customer is not None
        upsert_service_snapshot(
            session,
            customer_id=customer.id,
            data_origin=DataOrigin.DEMO_BACKFILL,
            service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
            attributes=_canonical_attributes(),
        )

    report, _created = import_customers_csv(
        _file([_row(ext)]), idempotency_key=universe.key(), author="a"
    )
    assert report.counts.updated == 1  # identity existed; import snapshot created
    snapshots = _snapshots(import_env, ext)
    assert len(snapshots) == 2
    by_origin = {row.data_origin: row for row in snapshots}
    assert set(by_origin) == {DataOrigin.DEMO_BACKFILL, DataOrigin.DEMO_IMPORT}
    assert by_origin[DataOrigin.DEMO_BACKFILL].valid_to is None  # currency intact
    assert by_origin[DataOrigin.DEMO_IMPORT].valid_to is None
    with import_env() as session:
        prediction = session.scalar(
            select(ChurnPrediction).where(ChurnPrediction.id == prediction_id)
        )
        assert prediction is not None
        assert prediction.is_current is True


def test_limits_and_structure_refuse_before_any_write(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """The caps and structural refusals fire during validation — before
    the registry row or any customer write (issue #22, D3/D24)."""
    exts = universe.exts(3)
    too_many = _file([_row(ext) for ext in exts])
    with _settings(IMPORT_MAX_ROWS=2):
        with pytest.raises(ImportTooManyRowsError):
            import_customers_csv(too_many, idempotency_key=universe.key(), author="a")
    # A second cap, independently patched: the byte cap is checked before
    # decoding, so it must be the one refusing now.
    with _settings(IMPORT_MAX_BYTES=16):
        with pytest.raises(ImportPayloadTooLargeError):
            import_customers_csv(too_many, idempotency_key=universe.key(), author="a")
    with pytest.raises(ImportInvalidFileError):
        import_customers_csv(b"", idempotency_key=universe.key(), author="a")
    assert _customer_exts(import_env, universe.marker) == set()
    assert _snapshot_count(import_env, universe.marker) == 0
    assert _registry_count(import_env, universe.marker) == 0
    assert customer_import._INFLIGHT_KEYS == set()


def test_blank_customer_id_is_required_without_identity(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """A present-but-blank ``customerID`` is a ``required`` defect with no
    identity in the report entry (issue #22, D19): the line is rejected
    and nothing is written."""
    raw = _file([_row(" ")])
    report, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a", dry_run=True
    )
    assert report.counts.total == 1
    assert report.counts.invalid == 1
    (error,) = report.errors
    assert error.line == 1
    assert error.customer_id_ext is None
    assert [(field.field, field.code) for field in error.fields] == [
        ("customerID", "required")
    ]


def test_registry_key_unique_race_translates_to_conflict(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """The registry's key unique is the final arbiter of a CROSS-PROCESS
    first write (issue #22, D22): two processes past the per-process
    guard still serialize at the bank, and the loser's flush translates
    into a deterministic concurrency conflict with nothing written."""
    key = universe.key()
    started = datetime.now(UTC)
    first_id = customer_import._insert_running_row(
        key=key, author="a", file_sha256="a" * 64, started_at=started
    )
    with pytest.raises(ConcurrencyConflictError):
        customer_import._insert_running_row(
            key=key, author="a", file_sha256="a" * 64, started_at=started
        )
    row = _import_row(import_env, key)
    assert row is not None
    assert row.id == first_id
    assert row.status is ImportStatus.RUNNING
    assert customer_import._INFLIGHT_KEYS == set()


def test_chunk_rollback_discards_customer_and_snapshot_together(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """A chunk that fails AFTER registering the customer rolls back BOTH:
    customer and snapshot live in the same chunk transaction, so the
    "customer created before service" window does not exist per line
    (issue #22, D3/D21) — the row stays ``running`` and a retry
    converges."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key = universe.key()
    # The original primitive, imported from its home module: the patch
    # below replaces the ENGINE'S binding, and the wrapper still calls the
    # real snapshot writer before failing.
    real_upsert = _customers_upsert

    def failing_upsert(
        session: Session,
        *,
        customer_id: uuid.UUID,
        data_origin: DataOrigin,
        service_type: str,
        attributes: dict[str, JsonValue],
    ) -> CustomerService:
        real_upsert(
            session,
            customer_id=customer_id,
            data_origin=data_origin,
            service_type=service_type,
            attributes=attributes,
        )
        raise _Interrupted("simulated failure between customer and snapshot")

    patch = pytest.MonkeyPatch()
    with patch.context() as mp:
        mp.setattr(customer_import, "_upsert_service_snapshot", failing_upsert)
        with pytest.raises(_Interrupted):
            import_customers_csv(raw, idempotency_key=key, author="a")
    assert _customer_exts(import_env, universe.marker) == set()  # rolled back
    assert _snapshot_count(import_env, universe.marker) == 0
    assert _registry_count(import_env, universe.marker) == 1  # row stays running
    report, _created = import_customers_csv(raw, idempotency_key=key, author="a")
    assert report.counts.inserted == 1
    assert _snapshot_count(import_env, universe.marker) == 1


def test_same_key_in_flight_conflicts_and_releases(
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-process guard makes same-key concurrency a deterministic
    409 at entry (issue #22, D22): the first run holds the slot inside
    its chunk, the second call conflicts without touching the database,
    and the slot is released when the run completes."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key = universe.key()
    entered = threading.Event()
    release = threading.Event()
    real_chunk = customer_import._process_chunk

    def blocking_chunk(chunk: list[customer_import._ValidLine]) -> tuple[int, int, int]:
        entered.set()
        release.wait(timeout=10)
        return real_chunk(chunk)

    monkeypatch.setattr(customer_import, "_process_chunk", blocking_chunk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(
            import_customers_csv, raw, idempotency_key=key, author="a"
        )
        assert entered.wait(timeout=10)
        with pytest.raises(ConcurrencyConflictError):
            import_customers_csv(raw, idempotency_key=key, author="a")
        release.set()
        report, _created = running.result(timeout=10)
    assert report.status is ImportStatus.COMPLETED
    assert customer_import._INFLIGHT_KEYS == set()


def test_concurrent_first_writes_get_or_create_absorbs(
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Distinct keys, same file, concurrent first writes (issue #22, D12):
    both registry rows commit together (the rendezvous), then the shared
    identity insert is absorbed by the unique constraint — one import
    creates customer and snapshot, the other reads them back as
    ``unchanged`` and writes nothing. Both complete; one identity, one
    snapshot, no duplicates."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key1, key2 = universe.key(), universe.key()
    rendezvous = threading.Barrier(2)
    real_commit = Session.commit

    def barrier_commit(self: Session) -> None:
        # The filter is exact: the only commits carrying a pending
        # ``CustomerImport`` are the two registry-row transactions of this
        # test (chunk and completion transactions carry none). No
        # check-and-set flag here — a flag lets the second thread skip the
        # rendezvous and strands the first at the barrier (lesson #92.4).
        if any(isinstance(obj, CustomerImport) for obj in self.new):
            rendezvous.wait(timeout=10)
        real_commit(self)

    monkeypatch.setattr(Session, "commit", barrier_commit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(import_customers_csv, raw, idempotency_key=key, author="a")
            for key in (key1, key2)
        ]
        outcomes: list[tuple[ImportReport, bool]] = []
        for future in futures:
            outcomes.append(future.result(timeout=30))
    assert len(outcomes) == 2
    inserted_counts = sorted(report.counts.inserted for report, _c in outcomes)
    unchanged_counts = sorted(report.counts.unchanged for report, _c in outcomes)
    assert inserted_counts == [0, 1]  # exactly one run created the identity
    assert unchanged_counts == [0, 1]  # the other read it back
    assert all(report.status is ImportStatus.COMPLETED for report, _c in outcomes)
    assert _customer_exts(import_env, universe.marker) == {ext}
    assert _snapshot_count(import_env, universe.marker) == 1
    assert _registry_count(import_env, universe.marker) == 2
    for key in (key1, key2):
        row = _import_row(import_env, key)
        assert row is not None
        assert row.status is ImportStatus.COMPLETED
    assert customer_import._INFLIGHT_KEYS == set()


def test_current_snapshot_race_conflicts_on_the_chunk(
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two imports, distinct keys, one PRE-REGISTERED identity without a
    current snapshot: both pass their snapshot reads, both commit a
    pending snapshot (the rendezvous) and the partial unique index — not
    timing — picks the winner; the loser's chunk rolls back and the
    import conflicts (issue #22, D22), leaving the row ``running`` for a
    converging retry."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key1, key2 = universe.key(), universe.key()
    with import_env() as session:
        register_customer(session, ext)  # identity only: no demo_import snapshot

    rendezvous = threading.Barrier(2)
    real_commit = Session.commit

    def barrier_commit(self: Session) -> None:
        # The filter is exact: the only commits carrying a pending
        # ``CustomerService`` are the two chunk transactions of this test
        # (the identity is pre-registered, so chunk work is snapshot-only,
        # and completion transactions carry nothing pending).
        if any(isinstance(obj, CustomerService) for obj in self.new):
            rendezvous.wait(timeout=10)
        real_commit(self)

    monkeypatch.setattr(Session, "commit", barrier_commit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(import_customers_csv, raw, idempotency_key=key, author="a")
            for key in (key1, key2)
        ]
        reports: list[tuple[ImportReport, bool]] = []
        conflicts: list[ConcurrencyConflictError] = []
        for future in futures:
            try:
                reports.append(future.result(timeout=30))
            except ConcurrencyConflictError as exc:
                conflicts.append(exc)
    assert len(reports) == 1
    assert len(conflicts) == 1
    assert _snapshot_count(import_env, universe.marker) == 1  # loser rolled back
    winner_id = reports[0][0].import_id
    assert winner_id is not None
    with import_env() as session:
        winner_row: CustomerImport | None = session.scalar(
            select(CustomerImport).where(CustomerImport.id == winner_id)
        )
    assert winner_row is not None
    assert winner_row.status is ImportStatus.COMPLETED
    loser_key = key2 if winner_row.idempotency_key == key1 else key1
    loser_row = _import_row(import_env, loser_key)
    assert loser_row is not None
    assert loser_row.status is ImportStatus.RUNNING  # a retry converges
    assert loser_row.report is None
    assert customer_import._INFLIGHT_KEYS == set()


def test_chunk_size_setting_controls_chunk_transactions(
    universe: _Universe,
    import_env: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chunk setting bounds each transaction, never a queue (D21/D24):
    three lines with chunk 2 commit as [2, 1]."""
    exts = universe.exts(3)
    raw = _file([_row(ext) for ext in exts])
    sizes: list[int] = []
    real_chunk = customer_import._process_chunk

    def counting_chunk(chunk: list[customer_import._ValidLine]) -> tuple[int, int, int]:
        sizes.append(len(chunk))
        return real_chunk(chunk)

    monkeypatch.setattr(customer_import, "_process_chunk", counting_chunk)
    with _settings(IMPORT_CHUNK_SIZE=2):
        report, _created = import_customers_csv(
            raw, idempotency_key=universe.key(), author="a"
        )
    assert sizes == [2, 1]
    assert report.counts.inserted == 3


def test_pathological_report_is_bounded_and_deterministic(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """The worst case the caps permit — 9 999 rows (one below
    ``IMPORT_MAX_ROWS``, all invalid, three bad fields each so every
    error entry is heavy): the persisted JSONB and the response carry the
    SAME truncated content — first errors in file order,
    ``errors_truncated`` counting the dropped tail, counts intact, and
    the replay is byte-identical (issue #22, D23; bissection keeps this
    case off the O(n²) truncation the review measured at ~4 min)."""
    rows = [
        _row(
            f"C-{index:05d}",
            gender="Nonsense",
            Partner="Nonsense",
            Dependents="Nonsense",
        )
        for index in range(9_999)
    ]
    raw = _file(rows)
    key = universe.key()
    report, _created = import_customers_csv(raw, idempotency_key=key, author="a")
    assert report.counts.total == 9_999
    assert report.counts.invalid == 9_999
    assert report.errors_total == 9_999
    assert 0 < len(report.errors) < 9_999
    assert report.errors_truncated == 9_999 - len(report.errors)
    assert [error.line for error in report.errors] == list(
        range(1, len(report.errors) + 1)
    )
    assert _customer_exts(import_env, universe.marker) == set()  # nothing written
    row = _import_row(import_env, key)
    assert row is not None
    assert row.report == report.model_dump(mode="json")
    replay, _created = import_customers_csv(raw, idempotency_key=key, author="a")
    assert replay == report  # byte-identical, timestamps included
    fresh, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a"
    )
    assert fresh.errors == report.errors
    assert fresh.counts == report.counts
    assert fresh.errors_truncated == report.errors_truncated


def test_full_telco_import(
    universe: _Universe, import_env: sessionmaker[Session]
) -> None:
    """The real Telco cache imports wholesale (issue #22, D26/proof 11):
    7043 data rows — ids renamed into this test's universe because the
    module database is shared and the semantics under proof are the
    VALUES — all inserted, zero invalid, report persisted equal to the
    response. Skipped offline like the dataset tests (CI runs pytest
    before the training smoke)."""
    if not TELCO_CACHE.is_file():
        pytest.skip("Telco cache ausente neste ambiente")
    lines = TELCO_CACHE.read_text(encoding="utf-8-sig").splitlines()
    header, data = lines[0], lines[1:]
    marker = universe.marker
    renamed = [
        ",".join([f"{marker}-t{index:05d}"] + line.split(",", 1)[1:])
        for index, line in enumerate(data)
    ]
    raw = ("\n".join([header, *renamed]) + "\n").encode("utf-8")
    key = universe.key()
    started = time.perf_counter()
    report, _created = import_customers_csv(
        raw, idempotency_key=key, author="load-test"
    )
    duration = time.perf_counter() - started
    assert report.file_sha256 == hashlib.sha256(raw).hexdigest()
    assert report.counts.total == 7043
    assert report.counts.inserted == 7043
    assert report.counts.updated == 0
    assert report.counts.unchanged == 0
    assert report.counts.invalid == 0
    assert report.counts.blank_skipped == 0
    assert report.errors == []
    assert _customer_exts(import_env, universe.marker) == {
        f"{marker}-t{index:05d}" for index in range(len(data))
    }
    assert _snapshot_count(import_env, universe.marker) == 7043
    row = _import_row(import_env, key)
    assert row is not None
    assert row.report == report.model_dump(mode="json")
    print(f"\nfull Telco import took {duration:.2f}s")  # runtime evidence


def test_imported_snapshots_feed_the_scorer(
    universe: _Universe,
    import_env: sessionmaker[Session],
    published_models_dir: Path,
) -> None:
    """D26 closes the loop ingest → batch: the import's snapshots are the
    batch universe of ``demo_import`` and each attributes dict passes
    through the serving preprocessor unchanged (the convention's mapping
    duty, issue #22 D20) — and the published model scores it."""
    exts = universe.exts(3)
    raw = _file([_row(ext) for ext in exts])
    report, _created = import_customers_csv(
        raw, idempotency_key=universe.key(), author="a"
    )
    assert report.counts.inserted == 3
    loaded = load_active_model(model_path=published_models_dir, model_version="v1")
    preprocessor = _unwrap_pipeline(loaded.scorer).named_steps["preprocessor"]
    with import_env() as session:
        candidates = fetch_batch_candidates(session, DataOrigin.DEMO_IMPORT)
    assert [candidate.customer_id_ext for candidate in candidates] == sorted(exts)
    for candidate in candidates:
        assert candidate.features == _canonical_attributes()
        transformed = _transform_row(preprocessor, candidate.features)
        assert transformed.shape[0] == 1
        probability = loaded.predict_proba(dict(candidate.features))
        assert 0.0 <= probability <= 1.0
