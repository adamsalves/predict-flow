"""customer_imports schema and the widened origin domain (issue #22).

Migration-level proofs read the database catalog (``pg_constraint``/
``pg_indexes``), never the migration file (lesson of PR #48: only the
catalog proves a constraint exists). The origin-domain swap is proven by
behavior too: a real INSERT with ``demo_import`` lands, an invented
origin violates the named CHECK, and the downgrade restores the old
domain (the same INSERT now violates).
"""

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.constraints import violated_constraint
from app.models.base import Base
from tests.conftest import _alembic_config
from tests.test_batch_migration import _constraint_names
from tests.test_migrations import _index_names, _table_names

PARENT = "533ead0a16ce"
IMPORT_TABLES = {"customer_imports"}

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


def test_import_schema_upgrades_and_downgrades_to_parent(
    fresh_db_url: str,
) -> None:
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    assert IMPORT_TABLES <= _table_names(fresh_db_url)
    # Reversal is exact: the parent revision leaves the registry table
    # (and its only index) behind, and no catalog constraint still cites
    # the import origin.
    command.downgrade(config, PARENT)
    assert IMPORT_TABLES.isdisjoint(_table_names(fresh_db_url))
    assert "uq_customer_imports_idempotency_key" not in _index_names(
        fresh_db_url, "customer_imports"
    )
    assert _constraints_mentioning(fresh_db_url, "demo_import") == set()
    command.upgrade(config, "head")
    assert IMPORT_TABLES <= _table_names(fresh_db_url)


def test_origin_checks_keep_their_names_and_gain_demo_import(
    fresh_db_url: str,
) -> None:
    """The swap preserves the exact catalog names (lesson of PR #48: the
    enum CHECK is emitted with the type DDL and never shows up in the
    autogenerate diff — the catalog is the inventory) and widens every
    CHECK built from the DataOrigin domain, keeping the pre-existing
    members accepted."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    definitions = _check_definitions(fresh_db_url, ORIGIN_CHECKS)
    assert set(definitions) == ORIGIN_CHECKS
    for name, definition in definitions.items():
        assert "demo_import" in definition, name
        for member in ("demo_backfill", "historical_test", "prospective"):
            assert member in definition, name


def test_model_declares_exactly_the_catalog_checks(fresh_db_url: str) -> None:
    """The ORM metadata mirrors the migration's named CHECKs, both ways.
    The ``alembic check`` gate does not compare CHECK constraints
    (verified: removing one from the model passes the gate), so this
    parity is what keeps a future autogenerate from dropping one."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    table = Base.metadata.tables["customer_imports"]
    model_checks = {
        str(constraint.name)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    assert model_checks == _constraint_names(fresh_db_url, "customer_imports", "c")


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
    finally:
        engine.dispose()
