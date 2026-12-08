"""Import report contract (issue #22, D17/D23).

The engine's answer for one CSV import attempt, dry or real: what the
file contained (counts), what failed per line (errors) and which registry
row it produced (``import_id``/``status``). The persisted form is the
report's ``model_dump(mode="json")`` bound to the 16 KB JSONB CHECK of
``customer_imports``; a byte-identical replay validates that same dict
back into :class:`ImportReport`, so the dump/validate round trip must be
deterministic — aware UTC datetimes everywhere, enums as their stored
string values.

The counts describe the attempt that completed the import, not the whole
operation's history (same posture as the scoring batch report): a resumed
attempt reports lines already committed by a crashed predecessor as
``unchanged``, because at its read time their snapshots are already
current and identical — zero writes.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.models.base import DataOrigin
from app.models.customer_import import ImportStatus

# Frozen per-line error codes (issue #22, D19). A new code is a contract
# change: it changes what a client can branch on and what the frozen
# vocabulary of this report means.
ImportErrorCode = Literal[
    "required", "type", "range", "vocabulary", "duplicate", "ragged"
]


class ImportFieldError(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """One field-level failure inside a line (issue #22, D19)."""

    field: str
    code: ImportErrorCode


class ImportLineError(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """One invalid data line of the report (issue #22, D23).

    ``line`` is the 1-based data-row index, excluding the header and the
    blank lines (blank rows never consume a line number). ``fields``
    carries every failing field of the line in column order; a row
    longer than the header adds one ``ragged`` error first, anchored at
    the row's first column (the overflow has no column name of its own).
    """

    line: int
    customer_id_ext: str | None
    fields: list[ImportFieldError]


class ImportCounts(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """What the import did per line (issue #22, D2/D20/D23).

    ``total = inserted + updated + unchanged + invalid`` — blank rows are
    excluded from ``total`` and reported only in ``blank_skipped``. A
    line is ``inserted`` when its customer identity was created (and its
    snapshot written), ``updated`` when the identity existed and the
    origin's current snapshot was created or replaced, ``unchanged`` when
    the current snapshot was already identical (zero writes) and
    ``invalid`` when validation rejected the line.
    """

    total: int
    inserted: int
    updated: int
    unchanged: int
    invalid: int
    blank_skipped: int


class ImportReport(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """The bounded answer of one import attempt (issue #22, D17/D23).

    ``import_id``/``status`` are ``None`` for a dry run (nothing is
    persisted, not even a registry row). ``errors_total`` always equals
    ``counts.invalid`` — one report entry per invalid line; both survive
    truncation intact. ``errors_truncated`` counts the per-line entries
    dropped from the END of ``errors`` (file order preserved) to fit the
    16 KB bound, so the persisted JSONB and the response carry the same
    truncated content and a replay is byte-identical by construction.
    """

    import_id: uuid.UUID | None
    dry_run: bool
    file_sha256: str
    origin: DataOrigin
    author: str
    status: ImportStatus | None
    counts: ImportCounts
    errors: list[ImportLineError]
    errors_total: int
    errors_truncated: int
    started_at: datetime
    completed_at: datetime | None
