"""Retention decisions and actions: current state, events, idempotency (issue #19).

``retention_actions`` holds the current state of one retention decision
against a churn prediction (ADR-0011): an executive decision (``direct``,
``accepted``, ``adjusted``) carries a live action with its lifecycle
status, while ``rejected`` and ``manual_review`` decisions carry none —
the ``decision_action_bundle`` CHECK makes both shapes explicit in the
database. Execution is optional and recorded by ``executed_at`` only
when the action reaches ``done``.

``retention_action_events`` is the append-only history of an action
(ADR-0014 L19): every INSERT is accepted, and migration-only triggers
raise on any UPDATE, DELETE or TRUNCATE — structural immutability,
stronger than the client-side conventions the other tables rely on.
The triggers live only in the migration: the schema built there is the
single path to these tables (``create_all`` is never used, tests
included).

``retention_action_idempotency`` registers one row per client-supplied
idempotency key (ADR-0014, same pattern as ``outcome_idempotency`` of
issue #10): the unique key with an explicit name is the final arbiter
of concurrent first writes, read from the driver's diagnostic.

Every FK is ``ON DELETE RESTRICT`` (ADR-0015): prediction history,
customers and actions are never silently orphaned. Authorship fields
(``created_by``/``updated_by``/``actor``) come from the API layer of
issue #17; the length cap (<= 128) is a pydantic concern of the
follow-up PR — the database only guarantees non-empty values.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JsonValue, domain_enum

# Payload digest is a lowercase SHA-256 hex string (same style as the
# prediction payload hash of issue #9).
_DIGEST_HEX_PATTERN = "^[0-9a-f]{64}$"
# Payloads are auditable snapshots, not blobs: objects only, bounded size.
_MAX_PAYLOAD_BYTES = 16384


class ActionType(StrEnum):
    """Concrete retention action a prediction can receive (issue #19)."""

    CALL = "call"
    EMAIL = "email"
    OFFER_DISCOUNT = "offer_discount"
    PLAN_CHANGE = "plan_change"


class ActionStatus(StrEnum):
    """Lifecycle of an executable action (issue #19)."""

    PLANNED = "planned"
    DONE = "done"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ActionDecision(StrEnum):
    """What the analyst decided from the suggestion (issue #19)."""

    DIRECT = "direct"
    ACCEPTED = "accepted"
    ADJUSTED = "adjusted"
    REJECTED = "rejected"
    MANUAL_REVIEW = "manual_review"


class ActionEventType(StrEnum):
    """Event kinds of the append-only history (issue #19)."""

    CREATED = "created"
    UPDATED = "updated"
    STATUS_CHANGED = "status_changed"


class ActionIdempotencyOperation(StrEnum):
    """Operation a retention idempotency key produced (issue #19)."""

    CREATE = "create"
    UPDATE = "update"


class RetentionAction(Base):
    """Current state of one retention decision (issue #19)."""

    __tablename__ = "retention_actions"

    __table_args__ = (
        # An executable decision carries the action and its lifecycle
        # status; a rejected / manual_review decision carries neither.
        sa.CheckConstraint(
            "(action_type IS NOT NULL AND status IS NOT NULL"
            " AND decision IN ('direct', 'accepted', 'adjusted'))"
            " OR (action_type IS NULL AND status IS NULL"
            " AND decision IN ('rejected', 'manual_review'))",
            name="decision_action_bundle",
        ),
        # A rejection is only auditable with a reason.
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
        # One open (planned) action per prediction: the worklist never
        # queues the same churn case twice. Closed rows (done/cancelled/
        # failed) and rejected decisions leave the partial index and no
        # longer block.
        sa.Index(
            "uq_retention_actions_open",
            "prediction_id",
            unique=True,
            postgresql_where=sa.text("action_type IS NOT NULL AND status = 'planned'"),
        ),
        sa.Index("ix_retention_actions_prediction_id", "prediction_id"),
        sa.Index("ix_retention_actions_customer_id", "customer_id"),
        # Listing order of the retention API: newest first with the stable
        # id tiebreak (ADR-0015 style).
        sa.Index("ix_retention_actions_created_at", sa.text("created_at DESC"), "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    # The decision answers a prediction; both live as long as history does.
    prediction_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("churn_predictions.id", ondelete="RESTRICT")
    )
    # Denormalized for listing: the ``batch_items.customer_id_ext``
    # precedence stays with the prediction's own customer (issue #19).
    customer_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("customers.id", ondelete="RESTRICT")
    )
    action_type: Mapped[ActionType | None] = mapped_column(
        domain_enum(ActionType, "action_type")
    )
    status: Mapped[ActionStatus | None] = mapped_column(
        domain_enum(ActionStatus, "status")
    )
    decision: Mapped[ActionDecision] = mapped_column(
        domain_enum(ActionDecision, "decision")
    )
    decision_reason: Mapped[str | None] = mapped_column(sa.Text)
    suggestion_source: Mapped[str | None] = mapped_column(sa.Text)
    # Same value domain as ``action_type``, its own column-named CHECK
    # (lesson of PR #48: two columns of one enum per table).
    suggested_action_type: Mapped[ActionType | None] = mapped_column(
        domain_enum(ActionType, "suggested_action_type")
    )
    owner: Mapped[str | None] = mapped_column(sa.Text)
    sla_due_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    eligibility: Mapped[str | None] = mapped_column(sa.Text)
    estimated_cost: Mapped[Decimal | None] = mapped_column(sa.Numeric(10, 2))
    notes: Mapped[str | None] = mapped_column(sa.Text)
    executed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(sa.Text)
    updated_by: Mapped[str] = mapped_column(sa.Text)
    version: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("0"))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    # onupdate is client-side and applies to bulk UPDATEs executed through
    # the session (the ORM evaluates it), but not to raw Core updates on a
    # bare connection. The action service sets updated_at explicitly
    # anyway, to pin the same deterministic clock as executed_at.
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )


