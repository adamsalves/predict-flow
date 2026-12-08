"""Pure validation of the CSV import engine (issue #22, D19/D24).

These proofs run against the validation half of
``app.services.customer_import`` directly (the PR #74 pattern of unit
tests for closed internals): no database, no sessions — the validation
phase is pure by design (D3: the whole file is judged before any write),
so every structural refusal, cap and per-field coercion is pinned here
without touching Postgres. The engine-level behavior (transactions,
races, replay, dry run) is proven separately against a real database in
``test_customer_import_service``.

The frozen error codes and the frozen vocabulary are part of the
contract: a value outside its set, a missing ``SeniorCitizen`` or a
ragged row must produce exactly the documented code, because the report
is what a client branches on.
"""

import hashlib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.models import DataOrigin, ImportStatus
from app.schemas.features import FEATURE_NAMES, FEATURES
from app.schemas.import_report import ImportCounts, ImportLineError, ImportReport
from app.services.customer_import import (
    VOCABULARY,
    _bounded_report_dict,
    _estimate_payload_bytes,
    _RejectedLine,
    _require_author,
    _require_key,
    _translate_integrity,
    _validate,
    _ValidLine,
)
from app.services.errors import (
    ConcurrencyConflictError,
    ImportInvalidFileError,
    ImportPayloadTooLargeError,
    ImportTooManyRowsError,
)

TELCO_CACHE = (
    Path(__file__).resolve().parents[2] / "data" / "raw" / ("Telco-Customer-Churn.csv")
)

HEADER = ["customerID", *FEATURE_NAMES]

# One Telco-shaped data row as CSV text cells, overridable per test.
BASE_ROW = {
    "customerID": "C-0001",
    "gender": "Female",
    "SeniorCitizen": "0",
    "Partner": "Yes",
    "Dependents": "No",
    "tenure": "12",
    "PhoneService": "Yes",
    "MultipleLines": "No",
    "InternetService": "Fiber optic",
    "OnlineSecurity": "No",
    "OnlineBackup": "Yes",
    "DeviceProtection": "No",
    "TechSupport": "No",
    "StreamingTV": "Yes",
    "StreamingMovies": "No",
    "Contract": "Month-to-month",
    "PaperlessBilling": "Yes",
    "PaymentMethod": "Electronic check",
    "MonthlyCharges": "89.5",
    "TotalCharges": "1074.0",
}


def _row(**overrides: object) -> list[str]:
    values = dict(BASE_ROW)
    values.update({key: str(value) for key, value in overrides.items()})
    return [values[name] for name in HEADER]


def _file(rows: list[list[str]], *, churn: bool = False) -> bytes:
    """A CSV upload from data rows: the Telco-style header plus rows."""
    lines = [",".join(HEADER + (["Churn"] if churn else []))]
    for row in rows:
        lines.append(",".join(row + (["No"] if churn else [])))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _one_row(**overrides: object) -> bytes:
    return _file([_row(**overrides)])


def _rejected_at(lines: list[_RejectedLine | _ValidLine], index: int) -> _RejectedLine:
    line = lines[index]
    assert isinstance(line, _RejectedLine)
    return line


@contextmanager
def _settings(monkeypatch: pytest.MonkeyPatch, **env: int) -> Iterator[None]:
    """Patch import settings at the source, with the cache cleared twice.

    ``get_settings`` is cached process-wide (lesson of the batch CLI
    tests): the cache must be cleared after the environment is set AND
    after it is restored, or the next test inherits the patched values.
    """
    for name, value in env.items():
        monkeypatch.setenv(name, str(value))
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def test_vocabulary_covers_exactly_the_string_features() -> None:
    """The frozen vocabulary keys are exactly the 15 string-typed contract
    features (issue #22, D19) — no drift between the map and the serving
    contract, and every set is frozen so accidental mutation raises."""
    string_features = {spec.name for spec in FEATURES if spec.dtype == "str"}
    assert set(VOCABULARY) == string_features
    assert len(VOCABULARY) == 15
    for members in VOCABULARY.values():
        assert isinstance(members, frozenset)


