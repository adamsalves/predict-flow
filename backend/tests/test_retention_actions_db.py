"""retention_actions schema: catalog proofs and row behavior (issue #19).

Migration-level proofs read the database catalog (``pg_constraint``/
``pg_indexes``/``pg_trigger``/``pg_proc``), never the migration file
(lesson of PR #48: only the catalog proves a constraint exists).
Row behavior runs against a real Postgres (ADR-0012).
"""

import sqlalchemy as sa
from alembic import command

from tests.conftest import _alembic_config
from tests.test_batch_migration import _constraint_names, _fk_delete_rules
from tests.test_migrations import _table_names

PARENT = "0fc04b0925d0"
RETENTION_TABLES = {
    "retention_actions",
    "retention_action_events",
    "retention_action_idempotency",
}
TRIGGER_FUNCTION = "prevent_retention_action_event_mutation"
RETENTION_FKS = {
    "fk_retention_actions_prediction_id_churn_predictions",
    "fk_retention_actions_customer_id_customers",
    "fk_retention_action_events_action_id_retention_actions",
    "fk_retention_action_idempotency_action_id_retention_actions",
}


def test_retention_events_trigger_and_function_in_catalog(fresh_db_url: str) -> None:
    """Append-only enforcement is structural (ADR-0014 L19): the trigger
    and its plpgsql function exist in the catalog, not only in intent."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            triggers = {
                str(row[0])
                for row in connection.execute(
                    sa.text(
                        "SELECT tgname FROM pg_trigger"
                        " WHERE tgrelid = 'retention_action_events'::regclass"
                        " AND NOT tgisinternal"
                    )
                )
            }
            functions = {
                str(row[0])
                for row in connection.execute(
                    sa.text("SELECT proname FROM pg_proc WHERE proname = :fn"),
                    {"fn": TRIGGER_FUNCTION},
                )
            }
    finally:
        engine.dispose()
    assert triggers == {"retention_action_events_immutable"}
    assert functions == {TRIGGER_FUNCTION}


def test_retention_schema_downgrades_to_parent(fresh_db_url: str) -> None:
    """Reversal is exact: the parent revision leaves no retention object
    behind — not the tables, not the trigger function (the trigger dies
    with its table)."""
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    assert RETENTION_TABLES <= _table_names(fresh_db_url)
    command.downgrade(config, PARENT)
    assert RETENTION_TABLES.isdisjoint(_table_names(fresh_db_url))
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            leftovers = connection.execute(
                sa.text("SELECT count(*) FROM pg_proc WHERE proname = :fn"),
                {"fn": TRIGGER_FUNCTION},
            ).scalar()
    finally:
        engine.dispose()
    assert leftovers == 0


def test_retention_foreign_keys_restrict_delete(fresh_db_url: str) -> None:
    """Deletion never orphans history (ADR-0015): every retention FK is
    RESTRICT, verified by the catalog's delete rule, not by the file."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    rules = _fk_delete_rules(fresh_db_url)
    assert RETENTION_FKS <= rules.keys()
    assert all(rules[name] == "r" for name in RETENTION_FKS)


def test_retention_enum_checks_are_per_column(fresh_db_url: str) -> None:
    """Every enum column carries its own CHECK (lesson of PR #48:
    ``retention_actions`` holds two columns of the ``action_type`` domain
    — ``action_type`` and ``suggested_action_type`` — and the CHECK name
    must be per column)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    actions = _constraint_names(fresh_db_url, "retention_actions", "c")
    assert {
        "ck_retention_actions_action_type",
        "ck_retention_actions_suggested_action_type",
        "ck_retention_actions_status",
        "ck_retention_actions_decision",
    } <= actions
    assert {
        "ck_retention_action_events_event_type",
        "ck_retention_action_events_payload_object_limit",
        "ck_retention_action_events_actor_non_empty",
    } <= _constraint_names(fresh_db_url, "retention_action_events", "c")
    assert {
        "ck_retention_action_idempotency_operation",
        "ck_retention_action_idempotency_payload_sha256_hex",
    } <= _constraint_names(fresh_db_url, "retention_action_idempotency", "c")


def test_retention_action_idempotency_key_unique_in_catalog(fresh_db_url: str) -> None:
    """The key's unique constraint is named and real: the follow-up
    service resolves the concurrent first-write race by reading the
    driver-reported name (ADR-0014)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    assert "uq_retention_action_idempotency_key" in _constraint_names(
        fresh_db_url, "retention_action_idempotency", "u"
    )
