"""Retention action endpoints (issue #19, ADR-0011/0014/0015).

Thin routes over the idempotent action service (``app.services.actions``):
the error envelope, pagination and the ``Idempotency-Key`` annotation
come from the cross-cutting conventions. The service owns the transaction
and commits its own unit of work — the route never commits the session —
and no domain error is caught here: the global handlers
(``app.api.errors``) map every declared failure to the common envelope.
No route needs the model or the concurrency gate: nothing here runs
inference.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.errors import COMMON_ERROR_RESPONSES
from app.api.idempotency import IdempotencyKey
from app.api.pagination import page_params
from app.db.session import get_session
from app.models import ActionDecision, ActionStatus, ActionType, DataOrigin
from app.schemas.errors import ErrorResponse
from app.schemas.pagination import Page, PageParams
from app.schemas.retention_action import (
    RetentionActionCreateRequest,
    RetentionActionDetail,
    RetentionActionPatchRequest,
    RetentionActionSummary,
)
from app.services import actions

router = APIRouter(tags=["actions"], responses=COMMON_ERROR_RESPONSES)


@router.post(
    "/actions",
    response_model=RetentionActionDetail,
    status_code=201,
    responses={
        200: {"model": RetentionActionDetail, "description": "Idempotent replay"},
        400: {
            "model": ErrorResponse,
            "description": (
                "Anonymous prediction (prediction_not_actionable) or an"
                " audit snapshot over the history payload limit"
                " (action_payload_too_large)"
            ),
        },
        404: {
            "model": ErrorResponse,
            "description": "Unknown prediction (prediction_not_found)",
        },
        409: {
            "model": ErrorResponse,
            "description": (
                "Idempotency key reused with a different payload"
                " (idempotency_conflict), or the loser of the concurrent"
                " first write (concurrency_conflict)"
            ),
        },
    },
)
def create_action(
    response: Response,
    payload: RetentionActionCreateRequest,
    idempotency_key: IdempotencyKey,
    session: Annotated[Session, Depends(get_session)],
) -> RetentionActionDetail:
    """Record one retention decision against a prediction (issue #19).

    Executable decisions (direct/accepted/adjusted) carry ``action_type``
    and ``owner``, start ``planned`` and answer 201; ``rejected`` and
    ``manual_review`` decisions store no action at all. A repeated call
    with the same key and an equivalent payload replays the action's
    CURRENT stored state — never a snapshot of the first answer — with
    200 (ADR-0014); the same key with a divergent payload conflicts
    (409). Domain failures map to the envelope by the global handlers.
    """
    detail, replay = actions.create_action(
        session, payload, idempotency_key=idempotency_key
    )
    if replay:
        response.status_code = 200
    return detail


@router.patch(
    "/actions/{action_id}",
    response_model=RetentionActionDetail,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Audit snapshot over the history payload limit",
        },
        404: {
            "model": ErrorResponse,
            "description": "Unknown action (action_not_found)",
        },
        409: {
            "model": ErrorResponse,
            "description": (
                "Idempotency key reused with a different payload/target"
                " (idempotency_conflict), a stale expected_version"
                " (concurrency_conflict), or a frozen action"
                " (action_not_editable)"
            ),
        },
    },
)
def update_action(
    action_id: uuid.UUID,
    payload: RetentionActionPatchRequest,
    idempotency_key: IdempotencyKey,
    session: Annotated[Session, Depends(get_session)],
) -> RetentionActionDetail:
    """Update one action idempotently with optimistic concurrency (issue #19).

    A patch is always answered with 200: the effective update, a no-op
    patch (version-checked and key-registered, but bumping nothing) and
    an idempotent replay that re-reads the CURRENT stored state. Domain
    failures — unknown action, stale version, frozen fields — map to the
    envelope by the global handlers; the route stays thin.
    """
    detail, _replay = actions.update_action(
        session, action_id, payload, idempotency_key=idempotency_key
    )
    return detail


@router.get("/actions", response_model=Page[RetentionActionSummary])
def list_actions(
    session: Annotated[Session, Depends(get_session)],
    params: Annotated[PageParams, Depends(page_params)],
    status: ActionStatus | None = None,
    action_type: ActionType | None = None,
    decision: ActionDecision | None = None,
    prediction_id: uuid.UUID | None = None,
    customer_id_ext: str | None = None,
    data_origin: DataOrigin | None = None,
) -> Page[RetentionActionSummary]:
    """List retention actions, newest first (issue #19).

    Unlike the prediction listing there is NO origin default: an absent
    ``data_origin`` lists actions across every origin, because a decision
    is work either way. ``customer_id_ext`` resolves through the
    customers table — an unknown identity yields an empty page, not an
    error, like every other list of the API. Pagination follows the #40
    convention: bounded limit and ``created_at DESC`` with the ``id``
    tie-break, so pages never repeat or skip rows.
    """
    rows, total = actions.list_actions(
        session,
        params=params,
        status=status,
        action_type=action_type,
        decision=decision,
        prediction_id=prediction_id,
        customer_id_ext=customer_id_ext,
        data_origin=data_origin,
    )
    return Page(items=rows, total=total, limit=params.limit, offset=params.offset)


@router.get(
    "/actions/{action_id}",
    response_model=RetentionActionDetail,
    responses={
        404: {
            "model": ErrorResponse,
            "description": "Unknown action (action_not_found)",
        },
    },
)
def get_action(
    action_id: uuid.UUID,
    session: Annotated[Session, Depends(get_session)],
) -> RetentionActionDetail:
    """One action's current state plus its history, oldest first (issue #19).

    Route order (D10): PR 4 declares ``GET /actions/outcomes-report``
    BEFORE this ``{action_id}`` route in the file — the literal report
    path must win over the path parameter. While the report route does
    not exist yet, a request to ``/actions/outcomes-report`` falls into
    ``{action_id}`` and fails UUID validation with the common 422
    envelope: an expected interim state, not a bug.
    """
    return actions.get_action(session, action_id)
