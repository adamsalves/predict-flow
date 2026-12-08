"""CSV bulk import engine (issue #22, D17–D23).

``import_customers_csv`` is the service-level engine behind the follow-up
import route: it validates the whole file before any write (D3), then
persists a ``running`` registry row, processes the valid lines in chunk
transactions — customer and snapshot written in the SAME transaction per
line — and marks the registry ``completed`` with a bounded report in the
last transaction. A failed chunk rolls back only its own transaction:
previous chunks stay final and the row stays ``running`` until a retry
converges (``ImportStatus`` has no ``failed``; the report is written by
the attempt that completes the run).

Idempotency (D4/D22): the file IS the payload — the registry binds the
client key to the SHA-256 of the RAW upload bytes. Same key with a
divergent file conflicts; same key with a completed run replays the
persisted report byte-identically; a crashed ``running`` row resumes and
converges emergently (reprocessing absorbs already-done lines as
``unchanged``). The in-process in-flight guard makes same-key concurrency
a deterministic 409 at entry, while the database uniques
(``uq_customer_imports_idempotency_key``, ``uq_customer_services_current``)
remain the final arbiters across processes.

Per-line semantics (D2/D20): origin and service type are pinned to
``demo_import``/``feature_snapshot`` and ``attributes`` carries exactly
the 19 contract features typed per contract — the shape
``fetch_batch_candidates`` passes as-is to the scorer. The current
snapshot is compared on canonical dicts (values always produced by the
same coercion rules, so JSONB round-trips compare equal): identical
means ``unchanged`` and ZERO writes; divergent or absent closes and
inserts, preserving validity history.

The dry run (D18) is the same validation and the same counts against the
current state with ZERO writes — not even a registry row — and the same
deterministic report bound, so it is repeatable.
"""

from __future__ import annotations

import csv
import io
import math
from typing import NamedTuple

from app.core.config import get_settings
from app.models.base import JsonValue
from app.schemas.features import FEATURE_NAMES, FEATURES
from app.schemas.import_report import ImportFieldError
from app.services.errors import (
    ImportInvalidFileError,
    ImportPayloadTooLargeError,
    ImportTooManyRowsError,
)

# Frozen value vocabulary (issue #22, D19): the exact categorical sets
# measured on the Telco training data. A value outside its set is a line
# error, never a silent coercion — the import feeds the serving contract,
# and inventing a category would drift from the fitted encoder.
VOCABULARY: dict[str, frozenset[str]] = {
    "gender": frozenset({"Female", "Male"}),
    "Partner": frozenset({"No", "Yes"}),
    "Dependents": frozenset({"No", "Yes"}),
    "PhoneService": frozenset({"No", "Yes"}),
    "MultipleLines": frozenset({"No", "Yes", "No phone service"}),
    "InternetService": frozenset({"DSL", "Fiber optic", "No"}),
    "OnlineSecurity": frozenset({"No", "Yes", "No internet service"}),
    "OnlineBackup": frozenset({"No", "Yes", "No internet service"}),
    "DeviceProtection": frozenset({"No", "Yes", "No internet service"}),
    "TechSupport": frozenset({"No", "Yes", "No internet service"}),
    "StreamingTV": frozenset({"No", "Yes", "No internet service"}),
    "StreamingMovies": frozenset({"No", "Yes", "No internet service"}),
    "Contract": frozenset({"Month-to-month", "One year", "Two year"}),
    "PaperlessBilling": frozenset({"No", "Yes"}),
    "PaymentMethod": frozenset(
        {
            "Bank transfer (automatic)",
            "Credit card (automatic)",
            "Electronic check",
            "Mailed check",
        }
    ),
}

# Header vocabulary (D19): one normalized-token → canonical-name map
# sourced from the serving contract — FEATURE_NAMES is never duplicated
# here. ``Churn`` is accepted and ignored: a Telco-style file keeps its
# target column, but the import never reads it.
CUSTOMER_ID_COLUMN = "customerID"
_HEADER_ALIASES: dict[str, str] = {
    CUSTOMER_ID_COLUMN.casefold(): CUSTOMER_ID_COLUMN,
    **{name.casefold(): name for name in FEATURE_NAMES},
    "churn": "Churn",
}
_REQUIRED_COLUMNS = frozenset({CUSTOMER_ID_COLUMN, *FEATURE_NAMES})

