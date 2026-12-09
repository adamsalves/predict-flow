"""Read-side queries over the prediction history (issue #10, D7).

Listing is read-only: it runs on the request-scoped session from the
``get_session`` dependency (#40) and never writes, so it has no
transaction boundary of its own. The server-side defaults are the
reporting guarantees of ADR-0006: the caller states which origin to list
and the anonymous sandbox predictions (``customer_id NULL``, issue #9)
are never listed at all — the implicit identity filter stays active even
under explicit filters that would otherwise match.

Issue #18 adds the worklist read: the current customer-bound predictions
of one origin ranked by monthly exposure — the probability times the
recorded monthly bill — with the same guarantees (one origin per call,
anonymous rows excluded unconditionally).
"""

from __future__ import annotations

import uuid
from typing import Literal, NamedTuple

from sqlalchemy import ColumnElement, func, not_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.db.pagination import paginate
from app.models import ChurnPrediction, Customer, DataOrigin
from app.schemas.pagination import PageParams
from app.schemas.prediction import OutcomeState, PredictionSummary

# One page costs three fixed queries (count, page, identity lookup) —
# the identity map below replaces one lookup per row (the N+1 the list
# endpoint would inherit from the single-row projection).
IdentityMap = dict[uuid.UUID, str]

# The exposure expression (issue #18, D19): churn probability times the
# recorded monthly charge, evaluated by PostgreSQL in float8 — exactly the
# expression the ``ix_churn_predictions_exposure`` index stores. One Python
# object defines both the ranking and the projected value, so ordering and
# served exposure cannot drift apart. (SQLAlchemy's static type is float;
# the SQL result is NULL when the snapshot lacks the charge, which
# WorklistEntry models as ``float | None`` at the service boundary.)
_exposure: ColumnElement[float] = (
    ChurnPrediction.churn_probability * ChurnPrediction.monthly_charges
)


class WorklistEntry(NamedTuple):
    """One ranked prediction plus the exposure computed by the same SQL
    expression the ordering uses (issue #18, D19)."""

    prediction: ChurnPrediction
    monthly_exposure: float | None


def summary_from_row(
    row: ChurnPrediction, customer_id_ext: str | None
) -> PredictionSummary:
    """Project the persisted row to the API contract shared by the outcome
    patch, the list endpoint and the customer views (issues #10 and #24).
    The caller resolves ``customer_id_ext`` — one lookup for the patch, a
    batched identity map for the listing, the detail's own profile (no
    per-row query anywhere)."""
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


def list_predictions(
    session: Session,
    *,
    params: PageParams,
    origin: DataOrigin,
    customer_id_ext: str | None = None,
    model_version: str | None = None,
    has_outcome: bool | None = None,
    is_current: bool | None = None,
) -> tuple[list[ChurnPrediction], int, IdentityMap]:
    """Return one deterministic page of predictions plus total and identities.

    Ordering is ``score_at DESC`` with the ``id`` tie-break applied by
    ``paginate`` (#40): pages never repeat or skip rows when the sort keys
    tie. The caller resolves ``customer_id_ext`` values from the returned
    identity map instead of touching the session per row. Text filters are
    trimmed like the recorded values they match; an empty filter matches
    nothing (an empty page, not an error).
    """
    stmt: Select[ChurnPrediction] = select(ChurnPrediction).where(
        ChurnPrediction.customer_id.is_not(None),  # anonymous rows: never listed
        ChurnPrediction.data_origin == origin,
    )
    if customer_id_ext is not None:
        normalized = customer_id_ext.strip()
        stmt = stmt.where(
            ChurnPrediction.customer_id.in_(
                select(Customer.id).where(Customer.customer_id_ext == normalized)
            )
        )
    if model_version is not None:
        stmt = stmt.where(ChurnPrediction.model_version == model_version.strip())
    if has_outcome is True:
        stmt = stmt.where(ChurnPrediction.actual_churn.is_not(None))
    elif has_outcome is False:
        stmt = stmt.where(ChurnPrediction.actual_churn.is_(None))
    if is_current is not None:
        # The bare boolean column, not ``is_(is_current)``: PostgreSQL proves
        # a partial index predicate from the bare column (or ``= true``) but
        # not from the ``IS true``/``IS false`` the ORM renders for
        # ``.is_()`` — the same measured reasoning as the worklist read
        # (``list_worklist`` below). Filtering semantics are identical for
        # every value, NULL included (bare and ``not_`` exclude NULL just
        # like ``IS true``/``IS false``). The listing is currently served by
        # the non-partial ``ix_churn_predictions_origin_score``, so this is
        # latent shielding and rule consistency rather than a live plan
        # change today (issue #71).
        if is_current is True:
            stmt = stmt.where(ChurnPrediction.is_current)
        else:
            stmt = stmt.where(not_(ChurnPrediction.is_current))
    rows, total = paginate(
        session,
        stmt,
        order_by=(ChurnPrediction.score_at.desc(),),
        tiebreak=ChurnPrediction.id,
        params=params,
    )
    return rows, total, resolve_identities(session, rows)


