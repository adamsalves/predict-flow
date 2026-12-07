"""customer_imports schema and the widened origin domain (issue #22).

Migration-level proofs read the database catalog (``pg_constraint``/
``pg_indexes``), never the migration file (lesson of PR #48: only the
catalog proves a constraint exists). The origin-domain swap is proven by
behavior too: a real INSERT with ``demo_import`` lands, an invented
origin violates the named CHECK, and the downgrade restores the old
domain (the same INSERT now violates).
"""

import os
import re
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.constraints import violated_constraint
from app.models import CustomerImport, DataOrigin, ImportStatus, JsonValue
from app.models.base import Base
from tests.conftest import _alembic_config
from tests.test_batch_migration import _constraint_names
from tests.test_migrations import _index_names, _table_names

PARENT = "533ead0a16ce"
IMPORT_TABLES = {"customer_imports"}

# The widened origin domain the migration's swap must produce, and the
# exact pre-revision set the downgrade must restore. Member-set
# exactness on both sides: a presence probe passes a list with a bogus
# extra member (surviving mutants in triage — absence is not exactness).
WIDENED_ORIGIN_MEMBERS = frozenset(
    {"demo_backfill", "demo_import", "historical_test", "prospective"}
)
ORIGINAL_ORIGIN_MEMBERS = frozenset({"demo_backfill", "historical_test", "prospective"})

# Every catalog CHECK built from the DataOrigin domain (the migration's
# inventory): three ``data_origin`` columns plus the nullable
# ``outcome_origin`` of ``churn_predictions``, which shares the Python
# enum and must widen with them.
ORIGIN_CHECKS = {
    "ck_customer_services_data_origin",
    "ck_churn_predictions_data_origin",
    "ck_churn_predictions_outcome_origin",
    "ck_batches_data_origin",
}

# A row the ``churn_predictions`` CHECKs accept in every other respect:
# the origin is the only variable under test (raw SQL on purpose — the
# database, not the Python enum, is the final protection, ADR-0014).
_PREDICTION_INSERT = (
    "INSERT INTO churn_predictions ("
    " model_version, churn_probability, factors, feature_snapshot,"
    " feature_schema_version, feature_schema_digest, factors_schema_digest,"
    " data_origin, score_at"
    ") VALUES ("
    " 'v1', 0.5, '{\"method\": \"linear\"}', '{\"tenure\": 12}',"
    " '1', :digest, :digest, :origin, now()"
    ")"
)


def _check_definitions(url: str, names: set[str]) -> dict[str, str]:
    """The named CHECK constraints mapped to their catalog definitions."""
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
                    " WHERE contype = 'c' AND conname = ANY(:names)"
                ),
                {"names": sorted(names)},
            )
            return {str(row[0]): str(row[1]) for row in rows}
    finally:
        engine.dispose()


def _quoted_members(definition: str) -> frozenset[str]:
    """The quoted string literals of a CHECK definition — the member
    list Postgres stores as ``= ANY(ARRAY[...])``."""
    return frozenset(re.findall(r"'([a-z_]+)'", definition))


def _constraints_mentioning(url: str, needle: str) -> set[str]:
    """Names of every catalog constraint whose definition cites ``needle``."""
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text(
                    "SELECT conname FROM pg_constraint"
                    " WHERE pg_get_constraintdef(oid) LIKE :pattern"
                ),
                {"pattern": f"%{needle}%"},
            )
            return {str(row[0]) for row in rows}
    finally:
        engine.dispose()


def _comparable(expression: str) -> str:
    """A comparable form of a CHECK expression: lowercase, type casts and
    parentheses stripped, whitespace collapsed. The model and the
    migration carry the same source text for every registry CHECK, and
    Postgres stores that text verbatim — rewriting only the enum IN
    lists (excluded below) and its own casts — so stripping parentheses
    never regroups one side differently from the other, including for
    the multi-term ``report_completed_bundle``."""
    lowered = expression.lower()
    lowered = re.sub(r"::[a-z]+", "", lowered)
    lowered = lowered.translate(str.maketrans("()", "  "))
    if lowered.startswith("check "):
        # pg_get_constraintdef prefixes the definition with the keyword;
        # the model side carries none.
        lowered = lowered[len("check ") :]
    return " ".join(lowered.split())


def test_import_schema_upgrades_and_downgrades_to_parent(
    fresh_db_url: str,
) -> None:
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    assert IMPORT_TABLES <= _table_names(fresh_db_url)
    # Reversal is exact: the parent revision leaves no registry table
    # behind, and no catalog constraint still cites the import origin.
    command.downgrade(config, PARENT)
    assert IMPORT_TABLES.isdisjoint(_table_names(fresh_db_url))
    assert _constraints_mentioning(fresh_db_url, "demo_import") == set()
    command.upgrade(config, "head")
    assert IMPORT_TABLES <= _table_names(fresh_db_url)


