"""Read-side queries over the prediction history (issue #10, D7).

Listing is read-only: it runs on the request-scoped session from the
``get_session`` dependency (#40) and never writes, so it has no
transaction boundary of its own. The server-side defaults are the
reporting guarantees of ADR-0006: the caller states which origin to list
and the anonymous sandbox predictions (``customer_id NULL``, issue #9)
are never listed at all — the implicit identity filter stays active even
under explicit filters that would otherwise match.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.db.pagination import paginate
from app.models import ChurnPrediction, Customer, DataOrigin
from app.schemas.pagination import PageParams

# One page costs three fixed queries (count, page, identity lookup) —
# the identity map below replaces one lookup per row (the N+1 the list
# endpoint would inherit from the single-row projection).
IdentityMap = dict[uuid.UUID, str]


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
        stmt = stmt.where(ChurnPrediction.is_current.is_(is_current))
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
