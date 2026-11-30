"""Batch reconciliation data-migration (issue #18).

Batches existed as bare UUIDs on ``churn_predictions`` before the batch
schema; the migration derives one honest ``completed`` row per batch
from the rows that exist. Both paths run against a database built by the
real migration: the empty database (zero rows inserted, idempotent by
construction) and a database seeded at the parent revision, where
``batch_id`` is still a bare UUID.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError

from tests.conftest import _alembic_config

PARENT = "c4d92ab71f05"


def _row_count(url: str, table: str) -> int:
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            return int(
                connection.execute(
                    sa.text(f"SELECT count(*) FROM {table}")
                ).scalar_one()
            )
    finally:
        engine.dispose()


def _seed_predictions_at_parent(
    url: str,
    *,
    batch_id: uuid.UUID | None,
    count: int,
    first_score_at: datetime,
    data_origin: str = "historical_test",
) -> None:
    """Rows written straight into the parent schema, where batch_id is a
    bare UUID (the FK and the batches table do not exist yet)."""
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            customer_id = connection.execute(
                sa.text(
                    "INSERT INTO customers (customer_id_ext)"
                    " VALUES (:ext) RETURNING id"
                ),
                {"ext": f"C-REC-{uuid.uuid4().hex[:8]}"},
            ).scalar_one()
            for offset in range(count):
                moment = first_score_at + timedelta(days=offset)
                connection.execute(
                    sa.text(
                        "INSERT INTO churn_predictions ("
                        " customer_id, batch_id, model_version, churn_probability,"
                        " factors, feature_snapshot, feature_schema_version,"
                        " feature_schema_digest, factors_schema_digest, data_origin,"
                        " score_at, created_at"
                        ") VALUES ("
                        " :customer_id, :batch_id, 'v1', 0.5,"
                        " :factors, :snapshot, '1', :digest, :digest, :origin,"
                        " :moment, :moment"
                        ")"
                    ),
                    {
                        "customer_id": customer_id,
                        "batch_id": batch_id,
                        "factors": '{"method": "linear"}',
                        "snapshot": '{"MonthlyCharges": 89.5}',
                        "digest": "c" * 64,
                        "origin": data_origin,
                        "moment": moment,
                    },
                )
    finally:
        engine.dispose()


def test_reconciliation_of_empty_database_inserts_nothing(
    fresh_db_url: str,
) -> None:
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, PARENT)
    command.upgrade(config, "head")
    assert _row_count(fresh_db_url, "batches") == 0
    assert _row_count(fresh_db_url, "batch_items") == 0


def test_reconciliation_derives_batch_row_from_existing_predictions(
    fresh_db_url: str,
) -> None:
    """The backfill batch predates the registry: the migration derives one
    honest ``completed`` row from the predictions that exist (counts and
    timestamps from the rows, payload digest NULL because the CLI of
    issue #10 never recorded one) — and rows without a batch_id form no
    batch. The FK is active afterwards."""
    batch_id = uuid.uuid5(uuid.NAMESPACE_URL, "pf-test:reconciliation")
    first = datetime(2026, 6, 1, tzinfo=UTC)
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, PARENT)
    _seed_predictions_at_parent(
        fresh_db_url, batch_id=batch_id, count=2, first_score_at=first
    )
    _seed_predictions_at_parent(
        fresh_db_url, batch_id=None, count=1, first_score_at=first
    )
    command.upgrade(config, "head")
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT id, kind, model_version, data_origin, status,"
                    " total_items, processed_items, failed_items, payload_digest,"
                    " started_at, finished_at FROM batches"
                )
            ).one()
            # The FK is live: a valid reference is accepted...
            connection.execute(
                sa.text(
                    "INSERT INTO churn_predictions ("
                    " customer_id, batch_id, model_version, churn_probability,"
                    " factors, feature_snapshot, feature_schema_version,"
                    " feature_schema_digest, factors_schema_digest, data_origin,"
                    " score_at) SELECT c.id, :batch_id, 'v1', 0.5,"
                    " '{}'::jsonb, '{}'::jsonb, '1', :d1, :d2,"
                    " 'historical_test', now() FROM customers c"
                    " WHERE c.customer_id_ext LIKE 'C-REC-%' LIMIT 1"
                ),
                {"batch_id": batch_id, "d1": "a" * 64, "d2": "b" * 64},
            )
            connection.commit()
            # ...and an unknown one is rejected by the new FK.
            with pytest.raises(IntegrityError):
                with connection.begin():
                    connection.execute(
                        sa.text(
                            "INSERT INTO churn_predictions ("
                            " customer_id, batch_id, model_version,"
                            " churn_probability, factors, feature_snapshot,"
                            " feature_schema_version, feature_schema_digest,"
                            " factors_schema_digest, data_origin, score_at)"
                            " SELECT c.id, :batch_id, 'v1', 0.5, '{}'::jsonb,"
                            " '{}'::jsonb, '1', :d1, :d2, 'historical_test', now()"
                            " FROM customers c WHERE c.customer_id_ext LIKE 'C-REC-%'"
                            " LIMIT 1"
                        ),
                        {
                            "batch_id": uuid.uuid4(),
                            "d1": "a" * 64,
                            "d2": "b" * 64,
                        },
                    )
    finally:
        engine.dispose()
    assert row.id == batch_id
    assert row.kind == "backfill"
    assert row.model_version == "v1"
    assert row.data_origin == "historical_test"
    assert row.status == "completed"
    assert row.total_items == 2 and row.processed_items == 2
    assert row.failed_items == 0
    assert row.payload_digest is None
    # Timestamps come from the batch's own rows: the first score moment
    # starts the batch, the last one finishes it.
    assert row.started_at == first
    assert row.finished_at == first + timedelta(days=1)


def test_reconciliation_fails_loudly_when_batch_spans_two_origins(
    fresh_db_url: str,
) -> None:
    """A batch_id covers one origin/model by construction (the backfill CLI
    segregates per origin, issue #10): grouping by all three keeps the
    invariant loud — the duplicated id breaks the PK and the migration
    fails instead of collapsing the row into MIN() aggregates."""
    batch_id = uuid.uuid5(uuid.NAMESPACE_URL, "pf-test:two-origins")
    first = datetime(2026, 6, 1, tzinfo=UTC)
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, PARENT)
    _seed_predictions_at_parent(
        fresh_db_url,
        batch_id=batch_id,
        count=1,
        first_score_at=first,
        data_origin="historical_test",
    )
    _seed_predictions_at_parent(
        fresh_db_url,
        batch_id=batch_id,
        count=1,
        first_score_at=first,
        data_origin="demo_backfill",
    )
    with pytest.raises(IntegrityError):
        command.upgrade(config, "head")
