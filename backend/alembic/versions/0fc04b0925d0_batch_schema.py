"""batch schema with backfill reconciliation

Revision ID: 0fc04b0925d0
Revises: c4d92ab71f05
Create Date: 2026-11-30 16:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0fc04b0925d0"
down_revision: str | None = "c4d92ab71f05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Batch registry (issue #18): one row per scoring/backfill run. Enums
    # are VARCHAR-backed with CHECK constraints (no PG enum type, same
    # pattern as data_origin) and the CHECK name is the column name, kept
    # unique per table by the naming convention.
    op.create_table(
        "batches",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.Enum(
                "backfill",
                "scoring",
                name="kind",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column(
            "data_origin",
            sa.Enum(
                "demo_backfill",
                "historical_test",
                "prospective",
                name="data_origin",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "scoring",
                "completed",
                "failed",
                name="status",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("total_items", sa.Integer(), nullable=False),
        sa.Column(
            "processed_items",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "failed_items", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("payload_digest", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_batches"),
        # Honest counts (issue #18, D7): processed and failed items are
        # disjoint ledger rows under the declared universe, so their sum
        # can never exceed ``total_items`` — a fabricated completion is
        # rejected by the database, not by a service convention.
        sa.CheckConstraint(
            "processed_items + failed_items <= total_items",
            name="item_counts",
        ),
    )
    # Per-customer ledger of a scoring batch (issue #18). Every FK is
    # RESTRICT: history is never silently orphaned (ADR-0015).
    op.create_table(
        "batch_items",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        # Denormalized external identity: report joins without the
        # customers table; kept in sync by the writer at insert time.
        sa.Column("customer_id_ext", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "scored",
                "failed",
                name="status",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("churn_prediction_id", sa.Uuid(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["batches.id"],
            name="fk_batch_items_batch_id_batches",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name="fk_batch_items_customer_id_customers",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["churn_prediction_id"],
            ["churn_predictions.id"],
            name="fk_batch_items_churn_prediction_id_churn_predictions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_batch_items"),
        sa.UniqueConstraint(
            "batch_id", "customer_id", name="uq_batch_items_batch_customer"
        ),
        # Failure parity (issue #18, D7): a failed item carries the
        # reason and nothing else does — the ledger never stores a mute
        # failure (an error that cannot be reported) nor a reason without
        # the failure.
        sa.CheckConstraint(
            "(failure_reason IS NULL) = (status <> 'failed')",
            name="failure_parity",
        ),
    )
    # Reconciliation data-migration (issue #18): batches existed as bare
    # UUIDs on churn_predictions before this revision. Each distinct batch
    # becomes one honest ``completed`` backfill row derived from the rows
    # that exist — counts from the data, timestamps from the rows' own
    # score/creation moments, payload_digest NULL because the backfill CLI
    # (issue #10) never recorded one. In an empty database the SELECT
    # inserts zero rows (idempotent by construction).
    #
    # A pre-revision run that crashed mid-run left only its partial
    # rows: they reconcile as completed with the partial count — the
    # only honest reading of rows that exist (real status recording
    # starts here).
    #
    # A batch_id spans a single (model_version, data_origin) by
    # construction: the backfill CLI segregates batches per origin (issue
    # #10) and one run scores with one model version. Grouping by all
    # three keeps a violation of that invariant loud — the duplicated
    # batch_id produces a second row with the same PK and the migration
    # fails instead of silently collapsing into MIN() aggregates.
    #
    # The reconciled batch gets NO batch_items rows: the ledger exists for
    # scoring batches; its item set is exactly the churn_predictions rows
    # that already carry its batch_id, and inventing 1407 ledger rows
    # would fabricate history.
    op.execute(
        sa.text(
            "INSERT INTO batches ("
            " id, kind, model_version, data_origin, status,"
            " total_items, processed_items, failed_items,"
            " payload_digest, started_at, finished_at, created_at, updated_at"
            ") SELECT"
            " cp.batch_id,"
            " 'backfill',"
            " cp.model_version,"
            " cp.data_origin,"
            " 'completed',"
            " count(*),"
            " count(*),"
            " 0,"
            " NULL,"
            " min(least(cp.score_at, cp.created_at)),"
            " max(greatest(cp.score_at, cp.created_at)),"
            " now(),"
            " now()"
            " FROM churn_predictions AS cp"
            " WHERE cp.batch_id IS NOT NULL"
            " GROUP BY cp.batch_id, cp.model_version, cp.data_origin"
        )
    )
    op.create_foreign_key(
        "fk_churn_predictions_batch_id_batches",
        "churn_predictions",
        "batches",
        ["batch_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    # Exposure feature (issue #18, D5): generated from the row's stored
    # snapshot — the truth at scoring time, never re-derived from later
    # edits. NUMERIC without fixed precision (exactness; the Telco
    # MonthlyCharges carries 2 decimals). A snapshot without the feature
    # stays NULL; a non-numeric value makes the write fail loudly (live
    # data proven numeric: 1407/1407 backfill + 2/2 prospective).
    op.add_column(
        "churn_predictions",
        sa.Column(
            "monthly_charges",
            sa.Numeric(),
            sa.Computed(
                "((feature_snapshot ->> 'MonthlyCharges')::numeric)",
                persisted=True,
            ),
            nullable=True,
        ),
    )
    # Exposure worklist (issue #18, D6): current customer-bound
    # predictions ranked by exposure (probability × monthly charges). DESC
    # puts NULLs first by default — the explicit NULLS LAST keeps a
    # prediction without the feature from jumping to the top of the
    # worklist. The existing ix_churn_predictions_worklist is kept.
    op.create_index(
        "ix_churn_predictions_exposure",
        "churn_predictions",
        [
            "data_origin",
            sa.text("(churn_probability * monthly_charges) DESC NULLS LAST"),
            "id",
        ],
        unique=False,
        postgresql_where=sa.text("is_current AND customer_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_churn_predictions_exposure",
        table_name="churn_predictions",
        postgresql_where=sa.text("is_current AND customer_id IS NOT NULL"),
    )
    op.drop_column("churn_predictions", "monthly_charges")
    op.drop_constraint(
        "fk_churn_predictions_batch_id_batches",
        "churn_predictions",
        type_="foreignkey",
    )
    op.drop_table("batch_items")
    op.drop_table("batches")
