"""Read-side customer queries: listing and the 360 view (issue #24).

Both are read-only: they run on the request-scoped session from the
``get_session`` dependency (#40) and never write, so they have no
transaction boundary of their own. Every statement is fixed — the
listing costs exactly three statements and the detail exactly six, so
the served payload never scales queries with rows (the contract the
N+1 tests of the HTTP layer pin). Currency follows ADR-0015 everywhere:
current predictions and current service snapshots are per (customer,
origin), never merged across origins, and the anonymous sandbox
prediction (``customer_id NULL``, issue #9) is unreachable because every
statement is anchored to an identified customer row.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Select, exists, select
from sqlalchemy.orm import Session

from app.db.pagination import paginate
from app.models import (
    ChurnPrediction,
    Customer,
    CustomerService,
    RetentionAction,
)
from app.schemas.customer import (
    CustomerDetail,
    CustomerServiceSnapshot,
    CustomerSummary,
    CustomerTimelineEntry,
)
from app.schemas.explanation import LocalExplanation
from app.schemas.pagination import PageParams
from app.schemas.retention_action import RetentionActionSummary
from app.services.errors import CustomerNotFoundError
from app.services.prediction_queries import summary_from_row


def _prefix_term(customer_id_ext: str) -> str | None:
    """Normalize the search input to an ILIKE prefix, or ``None`` for an
    empty term.

    The user input is trimmed like every other text filter and its
    wildcards (``\\``, ``%``, ``_``) are escaped, so the term always means
    "starts with the literal text" — ``50%`` never becomes "starts with
    5 followed by anything". An empty term cannot match any customer
    (``customer_id_ext`` is stored trimmed and non-empty), so it yields
    an empty page exactly like the other text filters of the API
    (issue #10) instead of silently listing everyone.
    """
    term = customer_id_ext.strip()
    if term == "":
        return None
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_customers(
    session: Session,
    *,
    params: PageParams,
    customer_id_ext: str | None = None,
    risk_band: str | None = None,
) -> tuple[list[CustomerSummary], int]:
    """Return one page of customers plus total, in exactly three statements.

    Fixed shape (count, page, current-prediction batch) — the batch keeps
    the list N+1-free regardless of page size, the contract the HTTP
    tests pin. Ordering is ``customer_id_ext`` ASC with the ``id``
    tie-break applied by ``paginate`` (#40): the external id is unique,
    so the tie-break is defensive, and pages never repeat or skip rows.

    ``customer_id_ext`` searches by case-insensitive prefix (see
    ``_prefix_term``). ``risk_band`` matches the customer whose ANY
    current prediction — one per origin (ADR-0015) — carries the band, so
    a customer without predictions never matches; the narrower band
    domain is enforced at the route (same split as the worklist). Every
    item carries ``current_predictions`` with one ``PredictionSummary``
    per origin; customers without predictions list an empty list — the
    common demo case, not an omission.
    """
    stmt: Select[Customer] = select(Customer)
    if customer_id_ext is not None:
        term = _prefix_term(customer_id_ext)
        if term is None:
            return [], 0
        stmt = stmt.where(Customer.customer_id_ext.ilike(f"{term}%", escape="\\"))
    if risk_band is not None:
        stmt = stmt.where(
            # Bare ``is_current`` column, not ``.is_(True)``: the partial
            # current index predicate is provable from it (same measured
            # reasoning as prediction_queries, issue #71).
            exists(
                select(ChurnPrediction.id).where(
                    ChurnPrediction.customer_id == Customer.id,
                    ChurnPrediction.is_current,
                    ChurnPrediction.risk_band == risk_band,
                )
            )
        )
    customers, total = paginate(
        session,
        stmt,
        order_by=(Customer.customer_id_ext.asc(),),
        tiebreak=Customer.id,
        params=params,
    )
    if not customers:
        return [], total
    # (3) The page's current predictions in one batch. The sandbox row
    # (``customer_id NULL``) cannot appear: the IN list is customer ids.
    current_rows = session.scalars(
        select(ChurnPrediction).where(
            ChurnPrediction.is_current,
            ChurnPrediction.customer_id.in_([customer.id for customer in customers]),
        )
    ).all()
    ext_by_id: dict[uuid.UUID, str] = {
        customer.id: customer.customer_id_ext for customer in customers
    }
    predictions_by_customer: dict[uuid.UUID, list[tuple[str, ChurnPrediction]]] = {}
    for row in current_rows:
        # Inside the guard the id is narrowed: every row matched the IN
        # list of page ids, so None is unreachable.
        if row.customer_id is not None:
            predictions_by_customer.setdefault(row.customer_id, []).append(
                (ext_by_id[row.customer_id], row)
            )
    summaries: list[CustomerSummary] = []
    for customer in customers:
        rows = predictions_by_customer.get(customer.id, [])
        # One entry per origin, deterministic within the customer: the
        # batch statement stays sort-free, the grouping sorts in Python.
        rows.sort(key=lambda entry: entry[1].data_origin)
        summaries.append(
            CustomerSummary(
                customer_id_ext=customer.customer_id_ext,
                created_at=customer.created_at,
                current_predictions=[summary_from_row(row, ext) for ext, row in rows],
            )
        )
    return summaries, total


def get_customer_detail(
    session: Session,
    *,
    customer_id_ext: str,
    timeline_limit: int,
    actions_limit: int,
) -> CustomerDetail:
    """Return the 360 view in exactly six statements, or raise 404.

    Fixed shape: profile, current snapshots, timeline count, timeline
    page, actions, current predictions — six, whatever the volumes, the
    contract the HTTP tests pin. The identity is matched EXACTLY after
    trimming (the same normalization the writers apply). The timeline is
    the recent window of the full history ordered ``(data_origin,
    score_at DESC)`` with the ``id`` tie-break; ``timeline_total`` is the
    complete-history size, whose pagination contract is
    ``GET /predictions?customer_id_ext=...`` (issues #10 and #24). Actions
    take one bounded statement without a count: the total lives in
    ``GET /actions?customer_id_ext=...`` (issue #19), and an empty list is
    the honest "no actions yet". ``timeline_limit``/``actions_limit`` are
    caller-validated plain ints (the route bounds them); no Settings are
    introduced by this module.

    A timeline row whose stored factors JSONB fails the stable
    explanation contract (ADR-0018) raises the validation error as-is —
    the rows are only written by the prediction services, so a corrupt
    payload is a fail-closed 500, never a silent drop.
    """
    normalized = customer_id_ext.strip()
    customer: Customer | None = session.scalar(
        select(Customer).where(Customer.customer_id_ext == normalized)
    )
    if customer is None:
        raise CustomerNotFoundError(f"customer {customer_id_ext!r} was not found")
    # (2) Current service snapshots only (``valid_to IS NULL`` is the
    # partial index predicate): closed snapshots never come back here.
    snapshot_rows = session.scalars(
        select(CustomerService)
        .where(
            CustomerService.customer_id == customer.id,
            CustomerService.valid_to.is_(None),
        )
        .order_by(
            CustomerService.data_origin.asc(),
            CustomerService.valid_from.desc(),
            CustomerService.id,
        )
    ).all()
    # (3+4) Timeline page plus complete-history total via paginate (#40):
    # count over the unpaginated statement, page with the stable keys.
    timeline_rows, timeline_total = paginate(
        session,
        select(ChurnPrediction).where(ChurnPrediction.customer_id == customer.id),
        order_by=(ChurnPrediction.data_origin.asc(), ChurnPrediction.score_at.desc()),
        tiebreak=ChurnPrediction.id,
        params=PageParams(limit=timeline_limit, offset=0),
    )
    # (5) Recent actions only: one bounded statement, no count.
    action_rows = session.scalars(
        select(RetentionAction)
        .where(RetentionAction.customer_id == customer.id)
        .order_by(RetentionAction.created_at.desc(), RetentionAction.id)
        .limit(actions_limit)
    ).all()
    # (6) The customer's current predictions, one per origin (ADR-0015).
    current_rows = session.scalars(
        select(ChurnPrediction)
        .where(ChurnPrediction.customer_id == customer.id, ChurnPrediction.is_current)
        .order_by(ChurnPrediction.data_origin)
    ).all()
    timeline: list[CustomerTimelineEntry] = []
    for row in timeline_rows:
        summary = summary_from_row(row, customer.customer_id_ext)
        timeline.append(
            CustomerTimelineEntry(
                **summary.model_dump(),
                factors=LocalExplanation.model_validate(row.factors),
                outcome_window_start=row.outcome_window_start,
                outcome_window_end=row.outcome_window_end,
            )
        )
    return CustomerDetail(
        customer_id_ext=customer.customer_id_ext,
        created_at=customer.created_at,
        services=[
            CustomerServiceSnapshot.model_validate(row, from_attributes=True)
            for row in snapshot_rows
        ],
        current_predictions=[
            summary_from_row(row, customer.customer_id_ext) for row in current_rows
        ],
        timeline=timeline,
        timeline_total=timeline_total,
        actions=[
            RetentionActionSummary.model_validate(row, from_attributes=True)
            for row in action_rows
        ],
    )
