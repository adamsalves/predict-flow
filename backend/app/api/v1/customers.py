"""Customer endpoints: CSV import (issue #22) and the read side (issue #24).

The import route stays thin: the multipart envelope is parsed by FastAPI's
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

The read routes (``GET`` listing and 360 view) are thin over
``app.services.customer_queries`` the same way: no try/except here —
the global handlers translate every domain failure to the common
envelope — and no model or concurrency gate, so no 503 exists on this
router.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import StringConstraints
from sqlalchemy.orm import Session

from app.api.errors import COMMON_ERROR_RESPONSES
from app.api.idempotency import IdempotencyKey
from app.api.pagination import page_params
from app.db.session import get_session
from app.schemas.customer import CustomerDetail, CustomerSummary
from app.schemas.errors import ErrorResponse
from app.schemas.import_report import ImportReport
from app.schemas.pagination import Page, PageParams
from app.services import customer_queries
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


@router.get("/customers", response_model=Page[CustomerSummary])
def list_customers(
    session: Annotated[Session, Depends(get_session)],
    params: Annotated[PageParams, Depends(page_params)],
    customer_id_ext: str | None = None,
    risk_band: Literal["high", "low"] | None = None,
) -> Page[CustomerSummary]:
    """List customers with their current predictions (issue #24).

    The read side of the customer registry: one page ordered by
    ``customer_id_ext`` ASC with the defensive ``id`` tie-break of the
    #40 pagination convention (the external id is already unique), so
    pages never repeat or skip rows. The cost is exactly three
    statements whatever the page size — count, page and one batch of
    current predictions for the page — the fixed contract the N+1
    instrument of the HTTP tests pins, so the payload never scales
    queries with rows (D11).

    ``customer_id_ext`` searches by case-insensitive prefix (D3): the
    input is trimmed and its wildcards (``\\``, ``%``, ``_``) are escaped
    in the service, so the term always means "starts with the literal
    text" — never a pattern. ``risk_band`` (D4, the same narrow Literal
    as the worklist) matches the customer whose ANY current prediction —
    one per origin, ADR-0015 — carries the band, so a customer without
    predictions never matches. Every item carries
    ``current_predictions`` with one ``PredictionSummary`` per origin;
    an empty list is the common demo case (identified customers that
    never scored), an item, not an omission. The customer's internal id
    never appears (owner decision P4): the unique external id addresses
    the customer everywhere. Prediction internal ids ride with the
    ``PredictionSummary`` reuse exactly as ``GET /predictions`` serves
    them, and the 360 view resolves one customer's full state.

    Read-only: no model, no concurrency gate, so no 503 — only the
    common {422, 500} responses apply. Route order (D1): declared before
    the path-parameter detail route.
    """
    items, total = customer_queries.list_customers(
        session,
        params=params,
        customer_id_ext=customer_id_ext,
        risk_band=risk_band,
    )
    return Page(items=items, total=total, limit=params.limit, offset=params.offset)


@router.get(
    "/customers/{customer_id_ext}",
    response_model=CustomerDetail,
    responses={
        404: {
            "model": ErrorResponse,
            "description": "Unknown customer (customer_not_found)",
        },
    },
)
def get_customer_detail(
    session: Annotated[Session, Depends(get_session)],
    customer_id_ext: str,
    timeline_limit: Annotated[int, Query(ge=1, le=50)] = 10,
    actions_limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> CustomerDetail:
    """Return the 360 view of one customer in a single request (issue #24).

    Five sections in one request (D6): profile, current service
    snapshots (only the ``valid_to IS NULL`` rows, per origin —
    ADR-0015), the customer's current predictions (one per origin, each
    with its ``OutcomeState``), the timeline and the actions. The
    identity is matched EXACTLY after trimming — unlike the fuzzy prefix
    search of the listing, the detail lookup is the exact one: a
    case-insensitive lookup would return an arbitrary row between two
    case variants of the external id.

    ``timeline`` is the recent bounded window (D7): ``timeline_limit``
    caps the page (default 10, at most 50 — the range is validated in
    the annotation)
    and ``timeline_total`` reports the complete-history size, whose full
    pagination contract is ``GET /api/v1/predictions?customer_id_ext=``
    (issue #10, D8). ``actions`` is bounded the same way (D9, the
    ``RetentionActionSummary`` reuse ratified by the owner): the total
    lives in ``GET /api/v1/actions?customer_id_ext=`` (issue #19) and an
    empty list is the honest "no actions yet".

    An unknown customer maps to the declared 404 ``customer_not_found``
    (D10) by the global error handlers — the route never catches or
    raises HTTP itself. The cost is exactly six statements whatever the
    volumes — profile, snapshots, timeline count, timeline page,
    actions, current predictions — the fixed contract the N+1 instrument
    of the HTTP tests pins. Read-only: no model, no concurrency gate, so
    no 503.
    """
    return customer_queries.get_customer_detail(
        session,
        customer_id_ext=customer_id_ext,
        timeline_limit=timeline_limit,
        actions_limit=actions_limit,
    )
