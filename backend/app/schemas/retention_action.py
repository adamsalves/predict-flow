"""Retention decision and action contracts (issue #19, ADR-0011/0014).

Request DTOs mirror the database CHECKs of ``retention_actions`` so a
malformed decision fails validation before the database is reached — the
CHECKs stay as the final defense there (an IntegrityError that reaches
the bank is a bug, never a client answer). ``suggestion`` is a bundled
pair (source + suggested action type): a ``direct`` decision never cites
one, ``accepted``/``adjusted`` always do, and ``manual_review``/
``rejected`` may pair one freely — a nested model makes a one-legged
suggestion unrepresentable.

The PATCH schema distinguishes an omitted field (unchanged) from an
explicit ``null`` (clear, where clearing is legal) via
``model_fields_set``. ``status`` and ``decision`` are never clearable —
an explicit ``null`` on them is inert, never a transition.
``expected_version`` and ``updated_by`` carry the optimistic-concurrency
and audit context and never count as changes by themselves: a patch
without any mutable field is rejected.

Free text is bounded at 1000 characters, which only mitigates multi-byte
inflation — the caps alone do NOT bound the audit snapshot: four 1000
character fields of 4-byte characters plus the author already push the
``created`` event past the 16 KB ``payload_object_limit`` of the history
table. The service therefore measures the event payload in bytes before
any INSERT (a conservative jsonb estimate: dump bytes plus a JEntry per
node) and refuses an oversized snapshot with a deterministic domain
error; the CHECK stays as the final defense there (a violation that
reaches the bank is a bug). Authors are trimmed, non-empty and capped at
128 (issue #17 convention).

The read side adds the outcomes-observed-by-action report contracts: one
aggregation over executed actions joined to their prediction's origin,
partitioned into observed-outcome buckets, with the fixed caveat notes
that keep the numbers descriptive (ADR-0011) — never an effect measure.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.models.base import DataOrigin, JsonValue
from app.models.retention_action import (
    ActionDecision,
    ActionEventType,
    ActionStatus,
    ActionType,
)

# Authors are self-declared for now (auth is #17): trimmed, non-empty,
# bounded — the canonical value is what the audit trail stores and what
# the idempotency hash binds (same convention as the outcome contract).
_AUTHOR_MAX_LENGTH = 128

# Free text is bounded at 1000 characters: the caps mitigate multi-byte
# inflation per field but do NOT bound the audit snapshot by themselves
# (four 4-byte 1000-character fields already exceed the 16 KB limit) —
# the service measures the whole event payload in bytes before the
# INSERT, and the payload_object_limit CHECK stays the final defense.
_FREE_TEXT_MAX_LENGTH = 1000


def _trim(value: str | None) -> str | None:
    """Trim an optional text value; ``None`` passes through untouched."""
    if value is None:
        return None
    return value.strip()


# Optional text keeps its constraint on the string branch only: a bare
# ``Annotated[str | None, Field(min_length=1)]`` would try to measure the
# null itself. A PEP 695 alias makes ``FreeText | None`` read naturally
# and keeps the trim + bounds in one place.
type FreeText = Annotated[
    str,
    BeforeValidator(_trim),
    Field(min_length=1, max_length=_FREE_TEXT_MAX_LENGTH),
]
type AuthorName = Annotated[
    str,
    BeforeValidator(_trim),
    Field(min_length=1, max_length=_AUTHOR_MAX_LENGTH),
]


def _require_utc_offset(value: datetime | None) -> datetime | None:
    """Reject naive datetimes (issue #10 convention).

    A naive instant would be normalized from the process timezone and the
    canonical idempotency hash must stay stable across environments; the
    client declares the deadline with an explicit offset.
    """
    if value is not None and value.utcoffset() is None:
        raise ValueError("sla_due_at must carry an explicit UTC offset")
    return value


# Decisions that carry a live action with its lifecycle status: the
# decision_action_bundle CHECK pairs them with action_type and owner;
# rejected/manual_review decisions carry neither.
EXECUTABLE_DECISIONS: frozenset[ActionDecision] = frozenset(
    {ActionDecision.DIRECT, ActionDecision.ACCEPTED, ActionDecision.ADJUSTED}
)


class SuggestionRef(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """The bundled provenance pair of a suggestion (issue #19).

    Both members travel together or not at all: the pair-shaped
    ``suggestion_decision_bundle`` CHECK never sees a one-legged
    suggestion, because this model validates completeness before the
    database is reached.
    """

    model_config = ConfigDict(extra="forbid")

    source: Annotated[
        str,
        BeforeValidator(_trim),
        Field(min_length=1, max_length=_FREE_TEXT_MAX_LENGTH),
    ]
    suggested_action_type: ActionType


class RetentionActionCreateRequest(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """The body of one idempotent retention decision (issue #19).

    Mirrors the ``retention_actions`` CHECKs: executable decisions carry
    ``action_type`` + ``owner`` and are stored ``planned`` — creation
    never accepts a status, execution closes through the PATCH instead;
    ``rejected`` requires a reason; ``direct`` never cites a suggestion
    while ``accepted``/``adjusted`` always do; ``manual_review``/
    ``rejected`` may pair a suggestion but never an action.
    """

    model_config = ConfigDict(extra="forbid")

    prediction_id: uuid.UUID
    decision: ActionDecision
    decision_reason: FreeText | None = None
    suggestion: SuggestionRef | None = None
    action_type: ActionType | None = None
    owner: AuthorName | None = None
    sla_due_at: Annotated[
        datetime | None,
        AfterValidator(_require_utc_offset),
        Field(description="Deadline with an explicit UTC offset"),
    ] = None
    eligibility: FreeText | None = None
    estimated_cost: Annotated[Decimal | None, Field(ge=0)] = None
    notes: FreeText | None = None
    created_by: AuthorName

    @model_validator(mode="after")
    def _mirror_decision_bundles(self) -> RetentionActionCreateRequest:
        decision = self.decision
        executable = decision in EXECUTABLE_DECISIONS
        if decision is ActionDecision.DIRECT and self.suggestion is not None:
            raise ValueError("a direct decision never cites a suggestion")
        if executable:
            if self.action_type is None:
                raise ValueError("an executable decision requires an action_type")
            if self.owner is None:
                raise ValueError("an executable decision requires an owner")
            if decision is not ActionDecision.DIRECT and self.suggestion is None:
                raise ValueError("accepted/adjusted decisions must cite the suggestion")
        else:
            if self.action_type is not None:
                raise ValueError(f"a {decision.value} decision carries no action_type")
            if decision is ActionDecision.REJECTED and self.decision_reason is None:
                raise ValueError("a rejection requires a decision_reason")
        return self


class RetentionActionPatchRequest(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """The body of one idempotent action update (issue #19).

    ``expected_version`` and ``updated_by`` carry the optimistic
    concurrency and audit context and never count as changes: a patch
    without any mutable field is rejected here. Omitted fields keep the
    stored value; an explicit ``null`` clears it where clearing is legal.
    ``status``/``decision`` are never clearable — an explicit ``null`` on
    them is inert. ``cancelled``/``failed`` transitions require a
    ``status_reason`` (validated here because the target status is known
    from the request alone); ``status_reason`` without a status change is
    meaningless and rejected.
    """

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(
        ge=0,
        description="Action version the patch was built from (optimistic concurrency)",
    )
    updated_by: AuthorName
    status: ActionStatus | None = None
    status_reason: AuthorName | None = None
    decision: ActionDecision | None = None
    decision_reason: FreeText | None = None
    suggestion: SuggestionRef | None = None
    action_type: ActionType | None = None
    owner: AuthorName | None = None
    sla_due_at: Annotated[
        datetime | None,
        AfterValidator(_require_utc_offset),
        Field(description="Deadline with an explicit UTC offset"),
    ] = None
    eligibility: FreeText | None = None
    estimated_cost: Annotated[Decimal | None, Field(ge=0)] = None
    notes: FreeText | None = None

    @model_validator(mode="after")
    def _mirror_patch_rules(self) -> RetentionActionPatchRequest:
        sent = self.model_fields_set - {"expected_version", "updated_by"}
        if not sent:
            raise ValueError("a patch requires at least one mutable field")
        if (
            self.status is ActionStatus.CANCELLED or self.status is ActionStatus.FAILED
        ) and self.status_reason is None:
            raise ValueError(
                f"a {self.status.value} transition requires a status_reason"
            )
        if "status_reason" in sent and "status" not in sent:
            raise ValueError("status_reason only applies to a status change")
        if self.decision is ActionDecision.DIRECT and self.suggestion is not None:
            raise ValueError("a direct decision never cites a suggestion")
        return self


class ActionEventResponse(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """One append-only history event of an action (issue #19, ADR-0014 L19).

    ``payload`` is the audited snapshot the service wrote: the initial
    values for ``created``, the from/to pairs for ``updated`` and the
    status move plus reason for ``status_changed``.
    """

    model_config = ConfigDict(from_attributes=True)

    event_type: ActionEventType
    payload: dict[str, JsonValue]
    actor: str
    created_at: datetime


class RetentionActionSummary(BaseModel):  # type: ignore[explicit-any]  # inherited BaseModel.__init__(**data: Any); same justification as PredictRequest
    """The current state of one retention decision (issue #19)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    prediction_id: uuid.UUID
    customer_id: uuid.UUID
    action_type: ActionType | None
    status: ActionStatus | None
    decision: ActionDecision
    decision_reason: str | None
    suggestion_source: str | None
    suggested_action_type: ActionType | None
    owner: str | None
    sla_due_at: datetime | None
    eligibility: str | None
    estimated_cost: Decimal | None
    notes: str | None
    executed_at: datetime | None
    created_by: str
    updated_by: str
    version: int
    created_at: datetime
    updated_at: datetime


class RetentionActionDetail(RetentionActionSummary):  # type: ignore[explicit-any]  # see PredictRequest
    """The current state plus the append-only history, oldest first."""

    events: list[ActionEventResponse]


# ---------------------------------------------------------------------------
# Outcomes-observed-by-action report (issue #19, C4/C5) — the read side.
# ---------------------------------------------------------------------------

# The report name is interface wording aimed at the reader: the exact
# pt-BR label of issue #19, the confirmed exception to the code-language
# rule (same status as UI labels). Every other text of the report is
# English API documentation.
REPORT_NAME = "outcomes observados por ação"

# C4: the response must inform what the counts select — which actions
# enter the buckets and which context is reported alongside. English is
# the language of the API documentation (the report name above is the
# fixed pt-BR label); ADR-0011 keeps the numbers descriptive.
OUTCOMES_SELECTION_NOTE = (
    "Rows count retention actions with status 'done' joined to their "
    "prediction's data origin, bucketed per action type. The selection "
    "context (actions_by_status / actions_by_decision) covers the whole "
    "origin-filtered population: rejected and manual_review decisions "
    "carry no action and appear only in actions_by_decision."
)

# Maturity is a WRITE-side guarantee: the
# ck_churn_predictions_prospective_negative_maturity CHECK only accepts a
# prospective negative once COALESCE(outcome_updated_at,
# outcome_recorded_at) has passed outcome_window_end. This report keeps
# no date criterion of its own — it reads the settled outcome the write
# side accepted (ADR-0005/0011).
OUTCOMES_MATURITY_NOTE = (
    "A prospective 'did not churn' outcome is only written after the "
    "outcome window has fully matured (database CHECK), so not_churned "
    "never counts an observation whose window is still open; executed "
    "actions without a recorded outcome — including open windows — are "
    "reported as without_outcome."
)

# Qualitative uncertainty only (D11): no confidence interval is computed
# at this stage — the populations are small and censored windows are
# common, so the numbers stay an operational overview.
OUTCOMES_UNCERTAINTY_NOTE = (
    "Counts are raw and small-sample: no confidence interval, trend or "
    "significance is computed, and censored windows are common — read "
    "them as an operational overview, not as a measured rate."
)

# C5 / ADR-0011 ("outcomes observados por ação" is not an efficacy
# evaluation): treated and untreated customers are not comparable, so
# the numbers are descriptive — never an effect or ROI. This note
# travels in EVERY response so the boundary reaches every consumer of
# the report.
OUTCOMES_NON_CAUSAL_NOTE = (
    "Observed outcomes by action describe what happened, not what the "
    "action caused (ADR-0011): treated and untreated customers are not "
    "comparable — they differ in risk, eligibility and selection — so "
    "these numbers never measure effect, efficacy or ROI. Incremental "
    "retention requires a controlled comparison design, preferably "
    "randomized."
)


class RetentionActionOutcomesNotes(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """The standing caveats of the report (issue #19, C4/C5).

    Four fixed notes travel with every response — what the counts
    select, the write-side maturity guarantee of a prospective negative,
    the qualitative uncertainty of the numbers and the non-causal
    boundary (ADR-0011): the report informs its own limits.
    """

    model_config = ConfigDict(extra="forbid")

    selection_note: str = OUTCOMES_SELECTION_NOTE
    maturity_note: str = OUTCOMES_MATURITY_NOTE
    uncertainty_note: str = OUTCOMES_UNCERTAINTY_NOTE
    non_causal_note: str = OUTCOMES_NON_CAUSAL_NOTE


class RetentionActionOutcomesRow(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """One action type's observed outcome buckets (issue #19, C4).

    The buckets partition the executed actions: ``churned``/
    ``not_churned`` read the recorded outcome, ``censored`` marks the
    formal absence marker (censoring implies no outcome, the
    ``censored_without_outcome`` CHECK) and ``without_outcome`` is the
    not-yet-observed rest. Their sum is always ``done_actions`` —
    outcome eligibility is the partition, never an exclusion.
    """

    model_config = ConfigDict(extra="forbid")

    action_type: ActionType
    done_actions: int
    churned: int
    not_churned: int
    censored: int
    without_outcome: int


class RetentionActionOutcomesReport(BaseModel):  # type: ignore[explicit-any]  # see PredictRequest
    """The outcomes-observed-by-action report (issue #19, C4/C5).

    ``rows`` carries one row per action type executed in the requested
    origin — an empty list when the population is empty (a 200 report
    with zeros, never an error). ``actions_by_status`` and
    ``actions_by_decision`` report the whole filtered population as
    selection context, not only executed actions. ``report_name`` is the
    fixed pt-BR label of the issue: the one interface string of this
    response; the notes carry the standing caveats (ADR-0011).
    """

    model_config = ConfigDict(extra="forbid")

    report_name: str = REPORT_NAME
    data_origin: DataOrigin
    rows: list[RetentionActionOutcomesRow]
    actions_by_status: dict[ActionStatus, int]
    actions_by_decision: dict[ActionDecision, int]
    notes: RetentionActionOutcomesNotes