def resolve_identities(
    session: Session,
    rows: list[ChurnPrediction],
) -> IdentityMap:
    """Map prediction ``customer_id``s to their external ids in one query."""
    customer_ids = {row.customer_id for row in rows if row.customer_id is not None}
    if not customer_ids:
        return {}
    found = session.execute(
        select(Customer.id, Customer.customer_id_ext).where(
            Customer.id.in_(customer_ids)
        )
    ).all()
    return {customer_id: ext for customer_id, ext in found}


def list_worklist(
    session: Session,
    *,
    origin: DataOrigin,
    risk_band: Literal["high", "low"] | None = None,
    model_version: str | None = None,
    limit: int,
    offset: int,
) -> tuple[list[WorklistEntry], int, IdentityMap]:
    """Return one exposure-ranked page of the current customer worklist.

    The fixed filters are exactly the exposure index's enabling conditions
    (issue #18, D19): current predictions only, identified customers only,
    one origin — the caller states which origin to rank (ADR-0006).
    ``risk_band`` and ``model_version`` are optional refinements against
    the values stored on the row. Ordering is the indexed expression DESC
    NULLS LAST — a prediction whose snapshot lacks ``MonthlyCharges``
    never jumps to the top — with the ``id`` tie-break, so the sort is
    total and pages never repeat or skip rows.

    ``limit``/``offset`` are caller-validated plain ints on purpose: the
    worklist default comes from ``WORKLIST_CAPACITY`` and may exceed the
    #40 page bound by configuration, which ``PageParams`` would reject.

    Pagination replicates ``app.db.pagination.paginate`` (total counted
    over the unpaginated statement, unique tie-break appended last)
    instead of calling it: the page statement must project the exposure
    expression beside the entity — the single source both the ranking and
    the served value read — and ``paginate`` returns scalar entities only.
    """
    stmt: Select[ChurnPrediction, float] = select(ChurnPrediction, _exposure).where(
        # The bare boolean column, not ``is_(True)``: PostgreSQL proves the
        # partial index predicate from ``is_current`` (or ``= true``) but
        # not from the ``IS true`` the ORM renders for ``.is_(True)`` —
        # with it the planner degrades to a Seq Scan plus Sort (measured
        # against the live exposure index). Filtering semantics are
        # identical for every value, NULL included.
        ChurnPrediction.is_current,
        ChurnPrediction.customer_id.is_not(None),  # anonymous rows: never ranked
        ChurnPrediction.data_origin == origin,
    )
    if risk_band is not None:
        stmt = stmt.where(ChurnPrediction.risk_band == risk_band)
    if model_version is not None:
        stmt = stmt.where(ChurnPrediction.model_version == model_version.strip())
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    page_stmt = (
        stmt.order_by(_exposure.desc().nulls_last(), ChurnPrediction.id)
        .limit(limit)
        .offset(offset)
    )
    entries = [WorklistEntry(row[0], row[1]) for row in session.execute(page_stmt)]
    return (
        entries,
        int(total or 0),
        resolve_identities(session, [entry.prediction for entry in entries]),
    )