class RetentionActionEvent(Base):
    """Append-only event of an action's history (issue #19, ADR-0014 L19).

    Immutability is enforced by the ``retention_action_events_immutable``
    (row-level UPDATE/DELETE) and ``retention_action_events_no_truncate``
    (statement-level TRUNCATE) triggers created only in the migration —
    the ORM intentionally does not declare them, because no test path
    builds this schema without Alembic.
    """

    __tablename__ = "retention_action_events"

    __table_args__ = (
        sa.CheckConstraint(
            f"jsonb_typeof(payload) = 'object'"
            f" AND pg_column_size(payload) <= {_MAX_PAYLOAD_BYTES}",
            name="payload_object_limit",
        ),
        sa.CheckConstraint("btrim(actor) <> ''", name="actor_non_empty"),
        sa.Index("ix_retention_action_events_action_id", "action_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    action_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("retention_actions.id", ondelete="RESTRICT")
    )
    event_type: Mapped[ActionEventType] = mapped_column(
        domain_enum(ActionEventType, "event_type")
    )
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class RetentionActionIdempotency(Base):
    """Idempotency registry of retention operations (issue #19, ADR-0014).

    One row per idempotent call: the client-supplied key binds one
    canonical payload hash to the action the operation produced. The
    unique constraint on the key — with an explicit name, read from the
    driver's diagnostic when violated — is the final arbiter of
    concurrent first writes (ADR-0014).
    """

    __tablename__ = "retention_action_idempotency"

    __table_args__ = (
        sa.CheckConstraint(
            f"payload_sha256 ~ '{_DIGEST_HEX_PATTERN}'",
            name="payload_sha256_hex",
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_retention_action_idempotency_key"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    idempotency_key: Mapped[str] = mapped_column(sa.Text)
    # The operation the key produced; RESTRICT keeps the audited registry
    # alive as long as the action and its history exist (ADR-0015).
    action_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("retention_actions.id", ondelete="RESTRICT")
    )
    operation: Mapped[ActionIdempotencyOperation] = mapped_column(
        domain_enum(ActionIdempotencyOperation, "operation")
    )
    payload_sha256: Mapped[str] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
