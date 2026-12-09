"""Domain errors raised by application services.

The HTTP mapping lives in ``app.api.errors`` (issue #40): each class
declares the status code and the stable machine-readable code of the
envelope. Messages must be client-safe — they travel in the response body
and therefore never carry payloads, feature values or internals.
"""


class DomainError(Exception):
    """Base class for domain-level failures."""

    status_code: int = 400
    code: str = "domain_error"


class ConcurrencyConflictError(DomainError):
    """An update was based on a stale version (ADR-0014): no lost update."""

    status_code = 409
    code = "concurrency_conflict"


class IdempotencyConflictError(DomainError):
    """An idempotency key was reused with a different payload (ADR-0014)."""

    status_code = 409
    code = "idempotency_conflict"


class OutcomeWindowNotMatureError(DomainError):
    """A prospective negative outcome was asserted before the outcome
    window matured (ADR-0005/0009, issue #10): censoring and incomplete
    follow-up stay distinct from a confirmed negative."""

    status_code = 409
    code = "outcome_window_not_mature"


class PredictionNotFoundError(DomainError):
    """No prediction exists for the requested identifier (issue #10)."""

    status_code = 404
    code = "prediction_not_found"


class BackfillAlreadyRunError(DomainError):
    """The same backfill batch (identical inputs) was already recorded
    (issue #10, ADR-0014): a retry never duplicates history."""

    status_code = 409
    code = "backfill_already_run"


class BatchConflictError(DomainError):
    """A resumed batch received a payload divergent from the recorded one
    (issue #18, ADR-0014): the candidate universe is frozen at creation,
    so a changed universe needs a new batch key."""

    status_code = 409
    code = "batch_conflict"


class InferenceBusyError(DomainError):
    """The inference concurrency limit is saturated (ADR-0012).

    The client may retry later; the limit protects threadpool and latency
    instead of queueing unbounded work.
    """

    status_code = 429
    code = "too_many_requests"


class ActionNotFoundError(DomainError):
    """No retention action exists for the requested identifier (issue #19)."""

    status_code = 404
    code = "action_not_found"


class PredictionNotActionableError(DomainError):
    """An anonymous sandbox prediction cannot receive retention actions
    (issue #19): a decision answers an identified customer's churn risk,
    and a sandbox call has no customer to retain."""

    status_code = 400
    code = "prediction_not_actionable"


class ActionNotEditableError(DomainError):
    """The action cannot be edited as requested (issue #19): terminal
    statuses and a rejected decision freeze the execution fields,
    decisions are immutable except from manual_review, and the resulting
    state must keep the database bundle CHECKs satisfied."""

    status_code = 409
    code = "action_not_editable"


class ActionPayloadTooLargeError(DomainError):
    """The audit snapshot this change would produce exceeds the event
    payload limit (issue #19): the history is append-only, so an
    oversized snapshot is refused deterministically instead of surfacing
    as an integrity failure at the bank."""

    status_code = 400
    code = "action_payload_too_large"


class ImportPayloadTooLargeError(DomainError):
    """The CSV upload exceeds the raw-bytes cap (issue #22, D24/D25): the
    file is refused before decoding, parsing or writing anything — the
    demo import is a bounded administrative operation, not a bulk
    loader."""

    status_code = 413
    code = "payload_too_large"


class ImportTooManyRowsError(DomainError):
    """The CSV file declares more data rows than one import accepts
    (issue #22, D24/D25): the cap is enforced during the pure validation
    phase, before the registry row or any customer write."""

    status_code = 422
    code = "import_too_many_rows"


class ImportInvalidFileError(DomainError):
    """The CSV file is structurally invalid (issue #22, D19/D25): not
    decodable as UTF-8, headerless, missing required columns, carrying an
    unknown column or simply empty. A structural refusal is never a
    per-line report — the file cannot be interpreted at all."""

    status_code = 422
    code = "import_invalid_file"


class CustomerNotFoundError(DomainError):
    """No customer exists for the requested external id (issue #24)."""

    status_code = 404
    code = "customer_not_found"
