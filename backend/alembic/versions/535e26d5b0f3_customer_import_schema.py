"""customer import schema

Revision ID: 535e26d5b0f3
Revises: 533ead0a16ce
Create Date: 2026-12-07 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "535e26d5b0f3"
down_revision: str | None = "533ead0a16ce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Digest of the raw upload bytes: a lowercase SHA-256 hex string (same
# style as the payload digest CHECKs of issues #9/#10/#19).
_DIGEST_HEX_PATTERN = "^[0-9a-f]{64}$"

# The widened origin domain (issue #22, D1): the import origin joins the
# three existing values. Both lists are hard-coded because a migration is
# an immutable snapshot — a later revision extending the Python enum again
# must write its own swap, not silently change this one's DDL.
_NEW_ORIGIN_MEMBERS = (
    "demo_backfill",
    "demo_import",
    "historical_test",
    "prospective",
)
_OLD_ORIGIN_MEMBERS = ("demo_backfill", "historical_test", "prospective")

# Every catalog CHECK built from the DataOrigin domain (lesson of PR #48:
# ``Enum(create_constraint=True)`` emits the CHECK together with the type
# DDL, so the autogenerate diff does not list it — the catalog, not any
# file, is the inventory). ``churn_predictions`` carries two of them: the
# row origin and the nullable outcome origin, both built from the same
# Python enum — widening one and not the other would leave the model and
# the catalog disagreeing on the same domain.
_ORIGIN_CHECK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("customer_services", "data_origin"),
    ("churn_predictions", "data_origin"),
    ("churn_predictions", "outcome_origin"),
    ("batches", "data_origin"),
)


def _swap_origin_checks(members: tuple[str, ...]) -> None:
    """Drop and recreate every DataOrigin CHECK with ``members``.

    The plain constraint names resolve through the naming convention to
    the catalog names (``ck_<table>_<column>``) — the same mechanism the
    ``d78974925de2`` CHECKs rely on. Postgres normalizes the IN list to
    the stored ``= ANY(ARRAY[...])`` form, so the recreated CHECK is
    indistinguishable from one a ``create_table`` would emit.
    """
    values = ", ".join(f"'{member}'" for member in members)
    for table, column in _ORIGIN_CHECK_COLUMNS:
        op.drop_constraint(column, table, type_="check")
        op.create_check_constraint(column, table, f"{column} IN ({values})")


def upgrade() -> None:
    # Widen the origin domain first (issue #22, D1): the CHECK is the
    # database's final protection (ADR-0014), so the new value must be
    # accepted before any row can carry it. The swap is DDL-only — no
    # table here holds a value outside either member list.
    _swap_origin_checks(_NEW_ORIGIN_MEMBERS)
    # The fourth operation-level idempotency registry (issue #22,
    # ADR-0014), same pattern as ``outcome_idempotency`` (issue #10): one
    # row per client-supplied key, binding the raw upload's SHA-256 to
    # the import run it produced. A record of the operation, not of the
    # customers it wrote — no FK to ``customers``, because the import
    # only inserts (nothing to cascade, ADR-0015) and the report joins
    # carry their own denormalized identities (issue #22 D8).
    op.create_table(
        "customer_imports",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.Text(), nullable=False),
        sa.Column(
            "origin",
            sa.Enum(
                "demo_backfill",
                "demo_import",
                "historical_test",
                "prospective",
                name="origin",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("author", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "running",
                "completed",
                name="status",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        # Auditable snapshot of the finished run, not a blob: bounded
        # size (same 16 KB form as the prediction payload CHECKs of
        # issue #7); NULL while the run is still going.
        sa.Column("report", JSONB(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_customer_imports"),
        sa.CheckConstraint(
            f"file_sha256 ~ '{_DIGEST_HEX_PATTERN}'", name="file_sha256_hex"
        ),
        # Normalized means trimmed and non-empty (the
        # ``customers.customer_id_ext`` style): raw whitespace-only
        # values would make authorship ambiguous.
        sa.CheckConstraint(
            "author <> '' AND author = btrim(author)", name="author_normalized"
        ),
        # Lifecycle bundles (issue #22 D3), bidirectional like the
        # decision/action bundle of issue #19: a completed import
        # carries its report, a running one carries none, and a
        # reportless completion — the fabricated history a crash window
        # must never produce — violates by name. The first term abstains
        # on statuses outside the domain so the status CHECK stays the
        # reported violation for an invented status (deterministic
        # attribution, the same convention the race translation uses).
        # No IN list in the text: Postgres rewrites one to
        # ``= ANY(ARRAY[...])`` at parse time and the model↔catalog
        # content parity compares texts, not shapes.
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
        # The CHECK's metric is ``pg_column_size`` (uncompressed value at
        # write time), so compressed-to-insignificance blobs still hit
        # the bound.
        sa.CheckConstraint(
            "report IS NULL OR pg_column_size(report) <= 16384",
            name="report_size",
        ),
        # Explicit name: the service resolves the concurrent first-write
        # race by reading the driver-reported constraint name (ADR-0014).
        sa.UniqueConstraint(
            "idempotency_key", name="uq_customer_imports_idempotency_key"
        ),
    )


def downgrade() -> None:
    op.drop_table("customer_imports")
    # Restore the original origin domain: the catalog goes back to the
    # exact pre-revision CHECK set (verified in the tests by the
    # ``demo_import`` insert now failing).
    _swap_origin_checks(_OLD_ORIGIN_MEMBERS)