def test_origin_checks_keep_their_names_and_gain_demo_import(
    fresh_db_url: str,
) -> None:
    """The swap preserves the exact catalog names (lesson of PR #48: the
    enum CHECK is emitted with the type DDL and never shows up in the
    autogenerate diff — the catalog is the inventory) and widens every
    CHECK built from the DataOrigin domain. The member set is asserted
    exactly, not by presence: a widened list carrying a bogus extra
    member would pass a substring probe (killed mutants in triage)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    definitions = _check_definitions(fresh_db_url, ORIGIN_CHECKS)
    assert set(definitions) == ORIGIN_CHECKS
    for name, definition in definitions.items():
        assert _quoted_members(definition) == WIDENED_ORIGIN_MEMBERS, name
    # The registry's own origin CHECK carries the Python enum's member
    # set on both sides: the model derives it from the enum, the
    # migration from its hard-coded list — exact-set equality pins them
    # together (an enum drifting from the migration passes the alembic
    # check gate and the name parity alike).
    registry = _check_definitions(fresh_db_url, {"ck_customer_imports_origin"})
    column_type = Base.metadata.tables["customer_imports"].c.origin.type
    assert isinstance(column_type, sa.Enum)
    model_members = set(column_type.enums)
    assert _quoted_members(registry["ck_customer_imports_origin"]) == model_members


def test_model_declares_exactly_the_catalog_checks(fresh_db_url: str) -> None:
    """The ORM metadata mirrors the migration's named CHECKs and UNIQUEs,
    both ways. The ``alembic check`` gate does not compare CHECK
    constraints (verified: removing one from the model passes the gate),
    so this parity is what keeps a future autogenerate from dropping
    one."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    table = Base.metadata.tables["customer_imports"]
    model_checks = {
        str(constraint.name)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    assert model_checks == _constraint_names(fresh_db_url, "customer_imports", "c")
    # The key's unique constraint is part of the same promise: the
    # service resolves the first-write race by the driver-reported name,
    # so a model side renamed away from the catalog would break that
    # translation invisibly (killed mutant: renamed unique in the model).
    model_uniques = {
        str(constraint.name)
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert model_uniques == _constraint_names(fresh_db_url, "customer_imports", "u")


def test_model_checks_mean_what_the_catalog_enforces(fresh_db_url: str) -> None:
    """Content parity, not just name parity: the model's CHECK condition
    is what the catalog enforces, compared through the normalized forms.
    A model side that drifts — an inverted bundle, a relaxed bound —
    passes the name parity AND the ``alembic check`` gate alike (both
    re-proven by mutation: the gate compares unique constraints by name
    but never CHECK contents), so this test is the guard the schema
    actually has. The enum CHECKs are excluded: Postgres rewrites their
    IN list to the stored ``= ANY(ARRAY[...])`` form."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    table = Base.metadata.tables["customer_imports"]
    model_checks = {
        str(constraint.name): str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
        and "IN (" not in str(constraint.sqltext)
    }
    catalog = _check_definitions(fresh_db_url, set(model_checks))
    assert set(catalog) == set(model_checks)
    for name, sqltext in model_checks.items():
        assert _comparable(sqltext) == _comparable(catalog[name]), name


def test_customer_imports_indexes_are_minimal(fresh_db_url: str) -> None:
    """Only the key's unique index exists (issue #22): there is no
    listing in scope and the registry is addressed by key or id — every
    additional index would be speculative weight."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    indexes = _index_names(fresh_db_url, "customer_imports")
    assert indexes == {
        "pk_customer_imports",
        "uq_customer_imports_idempotency_key",
    }


def test_idempotency_key_unique_in_catalog(fresh_db_url: str) -> None:
    """The key's unique constraint is named and real: the follow-up
    service resolves the concurrent first-write race by reading the
    driver-reported name (ADR-0014, issue #22 D4)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    assert "uq_customer_imports_idempotency_key" in _constraint_names(
        fresh_db_url, "customer_imports", "u"
    )


def test_customer_imports_has_no_customer_fk(fresh_db_url: str) -> None:
    """The registry records the operation, not the customers it wrote:
    nothing to cascade or restrict (same posture as
    ``outcome_idempotency``, ADR-0015)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    assert _constraint_names(fresh_db_url, "customer_imports", "f") == set()


def test_demo_import_is_accepted_in_predictions(db_session: Session) -> None:
    """The widened CHECK accepts the origin the import writes: a real
    INSERT lands with ``demo_import`` — not just the Python enum
    (issue #22 D1)."""
    nested = db_session.begin_nested()
    db_session.execute(
        sa.text(_PREDICTION_INSERT),
        {"origin": "demo_import", "digest": "a" * 64},
    )
    stored = db_session.execute(
        sa.text(
            "SELECT count(*) FROM churn_predictions WHERE data_origin = 'demo_import'"
        )
    ).scalar_one()
    nested.rollback()
    assert stored == 1


def test_invented_origin_hits_the_named_check_in_predictions(
    db_session: Session,
) -> None:
    """A value outside the widened domain violates the CHECK that carries
    the column's name: the database, not the Python enum, is the final
    protection (ADR-0014)."""
    nested = db_session.begin_nested()
    try:
        db_session.execute(
            sa.text(_PREDICTION_INSERT),
            {"origin": "csv_import", "digest": "a" * 64},
        )
    except IntegrityError as exc:
        nested.rollback()
        assert violated_constraint(exc) == "ck_churn_predictions_data_origin"
    else:
        nested.commit()
        pytest.fail("invented origin accepted")


def test_downgrade_restores_the_rejecting_origin_check(fresh_db_url: str) -> None:
    """Restoration is behavioral, not textual: after the downgrade the
    origin the import writes violates the restored CHECK, while the
    pre-revision members still land."""
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    command.downgrade(config, PARENT)
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(
                    sa.text(_PREDICTION_INSERT),
                    {"origin": "demo_import", "digest": "a" * 64},
                )
            except IntegrityError as exc:
                transaction.rollback()
                assert violated_constraint(exc) == "ck_churn_predictions_data_origin"
            else:
                transaction.rollback()
                pytest.fail("demo_import accepted after downgrade")
        # The original domain is intact: the backfill origin still lands.
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(
                sa.text(_PREDICTION_INSERT),
                {"origin": "demo_backfill", "digest": "a" * 64},
            )
            transaction.rollback()
        # Exactness on the way down too (killed mutant: a downgrade
        # restoring a bogus member passes an absence probe): the four
        # CHECKs go back to the pre-revision member set, no extras.
        restored = _check_definitions(fresh_db_url, ORIGIN_CHECKS)
        assert set(restored) == ORIGIN_CHECKS
        for name, definition in restored.items():
            assert _quoted_members(definition) == ORIGINAL_ORIGIN_MEMBERS, name
    finally:
        engine.dispose()


# --- Row behavior of the registry (real Postgres, ADR-0012) ---

_STARTED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
_COMPLETED_AT = datetime(2026, 12, 1, 12, 5, tzinfo=UTC)
_REPORT: dict[str, JsonValue] = {
    "counts": {"inserted": 3, "updated": 0, "unchanged": 1, "invalid": 0}
}

# A raw registry insert the CHECKs judge by value: the Python enum never
# sees the statement, so the named CHECKs are the only protection in play.
_IMPORT_INSERT = (
    "INSERT INTO customer_imports ("
    " idempotency_key, file_sha256, origin, author, status, report, started_at"
    ") VALUES (:key, :sha, :origin, :author, :status, CAST(:report AS jsonb), now())"
)


def _import_row(**overrides: object) -> CustomerImport:
    """A valid running import: the shape the service's first transaction
    persists (issue #22 D3)."""
    row = CustomerImport(
        idempotency_key=f"key-{uuid.uuid4().hex[:8]}",
        file_sha256="a" * 64,
        origin=DataOrigin.DEMO_IMPORT,
        author="ops",
        status=ImportStatus.RUNNING,
        started_at=_STARTED_AT,
    )
    for field, value in overrides.items():
        setattr(row, field, value)
    return row


def _violated_by(session: Session, statement: str, params: dict[str, object]) -> str:
    """Run a raw INSERT inside a savepoint; return the violated
    constraint's driver-reported name or fail when the insert lands."""
    nested = session.begin_nested()
    try:
        session.execute(sa.text(statement), params)
    except IntegrityError as exc:
        nested.rollback()
        name = violated_constraint(exc)
        assert name is not None, "driver did not report the violated constraint"
        return name
    else:
        nested.commit()
        pytest.fail(f"insert accepted: {statement}")


def test_running_row_is_accepted(db_session: Session) -> None:
    db_session.add(_import_row())
    db_session.flush()


def test_completed_row_with_report_is_accepted(db_session: Session) -> None:
    db_session.add(
        _import_row(
            status=ImportStatus.COMPLETED,
            report=_REPORT,
            completed_at=_COMPLETED_AT,
        )
    )
    db_session.flush()


def test_column_defaults_are_served_by_the_database(db_session: Session) -> None:
    """``id`` comes from ``gen_random_uuid`` and the timestamps from
    ``now()``: the defaults exist in the catalog (not just the model —
    that distinction is what the title claims), and a row inserted
    without them receives the values."""
    defaults = {
        str(row[0]): str(row[1])
        for row in db_session.execute(
            sa.text(
                "SELECT column_name, column_default FROM information_schema.columns"
                " WHERE table_name = 'customer_imports'"
                " AND column_default IS NOT NULL"
            )
        )
    }
    assert "gen_random_uuid" in defaults["id"], defaults
    for column in ("created_at", "updated_at"):
        assert "now()" in defaults[column], (column, defaults)
    row = _import_row()
    db_session.add(row)
    db_session.flush()
    assert isinstance(row.id, uuid.UUID)
    assert row.completed_at is None
    assert row.report is None


def test_invented_status_hits_the_named_check(db_session: Session) -> None:
    # The bundle abstains on statuses outside the domain (its first
    # term), so the status CHECK — not the bundle — is the constraint
    # the invented value violates (Postgres reports one violated CHECK
    # per statement; deterministic attribution keeps the name usable).
    assert (
        _violated_by(
            db_session,
            _IMPORT_INSERT,
            {
                "key": "k",
                "sha": "a" * 64,
                "origin": "demo_import",
                "author": "ops",
                "status": "pending",
                "report": "{}",
            },
        )
        == "ck_customer_imports_status"
    )


def test_invented_origin_hits_the_named_check_in_the_registry(
    db_session: Session,
) -> None:
    """The registry's own origin CHECK carries the same widened domain:
    an invented origin violates it by name (issue #22 D1)."""
    assert (
        _violated_by(
            db_session,
            _IMPORT_INSERT,
            {
                "key": "k",
                "sha": "a" * 64,
                "origin": "csv_import",
                "author": "ops",
                "status": "running",
                "report": None,
            },
        )
        == "ck_customer_imports_origin"
    )


def test_running_row_with_report_rejected(db_session: Session) -> None:
    """The bundle is bidirectional: a report on a running row is the same
    fabricated history in the other direction — the report belongs to
    the transaction that completes the run (issue #22 D3)."""
    assert (
        _violated_by(
            db_session,
            _IMPORT_INSERT,
            {
                "key": "k",
                "sha": "a" * 64,
                "origin": "demo_import",
                "author": "ops",
                "status": "running",
                "report": "{}",
            },
        )
        == "ck_customer_imports_report_completed_bundle"
    )


def test_completed_without_report_rejected(db_session: Session) -> None:
    """A reportless completion is the fabricated history the bundle
    forbids: the crash window ends in ``running``, never in a mute
    ``completed`` (issue #22 D3)."""
    db_session.add(_import_row(status=ImportStatus.COMPLETED))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_completed_at_before_started_at_rejected(db_session: Session) -> None:
    """A completion stamped before the run started is impossible history
    (the same ``*_window_order`` form as the validity windows)."""
    db_session.add(
        _import_row(
            status=ImportStatus.COMPLETED,
            report=_REPORT,
            started_at=_COMPLETED_AT,
            completed_at=_STARTED_AT,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


@pytest.mark.parametrize("bytes_count", [20000, 12000])
def test_report_over_limit_rejected(db_session: Session, bytes_count: int) -> None:
    # Random hex stays incompressible, so the limit applies either way
    # (lesson of issue #7/PR #48: ``pg_column_size`` measures the
    # uncompressed value at write time). The smaller blob (24 KB when
    # hexed) pins the boundary at 16 KB — a relaxed 32 KB limit would
    # accept it.
    db_session.add(
        _import_row(
            status=ImportStatus.COMPLETED,
            report={"blob": os.urandom(bytes_count).hex()},
            completed_at=_COMPLETED_AT,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_small_report_accepted(db_session: Session) -> None:
    db_session.add(
        _import_row(
            status=ImportStatus.COMPLETED,
            report={"blob": os.urandom(2000).hex()},
            completed_at=_COMPLETED_AT,
        )
    )
    db_session.flush()


def test_non_hex_file_sha256_rejected(db_session: Session) -> None:
    db_session.add(_import_row(file_sha256="z" * 64))
    with pytest.raises(IntegrityError):
        db_session.flush()


@pytest.mark.parametrize("author", ["", "   "])
def test_blank_author_rejected(db_session: Session, author: str) -> None:
    db_session.add(_import_row(author=author))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_duplicate_key_reports_the_unique_name(db_session: Session) -> None:
    """The service of the follow-up PR resolves the concurrent first-write
    race by this driver-reported name (ADR-0014, issue #22 D4): the
    unique constraint is readable, not an anonymous index violation."""
    key = f"key-{uuid.uuid4().hex[:8]}"
    db_session.add(_import_row(idempotency_key=key))
    db_session.flush()
    db_session.add(_import_row(idempotency_key=key))
    with pytest.raises(IntegrityError) as excinfo:
        db_session.flush()
    assert violated_constraint(excinfo.value) == "uq_customer_imports_idempotency_key"
