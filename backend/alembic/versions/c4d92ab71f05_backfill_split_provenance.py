"""backfill split provenance

Revision ID: c4d92ab71f05
Revises: a00785fe6576
Create Date: 2026-11-30 13:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d92ab71f05"
down_revision: str | None = "a00785fe6576"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "churn_predictions",
        sa.Column("source_split_sha256", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "source_split_sha256_hex",
        "churn_predictions",
        "source_split_sha256 IS NULL OR source_split_sha256 ~ '^[0-9a-f]{64}$'",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_churn_predictions_source_split_sha256_hex"),
        "churn_predictions",
        type_="check",
    )
    op.drop_column("churn_predictions", "source_split_sha256")
