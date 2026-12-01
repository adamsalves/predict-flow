"""Batch registry and per-customer ledger (issue #18).

``batches`` tracks a scoring/backfill run as one row with honest item
counts; ``batch_items`` is the per-customer ledger of scoring batches —
which customer was scored, failed or still pending, and which prediction
row the scoring produced. The reconciled backfill batch (issue #10)
predates the ledger: its rows carry only ``churn_predictions.batch_id``
and no item rows are invented for it.

Every FK is ``ON DELETE RESTRICT``: the ledger and the prediction
history block deletion of the batches, customers and predictions they
reference (ADR-0015 — history is never silently orphaned).
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    DataOrigin,
    data_origin_enum,
    domain_enum,
)


class Batch(Base):
    """One scoring/backfill run with counts aggregated from its rows."""

    __tablename__ = "batches"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    kind: Mapped[BatchKind] = mapped_column(domain_enum(BatchKind, "kind"))
    model_version: Mapped[str] = mapped_column(sa.Text)
    data_origin: Mapped[DataOrigin] = mapped_column(data_origin_enum("data_origin"))
    status: Mapped[BatchStatus] = mapped_column(domain_enum(BatchStatus, "status"))
    total_items: Mapped[int] = mapped_column(sa.Integer)
    processed_items: Mapped[int] = mapped_column(
        sa.Integer, server_default=sa.text("0")
    )
    failed_items: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("0"))

    __table_args__ = (
        # Honest counts (issue #18, D7): processed and failed items are
        # disjoint ledger rows under the declared universe, so their sum
        # can never exceed ``total_items`` — a fabricated completion is
        # rejected by the database, not by a service convention.
        sa.CheckConstraint(
            "processed_items + failed_items <= total_items",
            name="item_counts",
        ),
    )

    # Digest of the backfill's source split (issue #18 D2): for
    # historical_test, the sorted customer-ID set's digest
    # (test_meta.ids_sha256); for demo_backfill, the dataset file's
    # digest — the scored set is that file's content sorted by id. The
    # canonical batch payload digest arrives with the scoring batches.
    # NULL for the reconciled backfill batch: the CLI predates digest
    # recording, so the honest value is the absence of a record — not a
    # fabricated hash.
    payload_digest: Mapped[str | None] = mapped_column(sa.Text)
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    # onupdate is client-side: direct SQL UPDATEs bypass it. Acceptable for
    # the demo; audit-grade timestamps would need a trigger.
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )


class BatchItem(Base):
    """Per-customer ledger entry of a scoring batch (issue #18)."""

    __tablename__ = "batch_items"

    __table_args__ = (
        # One entry per customer inside a batch: the ledger answers "which
        # customers of this batch were scored or failed", not "how many
        # times did we try".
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

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("batches.id", ondelete="RESTRICT")
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("customers.id", ondelete="RESTRICT")
    )
    # Denormalized external identity: report joins without the customers
    # table; kept in sync by the writer at insert time.
    customer_id_ext: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[BatchItemStatus] = mapped_column(
        domain_enum(BatchItemStatus, "status")
    )
    churn_prediction_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("churn_predictions.id", ondelete="RESTRICT")
    )
    failure_reason: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    # onupdate is client-side: direct SQL UPDATEs bypass it. Acceptable for
    # the demo; audit-grade timestamps would need a trigger.
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )
