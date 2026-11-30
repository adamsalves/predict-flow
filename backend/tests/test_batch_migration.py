"""Batch schema migration: upgrade, exact downgrade and catalog (#18).

Constraint and index behavior is verified in the database catalog
(``pg_constraint``/``pg_indexes``), never assumed from the migration
file (lesson of PR #48: the ORM's ``create_constraint`` is what makes an
enum CHECK real — only the catalog can prove it exists).
"""

import sqlalchemy as sa
from alembic import command

from tests.conftest import _alembic_config
from tests.test_migrations import _index_names, _table_names

PARENT = "c4d92ab71f05"
BATCH_TABLES = {"batches", "batch_items"}
EXPOSURE_INDEX = "ix_churn_predictions_exposure"
BATCH_FKS = {
    "fk_batch_items_batch_id_batches",
    "fk_batch_items_customer_id_customers",
    "fk_batch_items_churn_prediction_id_churn_predictions",
    "fk_churn_predictions_batch_id_batches",
}


def _column_exists(url: str, table: str, column: str) -> bool:
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT 1 FROM information_schema.columns"
                    " WHERE table_name = :table AND column_name = :column"
                ),
                {"table": table, "column": column},
            ).first()
            return row is not None
    finally:
        engine.dispose()


def _constraint_names(url: str, table: str, contype: str) -> set[str]:
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text(
                    "SELECT conname FROM pg_constraint"
                    f" WHERE conrelid = '{table}'::regclass AND contype = '{contype}'"
                )
            )
            return {str(row[0]) for row in rows}
    finally:
        engine.dispose()


def _fk_delete_rules(url: str) -> dict[str, str]:
    """Every FK of the database mapped to its ON DELETE rule code."""
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text(
                    "SELECT conname, confdeltype FROM pg_constraint"
                    " WHERE contype = 'f'"
                )
            )
            return {str(row[0]): str(row[1]) for row in rows}
    finally:
        engine.dispose()


def _index_definition(url: str, name: str) -> str:
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"),
                {"name": name},
            ).first()
            assert row is not None, f"index {name} not found in the catalog"
            return str(row[0])
    finally:
        engine.dispose()


def test_batch_schema_upgrades_and_downgrades_to_parent(
    fresh_db_url: str,
) -> None:
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    assert BATCH_TABLES <= _table_names(fresh_db_url)
    # Reversal is exact: the parent revision leaves no batch objects
    # behind — not the tables, not the column, not the index or FK.
    command.downgrade(config, PARENT)
    assert BATCH_TABLES.isdisjoint(_table_names(fresh_db_url))
    assert not _column_exists(fresh_db_url, "churn_predictions", "monthly_charges")
    assert EXPOSURE_INDEX not in _index_names(fresh_db_url, "churn_predictions")
    assert not BATCH_FKS & set(_fk_delete_rules(fresh_db_url))
    command.upgrade(config, "head")
    assert BATCH_TABLES <= _table_names(fresh_db_url)


def test_batch_enum_checks_exist_in_the_database(fresh_db_url: str) -> None:
    """Enum CHECKs live in the catalog, not only in the ORM (PR #48 lesson:
    without ``create_constraint`` the database accepts any string)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    batches_checks = _constraint_names(fresh_db_url, "batches", "c")
    assert {"ck_batches_kind", "ck_batches_status", "ck_batches_data_origin"} <= (
        batches_checks
    )
    assert "ck_batch_items_status" in _constraint_names(
        fresh_db_url, "batch_items", "c"
    )


def test_batch_foreign_keys_restrict_delete(fresh_db_url: str) -> None:
    """Deletion never orphans history (ADR-0015): every batch FK is
    RESTRICT, verified by the catalog's delete rule, not by the file."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    rules = _fk_delete_rules(fresh_db_url)
    assert BATCH_FKS <= rules.keys()
    assert all(rules[name] == "r" for name in BATCH_FKS)


def test_batch_items_pair_is_unique(fresh_db_url: str) -> None:
    command.upgrade(_alembic_config(fresh_db_url), "head")
    constraints = _constraint_names(fresh_db_url, "batch_items", "u")
    assert "uq_batch_items_batch_customer" in constraints


def test_monthly_charges_is_a_stored_generated_column(fresh_db_url: str) -> None:
    command.upgrade(_alembic_config(fresh_db_url), "head")
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT is_generated, generation_expression, data_type,"
                    " is_nullable FROM information_schema.columns"
                    " WHERE table_name = 'churn_predictions'"
                    " AND column_name = 'monthly_charges'"
                )
            ).one()
    finally:
        engine.dispose()
    assert row.is_generated == "ALWAYS"
    assert "MonthlyCharges" in row.generation_expression
    assert row.data_type == "numeric"
    assert row.is_nullable == "YES"


def test_exposure_index_definition_is_in_the_catalog(fresh_db_url: str) -> None:
    """Exposure ranking (issue #18, D6): partial index over current
    customer-bound rows, exposure expression ordered DESC NULLS LAST —
    in DESC order Postgres puts NULL first by default, so the explicit
    clause is what keeps a prediction without the feature off the top."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    definition = _index_definition(fresh_db_url, EXPOSURE_INDEX)
    # Substrings, not the exact DDL: Postgres normalizes the stored
    # expression (adds the float8 cast and parentheses per version).
    assert "churn_probability" in definition and "monthly_charges" in definition
    assert "DESC NULLS LAST" in definition
    assert "is_current" in definition and "customer_id IS NOT NULL" in definition
