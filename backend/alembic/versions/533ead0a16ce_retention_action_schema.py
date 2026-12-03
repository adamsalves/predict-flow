"""retention action schema

Revision ID: 533ead0a16ce
Revises: 0fc04b0925d0
Create Date: 2026-12-03 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "533ead0a16ce"
down_revision: str | None = "0fc04b0925d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Payload digest is a lowercase SHA-256 hex string (same style as the
# prediction payload hash of issue #9).
_DIGEST_HEX_PATTERN = "^[0-9a-f]{64}$"


def upgrade() -> None:
    # Current state of a retention decision (issue #19, ADR-0011/0014/0015).
    # Enums are VARCHAR-backed with CHECK constraints (no PG enum type,
    # same pattern as data_origin); the CHECK name is the column name,
    # kept unique per table by the naming convention. ``action_type`` and
    # ``suggested_action_type`` carry the same value domain but each gets
    # its own column-named CHECK (lesson of PR #48).
    op.create_table(
        "retention_actions",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("prediction_id", sa.Uuid(), nullable=False),
        # Denormalized for listing (issue #19): ``batch_items.customer_id_ext``
        # precedence stays with the prediction's own customer.
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column(
            "action_type",
            sa.Enum(
                "call",
                "email",
                "offer_discount",
                "plan_change",
                name="action_type",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "planned",
                "done",
                "cancelled",
                "failed",
                name="status",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=True,
        ),
        sa.Column(
            "decision",
            sa.Enum(
                "direct",
                "accepted",
                "adjusted",
                "rejected",
                "manual_review",
                name="decision",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("suggestion_source", sa.Text(), nullable=True),
        sa.Column(
            "suggested_action_type",
            sa.Enum(
                "call",
                "email",
                "offer_discount",
                "plan_change",
                name="suggested_action_type",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=True,
        ),
        sa.Column("owner", sa.Text(), nullable=True),
        sa.Column("sla_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("eligibility", sa.Text(), nullable=True),
        sa.Column("estimated_cost", sa.Numeric(10, 2), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        # Length <= 128 is a pydantic concern (follow-up PR); the database
        # only guarantees non-empty values (author_non_empty CHECK).
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("0"), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name="pk_retention_actions"),
        # An executable decision carries the action and its lifecycle
        # status; a rejected / manual_review decision carries neither.
        sa.CheckConstraint(
            "(action_type IS NOT NULL AND status IS NOT NULL"
            " AND decision IN ('direct', 'accepted', 'adjusted'))"
            " OR (action_type IS NULL AND status IS NULL"
            " AND decision IN ('rejected', 'manual_review'))",
            name="decision_action_bundle",
        ),
        # A rejection is only auditable with a reason (issue #19).
        sa.CheckConstraint(
            "decision <> 'rejected' OR (decision_reason IS NOT NULL"
            " AND btrim(decision_reason) <> '')",
            name="rejection_requires_reason",
        ),
        # An executable action must have someone accountable.
        sa.CheckConstraint(
            "action_type IS NULL OR (owner IS NOT NULL AND btrim(owner) <> '')",
            name="action_requires_owner",
        ),
        sa.CheckConstraint(
            "executed_at IS NULL OR status = 'done'",
            name="executed_at_only_when_done",
        ),
        # Suggestion provenance comes bundled with the decision: ``direct``
        # never cites a suggestion, accepted/adjusted always cite one, and
        # rejected/manual_review may cite one but the pair travels together
        # (a reviewed case can be closed as rejected without provenance).
        sa.CheckConstraint(
            "(decision = 'direct' AND suggestion_source IS NULL"
            " AND suggested_action_type IS NULL)"
            " OR (decision IN ('accepted', 'adjusted')"
            " AND suggestion_source IS NOT NULL"
            " AND suggested_action_type IS NOT NULL)"
            " OR (decision IN ('rejected', 'manual_review')"
            " AND (suggestion_source IS NULL) = (suggested_action_type IS NULL))",
            name="suggestion_decision_bundle",
        ),
        sa.CheckConstraint(
            "estimated_cost IS NULL OR estimated_cost >= 0",
            name="estimated_cost_non_negative",
        ),
        sa.CheckConstraint(
            "btrim(created_by) <> '' AND btrim(updated_by) <> ''",
            name="author_non_empty",
        ),
        sa.ForeignKeyConstraint(
            ["prediction_id"],
            ["churn_predictions.id"],
            name="fk_retention_actions_prediction_id_churn_predictions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name="fk_retention_actions_customer_id_customers",
            ondelete="RESTRICT",
        ),
    )
    # One open (planned) action per prediction: the worklist never queues
    # the same churn case twice. Closed rows (done/cancelled/failed) and
    # rejected decisions leave the index and no longer block.
    op.create_index(
        "uq_retention_actions_open",
        "retention_actions",
        ["prediction_id"],
        unique=True,
        postgresql_where=sa.text("action_type IS NOT NULL AND status = 'planned'"),
    )
    op.create_index(
        "ix_retention_actions_prediction_id",
        "retention_actions",
        ["prediction_id"],
    )
    op.create_index(
        "ix_retention_actions_customer_id", "retention_actions", ["customer_id"]
    )
    # Listing order of the retention API (follow-up PR): newest first with
    # the stable id tiebreak (ADR-0015 style).
    op.create_index(
        "ix_retention_actions_created_at",
        "retention_actions",
        [sa.text("created_at DESC"), "id"],
    )
    # Append-only event history of an action (issue #19, ADR-0014 L19).
    op.create_table(
        "retention_action_events",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column(
            "event_type",
            sa.Enum(
                "created",
                "updated",
                "status_changed",
                name="event_type",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        # Auditable snapshots, not blobs: JSON objects, bounded size
        # (same form as the prediction payload CHECKs of issue #7).
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_retention_action_events"),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object' AND pg_column_size(payload) <= 16384",
            name="payload_object_limit",
        ),
        sa.CheckConstraint(
            "btrim(actor) <> ''",
            name="actor_non_empty",
        ),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["retention_actions.id"],
            name="fk_retention_action_events_action_id_retention_actions",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_retention_action_events_action_id",
        "retention_action_events",
        ["action_id", "created_at"],
    )
    # Structural append-only enforcement lives only in the migration: the
    # row-level trigger raises on every UPDATE/DELETE of an event row, and
    # the statement-level trigger blocks TRUNCATE (the only silent path a
    # row trigger cannot see) — history is immutable even to direct SQL
    # (ADR-0014 L19). The ORM model does not declare them: the schema
    # built by this migration is the only path.
    op.execute(
        sa.text(
            "CREATE FUNCTION prevent_retention_action_event_mutation()"
            " RETURNS trigger LANGUAGE plpgsql AS $$"
            " BEGIN"
            "  RAISE EXCEPTION"
            "   'retention_action_events is append-only: % on row % is not allowed',"
            "   TG_OP, OLD.id;"
            " END;"
            " $$;"
        )
    )
    op.execute(
        sa.text(
            "CREATE TRIGGER retention_action_events_immutable"
            " BEFORE UPDATE OR DELETE ON retention_action_events"
            " FOR EACH ROW EXECUTE FUNCTION"
            " prevent_retention_action_event_mutation()"
        )
    )
    # TRUNCATE never fires row-level triggers: a dedicated statement-level
    # guard closes that hole (a truncated history would silently rewrite
    # the past). It also makes ``TRUNCATE retention_actions CASCADE`` fail
    # as a whole, because the cascade reaches this table first.
    op.execute(
        sa.text(
            "CREATE FUNCTION prevent_retention_action_event_truncation()"
            " RETURNS trigger LANGUAGE plpgsql AS $$"
            " BEGIN"
            "  RAISE EXCEPTION"
            "   'retention_action_events is append-only: % is not allowed',"
            "   TG_OP;"
            " END;"
            " $$;"
        )
    )
    op.execute(
        sa.text(
            "CREATE TRIGGER retention_action_events_no_truncate"
            " BEFORE TRUNCATE ON retention_action_events"
            " FOR EACH STATEMENT EXECUTE FUNCTION"
            " prevent_retention_action_event_truncation()"
        )
    )
    # Idempotency registry of retention operations (issue #19, ADR-0014),
    # same pattern as outcome_idempotency (issue #10): one row per
    # client-supplied key, binding the canonical payload hash to the action
    # the operation produced.
    op.create_table(
        "retention_action_idempotency",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column(
            "operation",
            sa.Enum(
                "create",
                "update",
                name="operation",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_retention_action_idempotency"),
        sa.CheckConstraint(
            f"payload_sha256 ~ '{_DIGEST_HEX_PATTERN}'",
            name="payload_sha256_hex",
        ),
        # Explicit name: the service resolves the concurrent first-write
        # race by reading the driver-reported constraint name (ADR-0014).
        sa.UniqueConstraint(
            "idempotency_key", name="uq_retention_action_idempotency_key"
        ),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["retention_actions.id"],
            name="fk_retention_action_idempotency_action_id_retention_actions",
            ondelete="RESTRICT",
        ),
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DROP TRIGGER IF EXISTS retention_action_events_immutable"
            " ON retention_action_events"
        )
    )
    op.execute(
        sa.text("DROP FUNCTION IF EXISTS prevent_retention_action_event_mutation()")
    )
    op.execute(
        sa.text(
            "DROP TRIGGER IF EXISTS retention_action_events_no_truncate"
            " ON retention_action_events"
        )
    )
    op.execute(
        sa.text("DROP FUNCTION IF EXISTS prevent_retention_action_event_truncation()")
    )
    op.drop_table("retention_action_idempotency")
    op.drop_table("retention_action_events")
    op.drop_table("retention_actions")