# Blank cells mean MISSING only for these contract features (D19): the
# Telco file carries ' ' TotalCharges for zero-tenure rows and the
# pipeline's imputer consumed that same missingness. ``SeniorCitizen`` is
# deliberately absent — a missing value would silently ride the
# categorical branch of the preprocessor as all-zeros — so its cell is
# required instead.
_BLANK_IS_MISSING = frozenset({"tenure", "MonthlyCharges", "TotalCharges"})


class _RejectedLine(NamedTuple):
    """A data row validation rejected, with its per-field defects (D19)."""

    line: int  # 1-based data-row index (header and blank rows excluded)
    customer_id_ext: str | None  # the declared id, when parseable
    errors: list[ImportFieldError]


class _ValidLine(NamedTuple):
    """A data row that passed validation: identity plus contract values."""

    customer_id_ext: str
    attributes: dict[str, JsonValue]


type _Line = _RejectedLine | _ValidLine


class _Validation(NamedTuple):
    """The pure whole-file validation result (issue #22, D3).

    Produced before any write: the registry row, the chunks and the
    report all consume this immutable verdict. ``lines`` keeps every
    non-blank row in file order (rejected and valid together), so the
    report's line numbering and ``total`` are exact; ``blank_skipped``
    counts the rows that carry no values at all.
    """

    lines: list[_Line]
    valid: list[_ValidLine]
    blank_skipped: int


def _require_key(idempotency_key: str) -> str:
    """Trimmed non-empty key: the registry binds the whole run to it."""
    key = idempotency_key.strip()
    if not key:
        raise ValueError("idempotency_key must not be empty")
    return key


def _require_author(author: str) -> str:
    """Trimmed non-empty author; the length cap is the HTTP contract."""
    normalized = author.strip()
    if not normalized:
        raise ValueError("author must not be empty")
    return normalized


def _as_int(raw: str, field: str, errors: list[ImportFieldError]) -> int | None:
    """Strict contract int from CSV text, or ``None`` at a type defect."""
    try:
        return int(raw)
    except ValueError:
        errors.append(ImportFieldError(field=field, code="type"))
        return None


def _as_float(raw: str, field: str, errors: list[ImportFieldError]) -> float | None:
    """Strict contract float from CSV text; non-finite is a type defect.

    The serving float contract rejects non-finite numbers (the same rule
    as the request DTO's ``_numeric_only``) — a JSONB snapshot could not
    carry them.
    """
    try:
        value = float(raw)
    except ValueError:
        errors.append(ImportFieldError(field=field, code="type"))
        return None
    if not math.isfinite(value):
        errors.append(ImportFieldError(field=field, code="type"))
        return None
    return value


def _in_domain(field: str, number: int | float) -> bool:
    """The per-feature numeric domain (D19).

    ``SeniorCitizen`` is a flag ∈ {0, 1} — an OHE categorical, never a
    count; the tenure/charge features are non-negative amounts.
    """
    if field == "SeniorCitizen":
        return number in (0, 1)
    return number >= 0


def _coerce_features(
    present: dict[str, str], errors: list[ImportFieldError]
) -> dict[str, JsonValue] | None:
    """The 19 contract values of a clean row, or ``None`` at any defect.

    Feature order is the contract order (``FEATURE_NAMES``); every
    feature column exists — the header check rejects a file without
    them — and the caller only reaches here with no error so far. Values
    follow the contract dtypes: stripped non-empty strings inside the
    frozen vocabulary, ``SeniorCitizen`` as a required {0, 1} int, and
    the numeric features as ≥ 0 finite numbers with blank meaning
    missing (``None``). The engine compares snapshots on exactly this
    canonical shape, so the same file coerces identically on every
    attempt (issue #22, D20).
    """
    attributes: dict[str, JsonValue] = {}
    for spec in FEATURES:
        field = spec.name
        raw = present[field].strip()
        if not raw and field in _BLANK_IS_MISSING:
            attributes[field] = None
            continue
        if not raw:
            errors.append(ImportFieldError(field=field, code="required"))
            continue
        if spec.dtype == "str":
            if raw not in VOCABULARY[field]:
                errors.append(ImportFieldError(field=field, code="vocabulary"))
            else:
                attributes[field] = raw
            continue
        number: int | float | None
        if spec.dtype == "int":
            number = _as_int(raw, field, errors)
        else:
            number = _as_float(raw, field, errors)
        if number is None:
            continue
        if not _in_domain(field, number):
            errors.append(ImportFieldError(field=field, code="range"))
        else:
            attributes[field] = number
    return None if errors else attributes


