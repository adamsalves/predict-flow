"""Registry of bulk CSV customer imports (issue #22, ADR-0014).

``customer_imports`` is the fourth operation-level idempotency registry
of the convention (ADR-0014) — after the predict payload digest (issue
#9), ``outcome_idempotency`` (issue #10) and
``retention_action_idempotency`` (issue #19): one row per client-supplied
``Idempotency-Key``, binding the raw upload's SHA-256 to the import run
it produced. A byte-identical retry after completion replays the stored
report; the same key with a different file conflicts. The unique key —
with an explicit name, read from the driver's diagnostic when violated —
is the final arbiter of concurrent first writes: the database, not
application locking, decides the winner (ADR-0014).

The row records the operation, not the customers it created: no FK links
the registry to ``customers`` (same posture as ``outcome_idempotency``),
because the import only inserts — it never mutates or deletes identity,
so there is nothing for a cascade to protect (ADR-0015). ``origin`` is
pinned by the service to ``demo_import`` (issue #22 D1): honest
provenance for data that is neither the reconciled backfill nor an
observed outcome, and the import never writes
``prospective``/``historical_test``.

Lifecycle (issue #22 D3): the service persists the row ``running`` in
the first transaction, processes the file in chunk transactions, and
marks the last one ``completed`` with the report. The database enforces
the bundles a service convention cannot guarantee under a crash: a
completed row carries its report, a running row carries none yet, and
``completed_at`` never precedes ``started_at``. The report is a bounded
JSON snapshot (16 KB), not a blob.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    Base,
    DataOrigin,
    JsonValue,
    data_origin_enum,
    domain_enum,
)

# Digest of the raw upload bytes is a lowercase SHA-256 hex string (same
# style as the payload digest of issue #9).
_DIGEST_HEX_PATTERN = "^[0-9a-f]{64}$"


class ImportStatus(StrEnum):
    """Import lifecycle (issue #22, D3): running → completed.

    There is no ``failed`` terminal state: a failed chunk rolls back its
    transactions and the row stays ``running`` until a retry converges
    (the report is only written by the transaction that completes the
    run).
    """

    RUNNING = "running"
    COMPLETED = "completed"


class CustomerImport(Base):
    """One idempotent bulk import run (issue #22)."""

    __tablename__ = "customer_imports"

    __table_args__ = (
        sa.CheckConstraint(
            f"file_sha256 ~ '{_DIGEST_HEX_PATTERN}'",
            name="file_sha256_hex",
        ),
        # Normalized means trimmed and non-empty (the
        # ``customers.customer_id_ext`` style): raw whitespace-only
        # values would make authorship ambiguous.
        sa.CheckConstraint(
            "author <> '' AND author = btrim(author)", name="author_normalized"
        ),
        # Bidirectional lifecycle bundle (issue #22 D3, the shape of the
        # decision/action bundle of issue #19): a completed import
        # carries its report and a running one has none yet — a report
        # on a running row is fabricated history in the other
        # direction. The out-of-domain first term keeps the status CHECK
        # the reported violation for an invented status; no IN list, so
        # the model↔catalog content parity compares identical texts.
        sa.CheckConstraint(
            "(status <> 'running' AND status <> 'completed')"
            " OR (status = 'running' AND report IS NULL)"
            " OR (status = 'completed' AND report IS NOT NULL)",
            name="report_completed_bundle",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="completion_window_order",
        ),
        # Bounded snapshot, not a blob (same 16 KB form as the
        # prediction payload CHECKs of issue #7).
        sa.CheckConstraint(
            "report IS NULL OR pg_column_size(report) <= 16384",
            name="report_size",
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_customer_imports_idempotency_key"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, primary_key=True, server_default=sa.func.gen_random_uuid()
    )
    idempotency_key: Mapped[str] = mapped_column(sa.Text)
    # Digest of the raw upload bytes, not of a canonical payload: the
    # file is the payload (issue #22 D4).
    file_sha256: Mapped[str] = mapped_column(sa.Text)
    # Pinned to ``demo_import`` by the service; stored anyway so the
    # registry answers provenance questions without reading service code.
    origin: Mapped[DataOrigin] = mapped_column(data_origin_enum("origin"))
    # Self-declared author of the run (issue #22 D10): the same honest
    # posture as ``recorded_by`` of the outcomes until issue #17 ships
    # authentication; the database only guarantees a normalized value —
    # the length cap is a pydantic concern of the follow-up PR.
    author: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[ImportStatus] = mapped_column(domain_enum(ImportStatus, "status"))
    # The stored report replays byte-identically on retry (issue #22 D8).
    report: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    # onupdate is client-side and applies to bulk UPDATEs executed through
    # the session (the ORM evaluates it), but not to raw Core updates on a
    # bare connection. Acceptable for the demo; audit-grade timestamps
    # would need a trigger.
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )
