"""Prediction endpoints (issues #9 and #10).

The routes stay thin: validation and the envelope come from the
cross-cutting conventions (#40), the model from the lifespan (#8), the
concurrency gate from app state, and orchestration from the application
services. Inference runs in the threadpool (``def``, ADR-0012) and never
touches the event loop; the listing is read-only.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import AfterValidator
from sqlalchemy.orm import Session

from app.api.errors import COMMON_ERROR_RESPONSES
from app.api.pagination import page_params
from app.core.config import get_settings
from app.db.session import get_session
from app.models import ChurnPrediction, Customer, DataOrigin
from app.schemas.errors import ErrorResponse
from app.schemas.outcome import OutcomePatchRequest
from app.schemas.pagination import MAX_PAGE_SIZE, Page, PageParams
from app.schemas.prediction import (
    OutcomeState,
    PredictionSummary,
    PredictRequest,
    PredictResponse,
    WorklistItem,
    WorklistResponse,
)
from app.services import prediction_queries
from app.services.model_loader import LoadedModel
from app.services.outcomes import apply_outcome
from app.services.predict import predict

router = APIRouter(tags=["predict"], responses=COMMON_ERROR_RESPONSES)


def _normalized_key(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("idempotency key must not be blank")
    return normalized


IdempotencyKey = Annotated[
    str,
    Header(min_length=1, description="Client-generated key for safe retries"),
    AfterValidator(_normalized_key),
]


@router.post(
    "/predict",
    response_model=PredictResponse,
    status_code=201,
    responses={
        200: {"model": PredictResponse, "description": "Idempotent replay"},
        409: {
            "model": ErrorResponse,
            "description": "Key reused with a different payload",
        },
        429: {
            "model": ErrorResponse,
            "description": "Inference concurrency limit reached",
        },
        503: {
            "model": ErrorResponse,
            "description": "Model or concurrency gate not loaded",
        },
    },
)
def create_prediction(
    request: Request,
    response: Response,
    payload: PredictRequest,
    idempotency_key: IdempotencyKey,
) -> PredictResponse:
    """Score one contract-shaped input row, persist and explain it.

    A repeated call with the same key and an equivalent payload replays
    the recorded result (200) without duplicating history; the same key
    with a different payload is a conflict (409). A fresh prediction is
    201.
    """
    loaded: LoadedModel | None = getattr(request.app.state, "loaded_model", None)
    if loaded is None:
        raise HTTPException(status_code=503, detail="model not loaded")
    semaphore = getattr(request.app.state, "predict_semaphore", None)
    if semaphore is None:
        raise HTTPException(status_code=503, detail="predict gate not initialized")
    result, created = predict(
        loaded,
        payload,
        idempotency_key=idempotency_key,
        semaphore=semaphore,
    )
    if not created:
        response.status_code = 200
    return result


def _summary_from_row(
    row: ChurnPrediction, customer_id_ext: str | None
) -> PredictionSummary:
    """Project the persisted row to the API contract shared by the outcome
    patch and the list endpoint (issue #10). The caller resolves
    ``customer_id_ext`` — one lookup for the patch, a batched identity map
    for the listing (no per-row query)."""
    return PredictionSummary(
        prediction_id=row.id,
        customer_id_ext=customer_id_ext,
        model_version=row.model_version,
        data_origin=row.data_origin,
        score_at=row.score_at,
        churn_probability=row.churn_probability,
        decision_threshold=row.decision_threshold,
        risk_band=row.risk_band,
        is_current=row.is_current,
        outcome=OutcomeState(
            actual_churn=row.actual_churn,
            outcome_origin=row.outcome_origin,
            outcome_recorded_by=row.outcome_recorded_by,
            outcome_observed_at=row.outcome_observed_at,
            outcome_recorded_at=row.outcome_recorded_at,
            outcome_updated_at=row.outcome_updated_at,
            censored_at=row.censored_at,
            outcome_version=row.outcome_version,
        ),
    )


@router.patch(
    "/predictions/{prediction_id}/outcome",
    response_model=PredictionSummary,
    responses={
        404: {"model": ErrorResponse, "description": "Unknown prediction"},
        409: {
            "model": ErrorResponse,
            "description": (
                "Idempotency key reused with a different payload/target,"
                " stale expected_version, or immature prospective negative"
            ),
        },
    },
)
def update_outcome(
    payload: OutcomePatchRequest,
    prediction_id: uuid.UUID,
    idempotency_key: IdempotencyKey,
    session: Annotated[Session, Depends(get_session)],
) -> PredictionSummary:
    """Record or correct an outcome idempotently (issue #10, ADR-0014).

    A repeated call with the same key, target and equivalent payload
    replays the stored state (200) without re-executing the update; the
    same key against another prediction or with a different payload
    conflicts (409). Domain failures — unknown prediction, stale version,
    immature prospective negative — map to the envelope by the global
    handlers; the route stays thin.
    """
    row, _replay = apply_outcome(
        session,
        prediction_id,
        idempotency_key=idempotency_key,
        expected_version=payload.expected_version,
        actual_churn=payload.actual_churn,
        recorded_by=payload.recorded_by,
        observed_at=payload.observed_at,
    )
    ext: str | None = None
    if row.customer_id is not None:
        ext = session.get_one(Customer, row.customer_id).customer_id_ext
    return _summary_from_row(row, ext)


@router.get("/predictions", response_model=Page[PredictionSummary])
def list_predictions(
    session: Annotated[Session, Depends(get_session)],
    params: Annotated[PageParams, Depends(page_params)],
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
    customer_id_ext: str | None = None,
    model_version: str | None = None,
    has_outcome: bool | None = None,
    is_current: bool | None = None,
) -> Page[PredictionSummary]:
    """List predictions in stable reverse-chronological order (issue #10, D7).

    The origin defaults to ``prospective`` on the server: demo/backfill
    rows are only listed when asked for explicitly, and anonymous sandbox
    predictions are never listed — the identity filter is unconditional.
    Pagination follows the #40 convention: bounded limit, ``score_at
    DESC`` with the ``id`` tie-break, so pages never repeat or skip rows.
    """
    rows, total, identities = prediction_queries.list_predictions(
        session,
        params=params,
        origin=origin,
        customer_id_ext=customer_id_ext,
        model_version=model_version,
        has_outcome=has_outcome,
        is_current=is_current,
    )
    items = [
        _summary_from_row(
            row,
            identities.get(row.customer_id) if row.customer_id is not None else None,
        )
        for row in rows
    ]
    return Page(items=items, total=total, limit=params.limit, offset=params.offset)


@router.get(
    "/worklist",
    response_model=WorklistResponse,
    responses={
        503: {
            "model": ErrorResponse,
            "description": "Model not loaded",
        },
    },
)
def get_worklist(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
    risk_band: Literal["high", "low"] | None = None,
    model_version: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=MAX_PAGE_SIZE)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WorklistResponse:
    """Rank the current customer worklist by monthly exposure (issue #18).

    Exposure is ``churn_probability × monthly_charges`` — the monthly bill
    the current prediction puts at stake — ordered DESC NULLS LAST with
    the ``id`` tie-break: the exact expression the exposure index stores,
    so ranking and served value cannot drift. The queue is one origin
    (default ``prospective``), identified and current only: anonymous
    sandbox rows and superseded predictions never appear. The page size
    defaults to ``WORKLIST_CAPACITY`` and may exceed the #40 page bound by
    configuration; an explicit ``limit`` obeys it (1–100). Target
    limitations and the scope note mirror POST /predict (ADR-0009): the
    exposure ranks a probability of a historical label against a recorded
    bill — a contact priority, never a live churn forecast and never a
    claim about money an intervention would recover.
    """
    loaded: LoadedModel | None = getattr(request.app.state, "loaded_model", None)
    if loaded is None:
        raise HTTPException(status_code=503, detail="model not loaded")
    effective_limit = limit if limit is not None else get_settings().WORKLIST_CAPACITY
    entries, total, identities = prediction_queries.list_worklist(
        session,
        origin=origin,
        risk_band=risk_band,
        model_version=model_version,
        limit=effective_limit,
        offset=offset,
    )
    items: list[WorklistItem] = []
    for entry in entries:
        row = entry.prediction
        summary = _summary_from_row(
            row,
            identities.get(row.customer_id) if row.customer_id is not None else None,
        )
        items.append(
            WorklistItem(
                **summary.model_dump(),
                # The numeric column arrives as Decimal; the contract is the
                # honest float of the recorded two-decimal bill. Exposure
                # comes from the float8 SQL result, already a float.
                monthly_charges=(
                    float(row.monthly_charges)
                    if row.monthly_charges is not None
                    else None
                ),
                monthly_exposure=entry.monthly_exposure,
            )
        )
    return WorklistResponse(
        items=items,
        total=total,
        limit=effective_limit,
        offset=offset,
        target_limitations=loaded.manifest.target.limitations,
    )