def _canonical_header(header: list[str]) -> list[str]:
    """Map the normalized header to canonical column names (D19).

    Normalization is ``strip + casefold`` on every token (the file was
    already decoded ``utf-8-sig``), so case and padding vary freely.
    Unknown columns are structural refusals — they would silently drop
    data — and so is a missing required column (the identity or one of
    the 19 contract features); ``Churn`` alone is optional.
    """
    normalized = [token.strip().casefold() for token in header]
    unknown = sorted({token for token in normalized if token not in _HEADER_ALIASES})
    if unknown:
        raise ImportInvalidFileError(f"unknown column(s): {', '.join(unknown)}")
    canonical = [_HEADER_ALIASES[token] for token in normalized]
    missing = sorted(_REQUIRED_COLUMNS - set(canonical))
    if missing:
        raise ImportInvalidFileError(
            f"missing required column(s): {', '.join(missing)}"
        )
    return canonical


def _parse_line(
    line: int,
    columns: list[str],
    row: list[str],
    seen_ids: set[str],
) -> _Line:
    """Validate one data row into defects or contract values (D19/D20).

    A row shorter than the header reports ``ragged`` once per missing
    column; a longer one reports ``ragged`` once, anchored at the row's
    first column (the overflow has no column name of its own). Every
    value is stripped; the string features must be non-empty and inside
    the frozen vocabulary; the numeric features coerce per contract with
    blank meaning missing only where allowed. A repeated ``customerID``
    invalidates the later line — one row per customer per file — and
    every parseable id registers, even on a line rejected for another
    field, which also keeps the engine's ``autoflush=False`` chunk
    transactions free of same-file duplicates.
    """
    errors: list[ImportFieldError] = []
    if len(row) > len(columns):
        errors.append(ImportFieldError(field=columns[0], code="ragged"))
    present: dict[str, str] = {}
    missing: set[str] = set()
    for position, name in enumerate(columns):
        if position < len(row):
            present[name] = row[position]
            continue
        missing.add(name)
        errors.append(ImportFieldError(field=name, code="ragged"))

    ext: str | None = None
    if CUSTOMER_ID_COLUMN not in missing:
        ext = present[CUSTOMER_ID_COLUMN].strip()
        if not ext:
            errors.append(ImportFieldError(field=CUSTOMER_ID_COLUMN, code="required"))
            ext = None
        elif ext in seen_ids:
            errors.append(ImportFieldError(field=CUSTOMER_ID_COLUMN, code="duplicate"))
        else:
            seen_ids.add(ext)

    if errors or ext is None:
        return _RejectedLine(line=line, customer_id_ext=ext, errors=errors)
    attributes = _coerce_features(present, errors)
    if attributes is None:
        return _RejectedLine(line=line, customer_id_ext=ext, errors=errors)
    return _ValidLine(customer_id_ext=ext, attributes=attributes)


def _validate(raw_bytes: bytes) -> _Validation:
    """Validate the whole file before any write (issue #22, D3/D19/D24).

    The caps come first (the byte cap before decoding, the row cap while
    counting), then the structure — decoding, header shape — and finally
    every data row. A structural defect (undecodable bytes, no header,
    unknown or missing column, empty file) refuses the file with
    ``ImportInvalidFileError`` instead of a per-line report, and a file
    over the row cap is refused before the registry row or any customer
    write. Blank rows carry no values at all: they are counted in
    ``blank_skipped`` and consume no line number.
    """
    settings = get_settings()
    if len(raw_bytes) > settings.IMPORT_MAX_BYTES:
        raise ImportPayloadTooLargeError(
            f"the file exceeds the {settings.IMPORT_MAX_BYTES}-byte import cap"
        )
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportInvalidFileError("the file is not decodable as UTF-8") from exc
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or all(token.strip() == "" for token in rows[0]):
        raise ImportInvalidFileError("the file has no header row")
    columns = _canonical_header(rows[0])

    lines: list[_Line] = []
    valid: list[_ValidLine] = []
    seen_ids: set[str] = set()
    blank_skipped = 0
    for row in rows[1:]:
        if not row or all(value.strip() == "" for value in row):
            blank_skipped += 1
            continue
        if len(lines) >= settings.IMPORT_MAX_ROWS:
            raise ImportTooManyRowsError(
                f"the file exceeds the {settings.IMPORT_MAX_ROWS}-row import cap"
            )
        parsed = _parse_line(len(lines) + 1, columns, row, seen_ids)
        lines.append(parsed)
        if isinstance(parsed, _ValidLine):
            valid.append(parsed)
    return _Validation(lines=lines, valid=valid, blank_skipped=blank_skipped)
