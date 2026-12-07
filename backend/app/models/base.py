"""Declarative base and shared column types for the domain schema (issue #7).

Constraints follow the ADRs: origins are explicit (ADR-0006), outcomes are
born null and only mature inside their observation window (ADR-0005), and
database constraints are the final protection against races (ADR-0014).
"""

from __future__ import annotations

from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase

# JSON payload values are modeled explicitly (no Any): prediction payloads
# are JSON objects whose leaves are scalars or nested containers.
type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]


class DataOrigin(StrEnum):
    """Explicit data origin (ADR-0006): never inferred, always stored.

    ``demo_import`` marks rows written by the CSV bulk import (issue #22,
    D1): honest provenance for demo data that is neither the reconciled
    backfill nor an observed outcome. The import never writes
    ``prospective``/``historical_test`` — the service pins the value, so
    a scoring batch can filter by origin without trusting the request.
    """

    DEMO_BACKFILL = "demo_backfill"
    DEMO_IMPORT = "demo_import"
    HISTORICAL_TEST = "historical_test"
    PROSPECTIVE = "prospective"


class BatchKind(StrEnum):
    """Batch mechanism (issue #18): how the run was produced."""

    BACKFILL = "backfill"
    SCORING = "scoring"


class BatchStatus(StrEnum):
    """Batch lifecycle (issue #18): pending → scoring → completed|failed."""

    PENDING = "pending"
    SCORING = "scoring"
    COMPLETED = "completed"
    FAILED = "failed"


class BatchItemStatus(StrEnum):
    """Per-customer item lifecycle inside a batch ledger (issue #18)."""

    PENDING = "pending"
    SCORED = "scored"
    FAILED = "failed"


def domain_enum(members: type[StrEnum], column: str) -> sa.Enum:
    """VARCHAR-backed enum with a CHECK constraint (no PG enum type).

    A fresh instance per column, named after it, keeps CHECK constraint
    names unique per table (``batches`` carries three enum columns and
    ``churn_predictions`` two origin columns). Values (not member names)
    are stored so SQL filters match ADR-0006 literals such as
    'prospective'.
    """
    return sa.Enum(
        members,
        native_enum=False,
        validate_strings=True,
        values_callable=lambda enum_cls: [member.value for member in enum_cls],
        # SQLAlchemy 1.4+ defaults create_constraint to False: without this
        # the CHECK exists only in Python and the database would accept any
        # string — constraints in the database are the final protection
        # (ADR-0014).
        create_constraint=True,
        name=column,
        length=20,
    )


def data_origin_enum(column: str) -> sa.Enum:
    """``DataOrigin`` enum for the column named ``column`` (ADR-0006)."""
    return domain_enum(DataOrigin, column)


class Base(DeclarativeBase):
    metadata = sa.MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
