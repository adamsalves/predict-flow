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
import hashlib
import io
import json
import math
import threading
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db import session as db_session
from app.db.constraints import violated_constraint
from app.models import (
    Customer,
    CustomerImport,
    CustomerService,
    DataOrigin,
    ImportStatus,
)
from app.models.base import JsonValue
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.schemas.features import FEATURE_NAMES, FEATURES
from app.schemas.import_report import (
    ImportCounts,
    ImportFieldError,
    ImportLineError,
    ImportReport,
)
from app.services.customers import _register_customer, _upsert_service_snapshot
from app.services.errors import (
    ConcurrencyConflictError,
    DomainError,
    IdempotencyConflictError,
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

# The two arbitrating uniques of the writing path (issue #22, D22, the
# ADR-0014 posture): the registry's idempotency key arbitrates the
# cross-process first write of the row, and the partial unique index on
# current snapshots arbitrates two processes importing the same customer
# at once. Both losses are the same outcome: the import fails, previous
# chunks stay final, the row stays ``running`` and a retry converges.
_KEY_UNIQUE = "uq_customer_imports_idempotency_key"
_CURRENT_SNAPSHOT_INDEX = "uq_customer_services_current"

# The 16 KB bound the ``ck_customer_imports_report_size`` CHECK measures
# with ``pg_column_size`` (issue #22, D23).
_REPORT_JSONB_LIMIT = 16384

# Per-process in-flight guard (issue #22, D22): the keys currently
# running a WRITING import in this process. The mutex only guards the
# O(1) set operations — it is never held across database work — and
# process death clears it naturally.
_INFLIGHT_KEYS: set[str] = set()
_INFLIGHT_LOCK = threading.Lock()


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
    data — and so are duplicated columns (the last occurrence would
    silently win, same silent-drop hazard) and a missing required column
    (the identity or one of the 19 contract features); ``Churn`` alone is
    optional.
    """
    normalized = [token.strip().casefold() for token in header]
    unknown = sorted({token for token in normalized if token not in _HEADER_ALIASES})
    if unknown:
        raise ImportInvalidFileError(f"unknown column(s): {', '.join(unknown)}")
    canonical = [_HEADER_ALIASES[token] for token in normalized]
    duplicated = sorted(name for name, count in Counter(canonical).items() if count > 1)
    if duplicated:
        raise ImportInvalidFileError(f"duplicated column(s): {', '.join(duplicated)}")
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


@contextmanager
def _inflight_guard(key: str) -> Iterator[None]:
    """Hold the per-process in-flight slot of one idempotency key (D22).

    Acquiring on every writing path (fresh and resume) makes same-key
    concurrency a deterministic ``ConcurrencyConflictError`` at entry —
    the check-and-add is one mutex-guarded set pair, never held across
    database work — and the slot is released even when the run fails, so
    the next attempt can converge.
    """
    with _INFLIGHT_LOCK:
        if key in _INFLIGHT_KEYS:
            raise ConcurrencyConflictError(
                "an import with this idempotency key is already in flight"
            )
        _INFLIGHT_KEYS.add(key)
    try:
        yield
    finally:
        with _INFLIGHT_LOCK:
            _INFLIGHT_KEYS.discard(key)


def _translate_integrity(exc: IntegrityError) -> DomainError | None:
    """Map the two arbitrating uniques into one conflict (issue #22, D22).

    Only these two names translate — every other violation (CHECKs, FKs)
    is a bug of the caller or the service, never a client answer, and
    re-raises raw. Either loss fails the import the same way: previous
    chunks stay final, the row stays ``running`` and a retry converges.
    """
    name = violated_constraint(exc)
    if name == _KEY_UNIQUE:
        return ConcurrencyConflictError(
            "a concurrent import with this idempotency key committed first"
        )
    if name == _CURRENT_SNAPSHOT_INDEX:
        return ConcurrencyConflictError(
            "a concurrent import committed a current snapshot for one of"
            " these customers first; retry the same idempotency key"
        )
    return None


def _payload_nodes(payload: JsonValue) -> int:
    """Every node the jsonb layout charges a JEntry for (keys included)."""
    if isinstance(payload, dict):
        return len(payload) + sum(_payload_nodes(value) for value in payload.values())
    if isinstance(payload, list):
        return len(payload) + sum(_payload_nodes(item) for item in payload)
    return 1


def _estimate_payload_bytes(payload: dict[str, JsonValue]) -> int:
    """A conservative estimate of the payload's stored jsonb size, in bytes.

    Copied from ``app.services.actions`` (issue #22, D23): the 16 KB
    CHECK measures ``pg_column_size``, which charges every node a JEntry
    of up to 8 bytes on top of the encoded data plus the object header —
    so ``len(dump) + 8 * nodes + 16`` upper-bounds the stored size, while
    a bare dump length is NOT conservative (a payload of many small pairs
    costs jsonb more than its text).
    """
    dump = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return len(dump) + 8 * _payload_nodes(payload) + 16


def _bounded_report_dict(report: ImportReport) -> dict[str, JsonValue]:
    """The report as JSONB content, truncated to the 16 KB bound (D23).

    The persisted JSONB and the answer carry the SAME content: the first
    errors in file order are kept and the tail dropped deterministically
    until the estimate fits, with ``errors_truncated`` counting every
    dropped line entry — nothing is lost in the counts (``invalid`` and
    ``errors_total`` remain). Validating the bounded dict back into the
    DTO is the round trip a replay performs, so a fresh run's answer is
    byte-identical to its retry by construction.

    The kept prefix is found by bissection: the estimate is strictly
    monotone in the number of kept entries, so each probe re-serializes
    the whole payload only O(log n) times. A linear pop loop re-serialized
    per dropped entry — O(n²) on the ~10 000-entry worst case the row cap
    permits, measured at ~4 minutes of CPU before the fix (review of
    PR 2, IMPORTANTE 1).
    """
    bounded: dict[str, JsonValue] = report.model_dump(mode="json")
    errors = bounded.get("errors")
    if not isinstance(errors, list):
        bounded["errors_truncated"] = 0
        return bounded
    total = len(errors)

    def _fits(kept: int) -> bool:
        bounded["errors"] = errors[:kept]
        return _estimate_payload_bytes(bounded) <= _REPORT_JSONB_LIMIT

    if _fits(total):
        kept = total
    else:
        low, high = 0, total - 1
        while low < high:
            probe = (low + high + 1) // 2
            if _fits(probe):
                low = probe
            else:
                high = probe - 1
        kept = low
    bounded["errors"] = errors[:kept]
    bounded["errors_truncated"] = total - kept
    return bounded


def _counts(
    validation: _Validation, inserted: int, updated: int, unchanged: int
) -> ImportCounts:
    """The report counts of one attempt (issue #22, D2/D20/D23).

    ``total`` is every non-blank data row — inserted + updated + unchanged
    + invalid — and blank rows appear only in ``blank_skipped``.
    """
    return ImportCounts(
        total=len(validation.lines),
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        invalid=len(validation.lines) - len(validation.valid),
        blank_skipped=validation.blank_skipped,
    )


def _errors(validation: _Validation) -> list[ImportLineError]:
    """One report entry per rejected line, in file order (issue #22, D23).

    ``errors_total`` is ``len(errors)`` here and equals
    ``counts.invalid`` — the equivalence the DTO documents — because a
    line is rejected exactly when validation produced errors for it.
    """
    return [
        ImportLineError(
            line=line.line,
            customer_id_ext=line.customer_id_ext,
            fields=line.errors,
        )
        for line in validation.lines
        if isinstance(line, _RejectedLine)
    ]


def _build_report(
    validation: _Validation,
    *,
    file_sha256: str,
    author: str,
    inserted: int,
    updated: int,
    unchanged: int,
    dry_run: bool,
    import_id: uuid.UUID | None,
    started_at: datetime,
    completed_at: datetime,
) -> ImportReport:
    """The full report DTO of one attempt (issue #22, D17/D23).

    ``origin`` is always the pinned ``demo_import`` and ``status`` is
    ``completed`` only on a writing path — a dry run persists nothing, so
    both ``import_id`` and ``status`` stay ``None``.
    """
    errors = _errors(validation)
    return ImportReport(
        import_id=import_id,
        dry_run=dry_run,
        file_sha256=file_sha256,
        origin=DataOrigin.DEMO_IMPORT,
        author=author,
        status=None if dry_run else ImportStatus.COMPLETED,
        counts=_counts(validation, inserted, updated, unchanged),
        errors=errors,
        errors_total=len(errors),
        errors_truncated=0,
        started_at=started_at,
        completed_at=completed_at,
    )


def _chunks(items: list[_ValidLine], size: int) -> Iterator[list[_ValidLine]]:
    """Consecutive slices of the valid lines, one chunk transaction each."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _find_row(key: str) -> CustomerImport | None:
    """The registry row of a key, read in its own short transaction."""
    with db_session.SessionLocal() as session:
        row: CustomerImport | None = session.scalar(
            select(CustomerImport).where(CustomerImport.idempotency_key == key)
        )
        return row


def _insert_running_row(
    *, key: str, author: str, file_sha256: str, started_at: datetime
) -> uuid.UUID:
    """First transaction: the registry row is persisted ``running`` (D21).

    The key unique is the final arbiter of a cross-process first-write
    race (ADR-0014): the loser's flush fails and translates into a
    deterministic conflict — nothing was written yet.
    """
    try:
        with db_session.SessionLocal() as session:
            row = CustomerImport(
                idempotency_key=key,
                file_sha256=file_sha256,
                origin=DataOrigin.DEMO_IMPORT,
                author=author,
                status=ImportStatus.RUNNING,
                started_at=started_at,
            )
            session.add(row)
            session.flush()
            row_id: uuid.UUID = row.id
            session.commit()
    except IntegrityError as exc:
        conflict = _translate_integrity(exc)
        if conflict is None:
            raise
        raise conflict from exc
    return row_id


def _process_chunk(chunk: list[_ValidLine]) -> tuple[int, int, int]:
    """One chunk transaction: per line, identity and snapshot together (D21).

    The customer get-or-create flushes inside a savepoint (race
    absorption), the current snapshot is compared on canonical dicts —
    identical means ``unchanged`` and ZERO writes — and a divergent or
    absent one closes + inserts through the no-commit primitive, so
    customer and snapshot commit ATOMICALLY per chunk (the "customer
    created before service" window does not exist per line). The
    current-snapshot index is the final arbiter of a cross-process race:
    the loser's commit fails and translates into a conflict that fails
    the whole import — previous chunks stay final and a retry converges.
    """
    inserted = updated = unchanged = 0
    try:
        with db_session.SessionLocal() as session:
            for line in chunk:
                customer, created = _register_customer(session, line.customer_id_ext)
                current: CustomerService | None = session.scalar(
                    select(CustomerService).where(
                        CustomerService.customer_id == customer.id,
                        CustomerService.data_origin == DataOrigin.DEMO_IMPORT,
                        CustomerService.service_type == FEATURE_SNAPSHOT_SERVICE_TYPE,
                        CustomerService.valid_to.is_(None),
                    )
                )
                if current is not None and current.attributes == line.attributes:
                    unchanged += 1
                    continue
                _upsert_service_snapshot(
                    session,
                    customer_id=customer.id,
                    data_origin=DataOrigin.DEMO_IMPORT,
                    service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
                    attributes=line.attributes,
                )
                if created:
                    inserted += 1
                else:
                    updated += 1
            session.commit()
    except IntegrityError as exc:
        conflict = _translate_integrity(exc)
        if conflict is None:
            raise
        raise conflict from exc
    return inserted, updated, unchanged


def _complete_row(
    import_id: uuid.UUID, report: dict[str, JsonValue], completed_at: datetime
) -> None:
    """Last transaction: ``completed`` plus the bounded report (D21/D23).

    The report dict is pre-flighted against the 16 KB CHECK, so the
    completion commit cannot fail on size; the row's timestamps mirror
    the report's window — ``started_at`` from the first attempt,
    ``completed_at`` from the attempt that completes the run.
    """
    with db_session.SessionLocal() as session:
        row: CustomerImport | None = session.scalar(
            select(CustomerImport).where(CustomerImport.id == import_id)
        )
        if row is None:  # pragma: no cover - the registry row of this run exists
            raise ValueError(f"customer import {import_id} vanished mid-run")
        row.status = ImportStatus.COMPLETED
        row.completed_at = completed_at
        row.report = report
        session.commit()


def _dry_run_report(
    validation: _Validation, *, file_sha256: str, author: str
) -> ImportReport:
    """The dry-run answer: the same counts against the current state (D18).

    Zero writes — not even a registry row: identities and snapshots are
    only READ. A would-be customer counts as ``inserted`` (its snapshot
    would be written), a present identity without a current snapshot or
    with a divergent one as ``updated``, an identical snapshot as
    ``unchanged``. ``import_id`` and ``status`` stay ``None`` — nothing
    was persisted — and the same deterministic report bound applies to
    the response, so a dry run is repeatable.
    """
    inserted = updated = unchanged = 0
    with db_session.SessionLocal() as session:
        for line in validation.valid:
            customer_id: uuid.UUID | None = session.scalar(
                select(Customer.id).where(
                    Customer.customer_id_ext == line.customer_id_ext
                )
            )
            if customer_id is None:
                inserted += 1
                continue
            current: CustomerService | None = session.scalar(
                select(CustomerService).where(
                    CustomerService.customer_id == customer_id,
                    CustomerService.data_origin == DataOrigin.DEMO_IMPORT,
                    CustomerService.service_type == FEATURE_SNAPSHOT_SERVICE_TYPE,
                    CustomerService.valid_to.is_(None),
                )
            )
            if current is not None and current.attributes == line.attributes:
                unchanged += 1
            else:
                updated += 1
    now = datetime.now(UTC)
    report = _build_report(
        validation,
        file_sha256=file_sha256,
        author=author,
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        dry_run=True,
        import_id=None,
        started_at=now,
        completed_at=now,
    )
    return ImportReport.model_validate(_bounded_report_dict(report))


def _run(
    key: str,
    *,
    author: str,
    file_sha256: str,
    validation: _Validation,
    existing: CustomerImport | None,
) -> ImportReport:
    """The writing path behind the guard: fresh run or resume (D21/D22).

    A fresh run persists the row ``running`` first; a resume reuses the
    row's identity and original ``started_at`` and reprocesses the whole
    file — lines a crashed attempt already committed read back as
    ``unchanged`` and write nothing. Chunks commit one transaction each;
    the attempt that reaches the end marks the row ``completed`` with the
    bounded report and answers with the DTO validated FROM that dict, so
    the answer a fresh run gives is byte-identical to its retry.
    """
    if existing is None:
        started_at = datetime.now(UTC)
        import_id = _insert_running_row(
            key=key, author=author, file_sha256=file_sha256, started_at=started_at
        )
    else:
        started_at = existing.started_at
        import_id = existing.id
    inserted = updated = unchanged = 0
    for chunk in _chunks(validation.valid, get_settings().IMPORT_CHUNK_SIZE):
        chunk_inserted, chunk_updated, chunk_unchanged = _process_chunk(chunk)
        inserted += chunk_inserted
        updated += chunk_updated
        unchanged += chunk_unchanged
    completed_at = datetime.now(UTC)
    report = _build_report(
        validation,
        file_sha256=file_sha256,
        author=author,
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        dry_run=False,
        import_id=import_id,
        started_at=started_at,
        completed_at=completed_at,
    )
    bounded = _bounded_report_dict(report)
    _complete_row(import_id, bounded, completed_at)
    return ImportReport.model_validate(bounded)


def import_customers_csv(
    raw_bytes: bytes,
    *,
    idempotency_key: str,
    author: str,
    dry_run: bool = False,
) -> tuple[ImportReport, bool]:
    """Import customers from one raw CSV upload, idempotently (issue #22).

    Returns ``(report, created)`` — the same tuple contract ``predict``
    uses (the route turns ``created`` into 201 vs 200): ``True`` when the
    call started or advanced the writing path (a fresh run or the resume
    that completes a crashed one), ``False`` for a dry run (read-only
    evaluation, never a write) and for a byte-identical replay of a
    completed import.

    The file IS the payload (D4): the engine binds the client key to the
    SHA-256 of these bytes. Validation runs whole before any write (D3) —
    a structural defect (undecodable bytes, no header, unknown or missing
    column) or an over-cap file raises before the registry row, while
    per-line defects accumulate into the report and never write anything.
    On the writing path the row is persisted ``running``, the valid lines
    are processed in chunk transactions (customer + snapshot atomically
    per line, identical snapshots writing NOTHING) and the last
    transaction marks ``completed`` with a bounded report — the answer is
    the DTO validated from that same dict, so a retry replays
    byte-identically. A failed chunk rolls back only its own transaction
    and the row stays ``running``; a retry with the same key and file
    converges (D2).

    The registry row is looked up after validation and guard acquisition
    (D22): a divergent file behind the same key conflicts, a completed
    run replays its persisted report without reprocessing, and a crashed
    ``running`` row resumes. The author is normalized (trimmed) here; the
    length cap is the HTTP contract of the follow-up route.

    ``dry_run`` answers what the import WOULD do against the current
    state with zero writes — not even a registry row (D18) — so it is
    repeatable and deterministic; it takes no guard and no registry
    lookup because it is a read-only evaluation, never a writing path.
    """
    key = _require_key(idempotency_key)
    author = _require_author(author)
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    validation = _validate(raw_bytes)
    if dry_run:
        return (
            _dry_run_report(validation, file_sha256=file_sha256, author=author),
            False,
        )
    with _inflight_guard(key):
        existing = _find_row(key)
        if existing is not None:
            if existing.file_sha256 != file_sha256:
                raise IdempotencyConflictError(
                    f"idempotency key {key!r} was already used with a different file"
                )
            if existing.status is ImportStatus.COMPLETED:
                return ImportReport.model_validate(existing.report), False
        return (
            _run(
                key,
                author=author,
                file_sha256=file_sha256,
                validation=validation,
                existing=existing,
            ),
            True,
        )