def test_telco_real_cache_validates_clean() -> None:
    """The real Telco cache validates wholesale (issue #22, D19): 7043
    data rows, zero rejected, zero blank — and the 11 ' ' TotalCharges
    cells become missing (``None``), the same missingness the
    backfill's imputer consumed. Skipped offline like the dataset
    tests (CI runs pytest before the training smoke)."""
    if not TELCO_CACHE.is_file():
        pytest.skip("Telco cache ausente neste ambiente")
    validation = _validate(TELCO_CACHE.read_bytes())
    assert len(validation.lines) == 7043
    assert len(validation.valid) == 7043
    assert validation.blank_skipped == 0
    blank = next(
        line for line in validation.valid if line.attributes["TotalCharges"] is None
    )
    assert blank.attributes["tenure"] == 0


def test_bytes_over_cap_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The byte cap is enforced by the engine itself (issue #22, D24),
    before decoding — testable without a route."""
    with _settings(monkeypatch, IMPORT_MAX_BYTES=16):
        with pytest.raises(ImportPayloadTooLargeError):
            _validate(_one_row())


def test_undecodable_bytes_refused() -> None:
    """Bytes that are not UTF-8 text are a structural refusal (D19)."""
    with pytest.raises(ImportInvalidFileError):
        _validate(b"\xff\xfe\x00bad")


def test_empty_file_refused() -> None:
    """An empty upload has no header row: structural refusal (D19)."""
    with pytest.raises(ImportInvalidFileError):
        _validate(b"")


def test_leading_blank_line_refused() -> None:
    """The first row IS the header: a leading blank line leaves the file
    headerless and structurally refused (deterministic, documented)."""
    with pytest.raises(ImportInvalidFileError):
        _validate(b"\n" + _one_row())


def test_unknown_column_refused() -> None:
    """A column outside the contract is a structural refusal — it would
    silently drop data (issue #22, D19)."""
    header = [*HEADER, "NotAFeature"]
    rows = [_row() + ["x"]]
    lines = [",".join(header), ",".join(rows[0])]
    with pytest.raises(ImportInvalidFileError):
        _validate("\n".join(lines).encode("utf-8"))


def test_duplicated_column_refused() -> None:
    """A column appearing twice is a structural refusal: the last
    occurrence would silently win and drop the first column's data — the
    same silent-drop hazard as an unknown column (review of PR 2,
    SUGESTÃO 3). Applies to optional columns too: a lone ``Churn`` is
    accepted (D15), but a second one is not."""
    gender_cell = _row()[HEADER.index("gender")]
    cases = (
        ("gender", [*HEADER, "gender"], _row() + [gender_cell]),
        ("Churn", [*HEADER, "Churn", "Churn"], _row() + ["No", "No"]),
    )
    for repeated, header, row in cases:
        lines = [",".join(header), ",".join(row)]
        with pytest.raises(ImportInvalidFileError, match=f"duplicated.*{repeated}"):
            _validate("\n".join(lines).encode("utf-8"))


def test_missing_required_column_refused() -> None:
    """A header without the identity or one of the 19 features is
    structural — the file cannot produce contract rows (D19)."""
    header = [name for name in HEADER if name != "TotalCharges"]
    rows = [_row()[:-1]]
    lines = [",".join(header), ",".join(rows[0])]
    with pytest.raises(ImportInvalidFileError):
        _validate("\n".join(lines).encode("utf-8"))


def test_row_cap_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The row cap counts data rows only (blank lines excluded) and
    refuses the file during validation — before the registry row or any
    customer write (issue #22, D24)."""
    with _settings(monkeypatch, IMPORT_MAX_ROWS=2):
        rows = [
            _row(customerID="C-1"),
            [],
            _row(customerID="C-2"),
            _row(customerID="C-3"),
        ]
        with pytest.raises(ImportTooManyRowsError):
            _validate(_file(rows))


def test_import_settings_reject_non_positive_values() -> None:
    """``IMPORT_CHUNK_SIZE``/``IMPORT_MAX_ROWS``/``IMPORT_MAX_BYTES`` keep
    the ``ge=1`` floor: zero and negative values are settings errors at
    the source, never silent runtime misbehavior (issue #22, D24;
    precedent: ``WORKLIST_CAPACITY``)."""
    settings = Settings()
    assert settings.IMPORT_CHUNK_SIZE == 200
    assert settings.IMPORT_MAX_ROWS == 10_000
    assert settings.IMPORT_MAX_BYTES == 2_097_152
    for invalid in (0, -5):
        with pytest.raises(ValidationError):
            Settings(IMPORT_CHUNK_SIZE=invalid)
        with pytest.raises(ValidationError):
            Settings(IMPORT_MAX_ROWS=invalid)
        with pytest.raises(ValidationError):
            Settings(IMPORT_MAX_BYTES=invalid)


def test_header_normalization_case_padding_and_bom() -> None:
    """Header tokens normalize with ``strip + casefold`` and the file may
    carry a UTF-8 BOM (utf-8-sig): the canonical names still map (D19)."""
    noisy = ",".join(["  CUSTOMERID ", " gender", "SENIORCITIZEN", *HEADER[3:]]).encode(
        "utf-8"
    )
    body = ",".join(_row())
    validation = _validate(b"\xef\xbb\xbf" + noisy + b"\n" + body.encode("utf-8"))
    assert len(validation.valid) == 1


def test_churn_column_is_accepted_and_ignored() -> None:
    """``Churn`` rides along (Telco shape) but the import never reads it:
    neither the attributes nor the report carry it (issue #22, D19)."""
    validation = _validate(_file([_row(), _row(customerID="C-2")], churn=True))
    assert len(validation.valid) == 2
    assert all("Churn" not in line.attributes for line in validation.valid)


def test_valid_row_attributes_follow_contract_dtypes() -> None:
    """Attributes carry exactly the 19 contract features with per-contract
    types: strings stay strings, ``SeniorCitizen``/``tenure`` are ints,
    the charges are floats and a blank ``TotalCharges`` means missing
    (issue #22, D19/D20) — the shape ``fetch_batch_candidates`` passes
    as-is to the scorer."""
    validation = _validate(_one_row(TotalCharges=" "))
    (line,) = validation.valid
    assert line.customer_id_ext == "C-0001"
    attributes = line.attributes
    assert set(attributes) == set(FEATURE_NAMES)
    assert attributes["gender"] == "Female"
    assert attributes["SeniorCitizen"] == 0
    assert isinstance(attributes["SeniorCitizen"], int)
    assert attributes["tenure"] == 12
    assert isinstance(attributes["tenure"], int)
    assert attributes["MonthlyCharges"] == 89.5
    assert isinstance(attributes["MonthlyCharges"], float)
    assert attributes["TotalCharges"] is None


def test_senior_citizen_blank_or_missing_is_required() -> None:
    """A missing ``SeniorCitizen`` cell is a line error, never ``None``:
    through the serving preprocessor a missing value would silently ride
    the categorical branch as all-zeros (issue #22, D19)."""
    for candidate in (_one_row(SeniorCitizen=" "), _one_row(SeniorCitizen="")):
        validation = _validate(candidate)
        line = _rejected_at(validation.lines, 0)
        assert [(error.field, error.code) for error in line.errors] == [
            ("SeniorCitizen", "required")
        ]


def test_senior_citizen_outside_flag_domain_is_range() -> None:
    """``SeniorCitizen`` is a flag ∈ {0, 1}: any other integer — including
    other non-negative ones like 2 — is a ``range`` defect (D19)."""
    for bad in ("2", "-1", "7"):
        validation = _validate(_one_row(SeniorCitizen=bad))
        line = _rejected_at(validation.lines, 0)
        assert [(error.field, error.code) for error in line.errors] == [
            ("SeniorCitizen", "range")
        ]


def test_negative_numerics_are_range() -> None:
    """The tenure/charge features are non-negative amounts (D19)."""
    for field in ("tenure", "MonthlyCharges", "TotalCharges"):
        validation = _validate(_one_row(**{field: "-1"}))
        line = _rejected_at(validation.lines, 0)
        assert [(error.field, error.code) for error in line.errors] == [
            (field, "range")
        ]


def test_non_numeric_or_non_finite_numerics_are_type() -> None:
    """Values that do not parse as the contract dtype — including
    non-finite floats, which the JSONB snapshot could not carry and the
    serving float contract rejects — are ``type`` defects (D19)."""
    for candidate in (
        _one_row(tenure="abc"),
        _one_row(MonthlyCharges="abc"),
        _one_row(tenure="12.5"),
        _one_row(MonthlyCharges="nan"),
        _one_row(TotalCharges="inf"),
    ):
        validation = _validate(candidate)
        line = _rejected_at(validation.lines, 0)
        assert len(line.errors) == 1
        assert line.errors[0].code == "type"


def test_string_features_enforce_required_and_vocabulary_per_field() -> None:
    """Every string feature enforces non-empty (``required``) and the
    frozen set (``vocabulary``) — one synthetic violation per field
    proves no vocabulary entry is unchecked (issue #22, D19)."""
    for field, members in VOCABULARY.items():
        blank = _one_row(**{field: " "})
        line = _rejected_at(_validate(blank).lines, 0)
        assert [(error.field, error.code) for error in line.errors] == [
            (field, "required")
        ]
        nonsense = next(iter({"Nonsense", "Nope"} - members))
        line = _rejected_at(_validate(_one_row(**{field: nonsense})).lines, 0)
        assert [(error.field, error.code) for error in line.errors] == [
            (field, "vocabulary")
        ]


def test_duplicate_customer_id_invalidates_the_later_line() -> None:
    """One row per customer per file: the repeated ``customerID`` marks
    the LATER line ``duplicate`` — even when the earlier line was itself
    rejected for another field — which also keeps the engine's
    ``autoflush=False`` chunk transactions free of same-file duplicates
    (issue #22, D19)."""
    rows = [_row(customerID="C-1", gender="Nonsense"), _row(customerID="C-1")]
    validation = _validate(_file(rows))
    first = _rejected_at(validation.lines, 0)
    assert [(error.field, error.code) for error in first.errors] == [
        ("gender", "vocabulary")
    ]
    second = _rejected_at(validation.lines, 1)
    assert [(error.field, error.code) for error in second.errors] == [
        ("customerID", "duplicate")
    ]


def test_ragged_rows_report_missing_and_extra_fields() -> None:
    """A shorter row reports ``ragged`` once per missing column; a longer
    one reports ``ragged`` once, anchored at the row's first column (the
    overflow has no column name of its own) (issue #22, D19)."""
    short = _row()[:-2]  # MonthlyCharges and TotalCharges missing
    validation = _validate(_file([short]))
    line = _rejected_at(validation.lines, 0)
    assert [(error.field, error.code) for error in line.errors] == [
        ("MonthlyCharges", "ragged"),
        ("TotalCharges", "ragged"),
    ]
    long = _row() + ["extra", "cells"]
    validation = _validate(_file([long]))
    line = _rejected_at(validation.lines, 0)
    assert [(error.field, error.code) for error in line.errors] == [
        ("customerID", "ragged")
    ]


def test_blank_rows_skip_and_do_not_consume_line_numbers() -> None:
    """Blank rows (no values at all) are counted in ``blank_skipped``,
    excluded from ``total`` and never consume a line number — the
    invalid line after them stays line 1 (issue #22, D19/D23)."""
    rows = [[], ["", "", " ", ""], _row(customerID="C-1", gender="Nonsense")]
    validation = _validate(_file(rows))
    assert validation.blank_skipped == 2
    assert len(validation.lines) == 1
    line = _rejected_at(validation.lines, 0)
    assert line.line == 1
    assert [(error.field, error.code) for error in line.errors] == [
        ("gender", "vocabulary")
    ]


def test_require_key_and_author_must_be_non_empty() -> None:
    """The key and the author are caller contracts at service level:
    trimmed and non-empty — the author length cap is the HTTP contract
    of the follow-up route (issue #22, D18)."""
    with pytest.raises(ValueError):
        _require_key("   ")
    with pytest.raises(ValueError):
        _require_author("   ")
    assert _require_key(" k1 ") == "k1"
    assert _require_author(" analyst ") == "analyst"


class _DiagOrigin(Exception):
    """A psycopg-shaped origin carrying only the diagnostic the helper reads."""

    def __init__(self, constraint_name: str | None) -> None:
        super().__init__("stub origin")
        self.diag = SimpleNamespace(constraint_name=constraint_name)


def _integrity_with(constraint: str | None) -> IntegrityError:
    return IntegrityError(
        "INSERT INTO customer_imports ...", {}, _DiagOrigin(constraint)
    )


def test_translate_integrity_maps_only_the_two_arbitrating_uniques() -> None:
    """Constraint translation is a closed list (issue #22, D22, the S-c
    pattern of PR #74): the registry key unique and the current-snapshot
    partial index become concurrency conflicts; a CHECK that reaches the
    bank and a missing diagnostic stay untranslated — a raw
    IntegrityError there is a bug, never a client answer."""
    key_conflict = _translate_integrity(
        _integrity_with("uq_customer_imports_idempotency_key")
    )
    assert isinstance(key_conflict, ConcurrencyConflictError)
    snapshot_conflict = _translate_integrity(
        _integrity_with("uq_customer_services_current")
    )
    assert isinstance(snapshot_conflict, ConcurrencyConflictError)
    assert (
        _translate_integrity(_integrity_with("ck_customer_imports_author_normalized"))
        is None
    )
    assert _translate_integrity(_integrity_with(None)) is None


def _report(errors: int, per_error_chars: int) -> ImportReport:
    """A report DTO with ``errors`` oversized line entries (D23)."""
    return ImportReport(
        import_id=uuid.uuid4(),
        dry_run=False,
        file_sha256=hashlib.sha256(b"x").hexdigest(),
        origin=DataOrigin.DEMO_IMPORT,
        author="analyst",
        status=ImportStatus.COMPLETED,
        counts=ImportCounts(
            total=errors,
            inserted=0,
            updated=0,
            unchanged=0,
            invalid=errors,
            blank_skipped=0,
        ),
        errors=[
            ImportLineError(
                line=index + 1,
                customer_id_ext="C-" + "x" * per_error_chars,
                fields=[],
            )
            for index in range(errors)
        ],
        errors_total=errors,
        errors_truncated=0,
        started_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        completed_at=datetime(2026, 12, 1, 12, 1, tzinfo=UTC),
    )


def test_bounded_report_truncates_from_the_end_deterministically() -> None:
    """The pre-flight truncates the report from the END, keeping the first
    errors in file order, until the estimate fits the 16 KB bound —
    ``errors_truncated`` counts every dropped line entry, the counts stay
    intact and the truncation is deterministic (issue #22, D23)."""
    report = _report(errors=200, per_error_chars=400)
    bounded = _bounded_report_dict(report)
    kept_errors = bounded["errors"]
    assert isinstance(kept_errors, list)
    truncated = bounded["errors_truncated"]
    total = bounded["errors_total"]
    counts = bounded["counts"]
    assert isinstance(truncated, int)
    assert isinstance(total, int)
    assert isinstance(counts, dict)
    assert truncated == total - len(kept_errors)
    assert len(kept_errors) < 200
    assert total == 200
    assert counts["invalid"] == 200
    kept_lines = []
    for entry in kept_errors:
        assert isinstance(entry, dict)
        kept_lines.append(entry["line"])
    assert kept_lines == list(range(1, len(kept_lines) + 1))
    # Deterministic: the same report bounds to the same dict.
    assert _bounded_report_dict(report) == bounded
    # The estimate that the loop used is the conservative one the CHECK
    # measures with pg_column_size — the bounded dict fits 16 KB.
    assert _estimate_payload_bytes(bounded) <= 16384


def test_bounded_report_of_small_report_is_untouched() -> None:
    """A report that already fits carries every error with
    ``errors_truncated == 0`` (issue #22, D23)."""
    report = _report(errors=3, per_error_chars=10)
    bounded = _bounded_report_dict(report)
    kept_errors = bounded["errors"]
    assert isinstance(kept_errors, list)
    assert bounded["errors_truncated"] == 0
    assert len(kept_errors) == 3
    assert bounded["errors_total"] == 3


def test_bounded_report_values_round_trip_into_the_dto() -> None:
    """The persisted form is what a replay validates: the bounded dict
    round-trips into an equal DTO — datetimes aware UTC, enums as their
    stored values (issue #22, D23)."""
    bounded = _bounded_report_dict(_report(errors=2, per_error_chars=10))
    validated = ImportReport.model_validate(bounded)
    assert ImportReport.model_validate(validated.model_dump(mode="json")) == validated
