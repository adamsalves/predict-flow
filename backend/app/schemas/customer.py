"""Customer read contracts (issue #24).

The list item and the 360 view reuse the prediction and action DTOs
verbatim (ADR-0015): currency is per (customer, origin), so
``current_predictions`` carries one entry per origin — never an implicit
merge of demo/replay/prospective state. The timeline is a bounded
RECENT window (``timeline_limit``) with ``timeline_total`` pointing at
the complete history contract ``GET /predictions?customer_id_ext=...``
(issue #10); the actions section points at
``GET /actions?customer_id_ext=...`` (issue #19) the same way.

The customer's internal id never appears in these contracts (owner
decision P4): customers are addressed by the unique
``customer_id_ext`` everywhere. Prediction internal ids ride with the
``PredictionSummary`` reuse exactly as ``GET /predictions`` serves
them, and the ``actions`` section reuses ``RetentionActionSummary``
verbatim (owner decision D9), which exposes the
action/prediction/customer internal ids that ``GET /actions`` already
serves; no separate action DTO was introduced for the view.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.models.base import DataOrigin
from app.schemas.explanation import LocalExplanation
from app.schemas.prediction import PredictionSummary
from app.schemas.retention_action import RetentionActionSummary


class CustomerServiceSnapshot(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """One current service snapshot of a customer (issue #24, ADR-0015).

    Only the CURRENT row of each (customer, origin, service type)
    appears (``valid_to IS NULL``): the state that fed older predictions
    stays closed behind ``valid_to`` and is not served here. The shape
    mirrors the serving feature contract (ADR-0013): the 19 stored
    features as ``str``/``int``/``float`` (or ``None``) — the same value
    kinds ``_upsert_service_snapshot`` writes.
    """

    data_origin: DataOrigin
    valid_from: datetime
    attributes: dict[str, str | int | float | None]


class CustomerSummary(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """One listed customer: identity plus the current predictions.

    ``current_predictions`` holds one ``PredictionSummary`` per origin
    (ADR-0015): the demo carries at most one, but the contract never
    assumes it — a multi-origin customer lists every origin explicitly.
    A customer without any prediction lists an empty list (the common
    demo case), which is an item, not an omission.
    """

    customer_id_ext: str
    created_at: datetime
    current_predictions: list[PredictionSummary]


class CustomerTimelineEntry(PredictionSummary):  # type: ignore[explicit-any]  # see PredictRequest
    """One timeline entry: the shared prediction summary plus factors.

    ``factors`` is the stable explanation DTO (ADR-0018) rebuilt from the
    persisted JSONB. The outcome window distinguishes prospective
    labelling (window stamped by the server, issue #10) from
    ``historical_test``/``demo_backfill`` rows, which carry none.
    """

    factors: LocalExplanation
    outcome_window_start: datetime | None
    outcome_window_end: datetime | None


class CustomerDetail(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """The 360 view of one customer in a single request (issue #24).

    ``timeline`` is the recent, bounded window (the caller states the
    limit); ``timeline_total`` is the size of the complete history, which
    stays paginated by its own contract. ``actions`` is optional and
    bounded the same way. The ``OutcomeState`` inside every prediction
    keeps origin and maturity explicit (ADR-0006/ADR-0005), so
    simulated, replay and prospective labelling never blur.
    """

    customer_id_ext: str
    created_at: datetime
    services: list[CustomerServiceSnapshot]
    current_predictions: list[PredictionSummary]
    timeline: list[CustomerTimelineEntry]
    timeline_total: int
    actions: list[RetentionActionSummary]
