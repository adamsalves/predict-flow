"""Customer CSV import endpoint (issue #22).

The route stays thin: the multipart envelope is parsed by FastAPI's
declared ``Form``/``File`` parameters and the whole operation
(validation, idempotency, chunked writes, replay) lives in the
application service. The byte cap of the upload is enforced BEFORE any
body parsing by the edge middleware in ``app.api.body_limit`` — a
``Depends`` cap cannot run earlier than the form parse, which this
FastAPI reads in the request handler before resolving dependencies. The
handler is ``def`` (ADR-0012): the multipart IO happens in the async
phases of the request (the form parsing, before the handler runs) and
the synchronous service work executes in the threadpool like every
other route — never on the event loop.

This is a demo-local administrative endpoint (ADR-0010): it is not
authenticated and never exposed as-is — real customer data requires the
identity/authorization work tracked in issue #17 plus a deployment
review, before this import would ever face anything but the local demo.
"""

from typing import Annotated

from fastapi import APIRouter, File, Form, Response, UploadFile
from pydantic import StringConstraints

from app.api.errors import COMMON_ERROR_RESPONSES
from app.api.idempotency import IdempotencyKey
from app.schemas.errors import ErrorResponse
from app.schemas.import_report import ImportReport
from app.services.customer_import import import_customers_csv

router = APIRouter(tags=["customers"], responses=COMMON_ERROR_RESPONSES)

# Author cap of the import report (issue #22, D10/D29): the route
# rejects blank and overlong values in the annotation, so a bad author
# is a 422 — never the service's bare ``ValueError`` (a 500) that stays
# reachable only for direct callers of the engine.
_Author = Annotated[
    str,
    Form(),
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]


@router.post(
    "/customers/import",
    response_model=ImportReport,
    status_code=201,
    responses={
        200: {
            "model": ImportReport,
            "description": "Idempotent replay or dry run",
        },
        400: {
            "model": ErrorResponse,
            "description": "Malformed multipart envelope",
        },
        409: {
            "model": ErrorResponse,
            "description": (
                "Key reused with a different file (idempotency_conflict)"
                " or another import in flight for the same key"
                " (concurrency_conflict)"
            ),
        },
        413: {
            "model": ErrorResponse,
            "description": "Upload exceeds IMPORT_MAX_BYTES (payload_too_large)",
        },
        422: {
            "model": ErrorResponse,
            "description": (
                "Request validation, IMPORT_MAX_ROWS exceeded"
                " (import_too_many_rows) or structurally invalid file"
                " (import_invalid_file)"
            ),
        },
    },
)
def import_customers(
    response: Response,
    file: Annotated[
        UploadFile,
        File(description="CSV upload: customerID column plus the 19 contract features"),
    ],
    dry_run: Annotated[
        bool,
        Form(description="Validate and report without writing anything"),
    ],
    idempotency_key: IdempotencyKey,
    author: _Author = "csv-import",
) -> ImportReport:
    """Import customers from one CSV upload, idempotently (issue #22).

    The file IS the payload: the ``Idempotency-Key`` binds to the
    SHA-256 of the uploaded bytes, so a repeated call with the same key
    and file replays the persisted report (200) without reprocessing or
    duplicating history; the same key with a different file conflicts
    (409 ``idempotency_conflict``); a second call while the same key is
    still in flight conflicts (409 ``concurrency_conflict``). A fresh
    import is 201 and answers the report validated from the persisted
    JSONB, so its own retry is byte-identical.

    ``dry_run`` is required (explicit intent — a casual POST without the
    flag never writes by accident): it validates the whole file against
    the current state and reports what would happen with zero writes —
    not even a registry row — so it is always 200 and repeatable.

    The caps are two: ``IMPORT_MAX_BYTES`` on the raw upload (413,
    enforced by the edge middleware before the body is read) and
    ``IMPORT_MAX_ROWS`` on the data rows (422
    ``import_too_many_rows``). A structurally invalid file —
    undecodable, headerless, unknown column, empty — is 422
    ``import_invalid_file``; per-line defects are reported in the
    response, never written. Rows are written in chunk transactions and
    a crashed attempt resumes on the next identical call. ``author`` is
    optional (default ``csv-import``), trimmed, 1–100 characters, and
    never part of any identity. ``dry_run``/``author`` are form fields,
    never query parameters — the envelope is multipart/form-data.

    Data origin is fixed to ``demo_import`` and every snapshot follows
    the ``feature_snapshot`` service convention, so a later scoring
    batch (issue #18) can score what this import landed.
    """
    raw = bytes(file.file.read())
    report, created = import_customers_csv(
        raw, idempotency_key=idempotency_key, author=author, dry_run=dry_run
    )
    if not created:
        response.status_code = 200
    return report
