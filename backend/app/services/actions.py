"""Retention decision and action service (issue #19, ADR-0011/0014/0015).

One service owns the write side of ``retention_actions``: creating the
decision recorded against a prediction and updating it with optimistic
concurrency. Every mutation is bound to a client idempotency key
(ADR-0014): an equivalent retry replays the registry row and answers the
action's CURRENT stored state — never a snapshot of what the first call
returned — while a different payload behind the same key conflicts. The
canonical hash carries the operation and its target (the prediction id
for creates, the action id for updates), so a retry against another
target is always a conflict, never a foreign answer.

The lifecycle is enforced before the database, mirroring the schema
CHECKs (the bank stays the final arbiter — a CHECK violation that
reaches it is a bug): executable decisions carry ``action_type`` and
``owner`` and start ``planned``; ``rejected`` and ``manual_review``
decisions carry neither. Updates run a single bulk UPDATE conditioned on
``version`` that carries field changes, status transitions and decision
transitions together — never two statements. ``updated_at`` is set
explicitly in that statement to pin the service clock: the ORM applies
its client-side ``onupdate`` to a bulk UPDATE executed through the
session, but with the DB clock, while the service stamps the same
deterministic ``_now()`` instant as ``executed_at`` (testable by
patching). Terminal statuses (``done``/``cancelled``/``failed``) and a
``rejected`` decision freeze the execution and decision fields while
notes stay editable; a decision is immutable except from
``manual_review``. Every accepted mutation appends exactly one event to
the history in the same transaction.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.db.constraints import violated_constraint
from app.db.pagination import paginate
from app.models import (
    ActionDecision,
    ActionEventType,
    ActionIdempotencyOperation,
    ActionStatus,
    ActionType,
    ChurnPrediction,
    Customer,
    DataOrigin,
    JsonValue,
    RetentionAction,
    RetentionActionEvent,
    RetentionActionIdempotency,
)
from app.models.retention_action import _MAX_PAYLOAD_BYTES
from app.schemas.pagination import PageParams
from app.schemas.retention_action import (
    EXECUTABLE_DECISIONS,
    ActionEventResponse,
    RetentionActionCreateRequest,
    RetentionActionDetail,
    RetentionActionOutcomesNotes,
    RetentionActionOutcomesReport,
    RetentionActionOutcomesRow,
    RetentionActionPatchRequest,
    RetentionActionSummary,
    SuggestionRef,
)
from app.services.errors import (
    ActionNotEditableError,
    ActionNotFoundError,
    ActionPayloadTooLargeError,
    ConcurrencyConflictError,
    DomainError,
    IdempotencyConflictError,
    PredictionNotActionableError,
    PredictionNotFoundError,
)

# Explicit unique constraint arbitrating the concurrent first write of
# the registry row (ADR-0014); the partial index that keeps the worklist
# from queueing the same churn case twice.
_KEY_UNIQUE = "uq_retention_action_idempotency_key"
_OPEN_UNIQUE = "uq_retention_actions_open"

# Versioned canonical form (same rule as the outcome service, issue #10):
# changing the hash shape — fields, encoding, normalization — requires
# bumping this version, otherwise retries already in flight across the
# change would spuriously conflict.
CANONICAL_HASH_VERSION = 1

# Statuses that close the lifecycle: no new transition, and the execution
# and decision fields freeze (notes stay editable).
_TERMINAL_STATUSES: frozenset[ActionStatus] = frozenset(
    {ActionStatus.DONE, ActionStatus.CANCELLED, ActionStatus.FAILED}
)

# The value domain of one stored/requested scalar field: everything the
# event serializer and the update planner move around.
type _StoredValue = (
    str | datetime | Decimal | ActionStatus | ActionType | ActionDecision | None
)


def _now() -> datetime:
    """The clock the service stamps with; patched by tests for exactness."""
    return datetime.now(UTC)


def _conflict(key: str) -> IdempotencyConflictError:
    return IdempotencyConflictError(
        f"idempotency key {key!r} was already used with a different payload"
    )


def _require_key(idempotency_key: str) -> str:
    key = idempotency_key.strip()
    if not key:
        raise ValueError("idempotency_key must not be empty")
    return key


def _translate_integrity(exc: IntegrityError, key: str) -> DomainError | None:
    """Map the two arbitrating uniques into domain conflicts (ADR-0014).

    Only these two names translate — every other violation (CHECKs,
    FKs) is a bug of the caller or the service, never a client answer,
    and re-raises raw.
    """
    name = violated_constraint(exc)
    if name == _OPEN_UNIQUE:
        return ConcurrencyConflictError(
            "this prediction already has an open (planned) action"
        )
    if name == _KEY_UNIQUE:
        return _conflict(key)
    return None


def _json_value(value: _StoredValue) -> JsonValue:
    """One scalar field value in the canonical/event JSON form.

    Enums render as their stored string values, datetimes normalize to
    UTC ISO (the same rule the canonical hash uses) and decimals render
    quantized to the stored cents.
    """
    if value is None:
        return None
    if isinstance(value, (ActionStatus, ActionType, ActionDecision)):
        return value.value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        # Same zero normalization as the hash material: the event payload
        # and the canonical form must render one value, not two shapes.
        return str(value.quantize(Decimal("0.01")) + Decimal("0"))
    return value


def _suggestion_state(source: str | None, suggested: ActionType | None) -> JsonValue:
    """The two suggestion columns as one JSON pair (or ``null``)."""
    if source is None and suggested is None:
        return None
    return {"source": source, "suggested_action_type": _json_value(suggested)}


def _suggestion_material(
    suggestion: SuggestionRef | None,
) -> dict[str, JsonValue] | None:
    if suggestion is None:
        return None
    return {
        "source": suggestion.source,
        "suggested_action_type": suggestion.suggested_action_type.value,
    }


def _datetime_material(value: datetime | None) -> JsonValue:
    return None if value is None else value.astimezone(UTC).isoformat()


def _decimal_material(value: Decimal | None) -> JsonValue:
    # Adding a signed zero normalizes -0.00 to 0.00 (same exponent kept,
    # any non-zero value untouched), so equivalent amounts render one
    # canonical string.
    return (
        None if value is None else str(value.quantize(Decimal("0.01")) + Decimal("0"))
    )


def _payload_nodes(payload: JsonValue) -> int:
    """Every node the jsonb layout charges a JEntry for (keys included)."""
    if isinstance(payload, dict):
        return len(payload) + sum(_payload_nodes(value) for value in payload.values())
    if isinstance(payload, list):
        return len(payload) + sum(_payload_nodes(item) for item in payload)
    return 1


def _estimate_payload_bytes(payload: dict[str, JsonValue]) -> int:
    """A conservative estimate of the payload's stored jsonb size, in bytes.

    ``pg_column_size`` (the metric the 16 KB ``payload_object_limit`` CHECK
    measures) charges every node — key, scalar or container — a JEntry of
    up to 8 bytes (a 4-byte header carrying offset and length, plus up to
    4 bytes of alignment) on top of the encoded data, plus the object
    header and its own alignment. The UTF-8 length of the canonical dump
    covers the data: with ``ensure_ascii=False`` a non-ASCII character
    costs the same UTF-8 bytes in both forms, and escapes only inflate
    the text, never the jsonb — so ``len(dump) + 8 * nodes + 16`` upper-
    bounds the stored size. A bare dump length is NOT conservative (a
    payload of many small pairs costs jsonb more than its text), which is
    exactly the term this estimate adds.
    """
    dump = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return len(dump) + 8 * _payload_nodes(payload) + 16


def _require_event_payload_fits(payload: dict[str, JsonValue]) -> None:
    """Refuse an oversized audit snapshot deterministically (issue #19).

    The history is append-only, so the 16 KB ``payload_object_limit``
    CHECK can never be corrected after the fact: an estimate at or over
    the CHECK's bound raises the domain error before any INSERT, and a
    CHECK violation that still reaches the bank stays a bug (raw 500).
    """
    if _estimate_payload_bytes(payload) > _MAX_PAYLOAD_BYTES:
        raise ActionPayloadTooLargeError(
            "this change would write an audit snapshot over the payload limit"
        )


def canonical_create_hash(request: RetentionActionCreateRequest) -> str:
    """SHA-256 of the canonical create payload bound to the key (ADR-0014).

    The operation is (key, prediction, payload): the prediction id is part
    of the material. Omitted and explicit-null fields produce the same
    material on purpose — creation stores them identically, so an
    equivalent retry must hash identically. Canonicalization is
    deterministic (sorted keys, compact separators, datetimes in UTC ISO,
    decimals quantized to the stored cents), so any semantic difference —
    the target prediction, one field value, the author — does not.
    """
    payload: dict[str, JsonValue] = {
        "action_type": _json_value(request.action_type),
        "created_by": request.created_by,
        "decision": request.decision.value,
        "decision_reason": request.decision_reason,
        "estimated_cost": _decimal_material(request.estimated_cost),
        "eligibility": request.eligibility,
        "hash_version": CANONICAL_HASH_VERSION,
        "notes": request.notes,
        "operation": "create",
        "owner": request.owner,
        "prediction_id": str(request.prediction_id),
        "sla_due_at": _datetime_material(request.sla_due_at),
        "suggestion": _suggestion_material(request.suggestion),
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def canonical_update_hash(
    action_id: uuid.UUID,
    request: RetentionActionPatchRequest,
) -> str:
    """SHA-256 of the canonical update payload bound to the key (ADR-0014).

    The operation is (key, action, payload): the action id comes from the
    URL and takes part in the material, as do ``expected_version`` and
    ``updated_by``. Only the fields the client actually sent take part —
    omitted and explicit-null change different things (keep vs clear), so
    they must never hash identically.
    """
    sent = request.model_fields_set
    fields: dict[str, JsonValue] = {}
    if "decision" in sent:
        fields["decision"] = request.decision.value if request.decision else None
    if "status" in sent:
        fields["status"] = request.status.value if request.status else None
    if "status_reason" in sent:
        fields["status_reason"] = request.status_reason
    if "decision_reason" in sent:
        fields["decision_reason"] = request.decision_reason
    if "suggestion" in sent:
        fields["suggestion"] = _suggestion_material(request.suggestion)
    if "action_type" in sent:
        fields["action_type"] = _json_value(request.action_type)
    if "owner" in sent:
        fields["owner"] = request.owner
    if "sla_due_at" in sent:
        fields["sla_due_at"] = _datetime_material(request.sla_due_at)
    if "eligibility" in sent:
        fields["eligibility"] = request.eligibility
    if "estimated_cost" in sent:
        fields["estimated_cost"] = _decimal_material(request.estimated_cost)
    if "notes" in sent:
        fields["notes"] = request.notes
    payload: dict[str, JsonValue] = {
        "action_id": str(action_id),
        "changes": fields,
        "expected_version": request.expected_version,
        "hash_version": CANONICAL_HASH_VERSION,
        "operation": "update",
        "updated_by": request.updated_by,
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_events(session: Session, action_id: uuid.UUID) -> list[ActionEventResponse]:
    """The action's history, oldest first (the audit reads forward)."""
    rows = session.scalars(
        select(RetentionActionEvent)
        .where(RetentionActionEvent.action_id == action_id)
        .order_by(RetentionActionEvent.created_at.asc(), RetentionActionEvent.id.asc())
    ).all()
    return [
        ActionEventResponse.model_validate(row, from_attributes=True) for row in rows
    ]


def _to_summary(action: RetentionAction) -> RetentionActionSummary:
    return RetentionActionSummary.model_validate(action, from_attributes=True)


def _to_detail(
    action: RetentionAction,
    events: list[ActionEventResponse],
) -> RetentionActionDetail:
    return RetentionActionDetail(**_to_summary(action).model_dump(), events=events)


def _current_detail(session: Session, action_id: uuid.UUID) -> RetentionActionDetail:
    """Re-read the stored action authoritatively plus its history.

    A bulk UPDATE does not refresh the identity map (the explicit
    RETURNING clause carries only the id), so every answer — including a
    replay, which must reflect the current state, never a snapshot —
    re-reads with ``populate_existing``.
    """
    action = session.scalar(
        select(RetentionAction)
        .where(RetentionAction.id == action_id)
        .execution_options(populate_existing=True)
    )
    if action is None:  # pragma: no cover - the FK guarantees the row exists
        raise ActionNotFoundError(f"retention action {action_id} was not found")
    return _to_detail(action, _load_events(session, action_id))


def create_action(
    session: Session,
    request: RetentionActionCreateRequest,
    *,
    idempotency_key: str,
) -> tuple[RetentionActionDetail, bool]:
    """Record a retention decision against a prediction; returns (detail, replay).

    ``replay`` distinguishes the call that performed the work (``False``)
    from a retry answered with the stored result (``True``). The decision's
    customer is denormalized from the prediction row itself — an anonymous
    sandbox prediction (``customer_id NULL``) is never actionable, and an
    unknown prediction is a 404, both before anything is written.
    Executable decisions start ``planned`` (creation never accepts a
    status); ``rejected``/``manual_review`` decisions store no action at
    all, mirroring the ``decision_action_bundle`` CHECK.

    The action row, its ``created`` event and the idempotency registry row
    are written in one transaction: the open-action partial unique index
    (one planned action per prediction) and the registry key unique are
    the final arbiters of races — the loser conflicts, never duplicates
    (ADR-0014). A CHECK violation that reaches the bank re-raises raw.
    """
    key = _require_key(idempotency_key)
    payload_hash = canonical_create_hash(request)
    existing = session.scalar(
        select(RetentionActionIdempotency).where(
            RetentionActionIdempotency.idempotency_key == key
        )
    )
    if existing is not None:
        if existing.payload_sha256 != payload_hash:
            raise _conflict(key)
        # Replay: the answer is the action's current stored state — a
        # retry that arrives after later edits reflects them (ADR-0014).
        return _current_detail(session, existing.action_id), True

    prediction = session.scalar(
        select(ChurnPrediction).where(ChurnPrediction.id == request.prediction_id)
    )
    if prediction is None:
        raise PredictionNotFoundError(
            f"prediction {request.prediction_id} was not found"
        )
    customer_id = prediction.customer_id
    if customer_id is None:
        raise PredictionNotActionableError(
            "an anonymous sandbox prediction cannot receive retention actions"
        )

    executable = request.decision in EXECUTABLE_DECISIONS
    action = RetentionAction(
        prediction_id=request.prediction_id,
        customer_id=customer_id,
        decision=request.decision,
        action_type=request.action_type if executable else None,
        status=ActionStatus.PLANNED if executable else None,
        decision_reason=request.decision_reason,
        suggestion_source=request.suggestion.source if request.suggestion else None,
        suggested_action_type=(
            request.suggestion.suggested_action_type if request.suggestion else None
        ),
        owner=request.owner,
        sla_due_at=request.sla_due_at,
        eligibility=request.eligibility,
        estimated_cost=request.estimated_cost,
        notes=request.notes,
        created_by=request.created_by,
        updated_by=request.created_by,
        version=0,
    )
    session.add(action)
    try:
        # Flush first: the id feeds the event and the registry row, and
        # the open-action race loses here, not at commit.
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        conflict = _translate_integrity(exc, key)
        if conflict is None:
            raise
        raise conflict from exc

    initial = _initial_payload(request, executable)
    _require_event_payload_fits(initial)
    event = RetentionActionEvent(
        action_id=action.id,
        event_type=ActionEventType.CREATED,
        payload=initial,
        actor=request.created_by,
    )
    record = RetentionActionIdempotency(
        idempotency_key=key,
        action_id=action.id,
        operation=ActionIdempotencyOperation.CREATE,
        payload_sha256=payload_hash,
    )
    session.add_all([event, record])
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        conflict = _translate_integrity(exc, key)
        if conflict is None:
            raise
        raise conflict from exc
    return _current_detail(session, action.id), False


def _initial_payload(
    request: RetentionActionCreateRequest,
    executable: bool,
) -> dict[str, JsonValue]:
    """The ``created`` event snapshot: the decision's initial values."""
    return {
        "action_type": _json_value(request.action_type),
        "decision": request.decision.value,
        "decision_reason": _json_value(request.decision_reason),
        "eligibility": _json_value(request.eligibility),
        "estimated_cost": _decimal_material(request.estimated_cost),
        "notes": _json_value(request.notes),
        "owner": _json_value(request.owner),
        "sla_due_at": _datetime_material(request.sla_due_at),
        "status": ActionStatus.PLANNED.value if executable else None,
        "suggestion": _suggestion_state(
            request.suggestion.source if request.suggestion else None,
            request.suggestion.suggested_action_type if request.suggestion else None,
        ),
    }


class _UpdatePlan(NamedTuple):
    """Column assignments and audit data of one effective action update."""

    values: dict[str, object]
    event_type: ActionEventType
    event_payload: dict[str, JsonValue]


def _plan_update(
    action: RetentionAction,
    request: RetentionActionPatchRequest,
) -> _UpdatePlan | None:
    """Build the single UPDATE of one effective patch; ``None`` when no-op.

    Every guard raises ``ActionNotEditableError`` — the request as sent
    cannot be applied to this action. Guards validate against the stored
    row; a writer built on a state that has since moved on is rejected by
    the UPDATE's ``WHERE ... version = expected`` (zero rows → conflict),
    never by these guards. A patch that changes nothing is a no-op: no
    version bump, no event — the idempotency key still registers, so its
    retry replays instead of re-deciding against drifted state.

    ``updated_at`` must be set explicitly in the statement to pin the
    service clock: the ORM applies its client-side ``onupdate`` to a bulk
    UPDATE executed through the session (measured), but with the DB clock
    — the explicit value keeps ``updated_at`` on the same deterministic
    ``_now()`` instant the event timestamps use (model docstring).
    """
    sent = request.model_fields_set
    # A decision is terminal in two ways: a closed lifecycle status, and a
    # rejection — both freeze the execution and decision fields (review
    # decision I2). Notes are planned separately and never freeze; a
    # manual_review decision transitioning to rejected in the same patch
    # is judged by the STORED state, so the transition still lands.
    terminal = (
        action.status in _TERMINAL_STATUSES
        or action.decision is ActionDecision.REJECTED
    )
    values: dict[str, object] = {}
    changes: dict[str, JsonValue] = {}
    status_transition: ActionStatus | None = None
    decision_transition: ActionDecision | None = None

    def plan_frozen(field: str, old: _StoredValue, new: _StoredValue) -> None:
        """Record one scalar field change unless it is no change.

        On a terminal action every execution and decision field is frozen
        (notes are planned separately and never freeze).
        """
        if field not in sent or new == old:
            return
        if terminal:
            raise ActionNotEditableError(
                f"{field} is frozen on a terminal action or a rejected decision"
            )
        values[field] = new
        changes[field] = {"from": _json_value(old), "to": _json_value(new)}

    # An explicit status change is a transition: planned → done|cancelled|
    # failed. A terminal action accepts no new transition; a decision
    # without an action (status NULL) has no status to transition at all.
    if (
        "status" in sent
        and request.status is not None
        and request.status != action.status
    ):
        if terminal:
            raise ActionNotEditableError(
                "a terminal action does not accept a new status"
            )
        if action.status is None:
            raise ActionNotEditableError("this decision carries no action status")
        status_transition = request.status

    # The decision is immutable except from manual_review (issue #19):
    # executable and rejected decisions never transition again.
    if (
        "decision" in sent
        and request.decision is not None
        and request.decision != action.decision
    ):
        if action.decision is not ActionDecision.MANUAL_REVIEW:
            raise ActionNotEditableError(
                "decision is immutable except from manual_review"
            )
        decision_transition = request.decision

    plan_frozen("decision_reason", action.decision_reason, request.decision_reason)
    plan_frozen("eligibility", action.eligibility, request.eligibility)
    plan_frozen("sla_due_at", action.sla_due_at, request.sla_due_at)
    plan_frozen("estimated_cost", action.estimated_cost, request.estimated_cost)
    plan_frozen("owner", action.owner, request.owner)
    plan_frozen("action_type", action.action_type, request.action_type)

    # The suggestion travels as one DTO field over two columns.
    if "suggestion" in sent:
        new_source = (
            request.suggestion.source if request.suggestion is not None else None
        )
        new_type = (
            request.suggestion.suggested_action_type
            if request.suggestion is not None
            else None
        )
        if (new_source, new_type) != (
            action.suggestion_source,
            action.suggested_action_type,
        ):
            if terminal:
                raise ActionNotEditableError(
                    "suggestion is frozen on a terminal action or a rejected decision"
                )
            values["suggestion_source"] = new_source
            values["suggested_action_type"] = new_type
            changes["suggestion"] = {
                "from": _suggestion_state(
                    action.suggestion_source, action.suggested_action_type
                ),
                "to": _suggestion_state(new_source, new_type),
            }

    # Notes stay editable in any state — the one field a terminal action
    # still accepts (bumps the version and appends an updated event).
    if "notes" in sent and request.notes != action.notes:
        values["notes"] = request.notes
        changes["notes"] = {
            "from": _json_value(action.notes),
            "to": _json_value(request.notes),
        }

    # A decision transition records itself; an executable target implies
    # the lifecycle the bundle CHECK requires — NULL → planned rides the
    # same UPDATE (one statement, one updated event).
    if decision_transition is not None:
        values["decision"] = decision_transition
        changes["decision"] = {
            "from": _json_value(action.decision),
            "to": _json_value(decision_transition),
        }
        if decision_transition in EXECUTABLE_DECISIONS:
            values["status"] = ActionStatus.PLANNED
            changes["status"] = {
                "from": _json_value(action.status),
                "to": _json_value(ActionStatus.PLANNED),
            }

    if status_transition is not None:
        values["status"] = status_transition
        changes["status"] = {
            "from": _json_value(action.status),
            "to": _json_value(status_transition),
        }
        if status_transition is ActionStatus.DONE:
            values["executed_at"] = _now()

    # Final-state guards: the bundle shape the request plus the stored
    # state would produce. The DTO cannot see the stored state, so these
    # mirror the CHECKs where the two sources meet — a transition to an
    # executable decision must arrive with the action_type/owner it needs
    # (the stored manual_review row has none), ``direct`` must not end
    # with a suggestion, ``accepted``/``adjusted`` must end with one, and
    # a rejection must end with its reason.
    final_decision = (
        decision_transition if decision_transition is not None else action.decision
    )
    final_action_type = (
        request.action_type if "action_type" in sent else action.action_type
    )
    final_owner = request.owner if "owner" in sent else action.owner
    final_reason = (
        request.decision_reason if "decision_reason" in sent else action.decision_reason
    )
    if "suggestion" in sent:
        # An explicit null clears the pair; anything else is the pair sent.
        final_source = (
            request.suggestion.source if request.suggestion is not None else None
        )
        final_suggested = (
            request.suggestion.suggested_action_type
            if request.suggestion is not None
            else None
        )
    else:
        final_source = action.suggestion_source
        final_suggested = action.suggested_action_type
    if final_decision in EXECUTABLE_DECISIONS and final_action_type is None:
        raise ActionNotEditableError("an executable decision requires an action_type")
    if final_action_type is not None and final_decision not in EXECUTABLE_DECISIONS:
        raise ActionNotEditableError(
            f"a {final_decision.value} decision carries no action_type"
        )
    if final_action_type is not None and (
        final_owner is None or not final_owner.strip()
    ):
        raise ActionNotEditableError("an action requires an owner")
    if final_decision in (ActionDecision.ACCEPTED, ActionDecision.ADJUSTED) and (
        final_source is None or final_suggested is None
    ):
        raise ActionNotEditableError(
            "accepted/adjusted decisions must cite the suggestion"
        )
    if final_decision is ActionDecision.DIRECT and (
        final_source is not None or final_suggested is not None
    ):
        raise ActionNotEditableError("a direct decision never cites a suggestion")
    if final_decision is ActionDecision.REJECTED and (
        final_reason is None or not final_reason.strip()
    ):
        raise ActionNotEditableError("a rejection requires a decision_reason")

    if not changes:
        return None

    reason = request.status_reason if "status_reason" in sent else None
    if status_transition is not None:
        event_type = ActionEventType.STATUS_CHANGED
        event_payload: dict[str, JsonValue] = {"status": changes["status"]}
        others: dict[str, JsonValue] = {}
        for name, pair in changes.items():
            if name != "status":
                others[name] = pair
        if others:
            event_payload["changes"] = others
    else:
        event_type = ActionEventType.UPDATED
        event_payload = {"changes": changes}
    if reason is not None:
        event_payload["reason"] = reason
    _require_event_payload_fits(event_payload)
    return _UpdatePlan(
        values=values,
        event_type=event_type,
        event_payload=event_payload,
    )


def update_action(
    session: Session,
    action_id: uuid.UUID,
    request: RetentionActionPatchRequest,
    *,
    idempotency_key: str,
) -> tuple[RetentionActionDetail, bool]:
    """Update one action idempotently with optimistic concurrency.

    The whole mutation — field changes, the status transition (``done``
    stamps ``executed_at``; ``cancelled``/``failed`` carry the client's
    ``status_reason`` into the event), a decision transition out of
    ``manual_review`` (which implies ``planned`` for an executable target)
    and the version bump — runs in ONE bulk UPDATE conditioned on
    ``expected_version``; zero rows mean a stale writer or a vanished
    action, resolved by re-reading after the rollback (ADR-0014). The
    event and the registry row land in the same transaction, and the
    answer re-reads the stored state authoritatively.

    A registry hit with the same hash is a replay: the current state is
    answered without re-executing anything. A no-op patch (every sent
    field equals the stored value) still registers its key but bumps
    nothing and writes no event — and still verifies ``expected_version``,
    because the optimistic guard applies to the state the client built
    the request from, change or not.

    The session is the unit of work — the guards read the identity map of
    the session that called this service, and HTTP hands one
    request-scoped session per call (the same rule as the outcome
    writer).
    """
    key = _require_key(idempotency_key)
    payload_hash = canonical_update_hash(action_id, request)
    existing = session.scalar(
        select(RetentionActionIdempotency).where(
            RetentionActionIdempotency.idempotency_key == key
        )
    )
    if existing is not None:
        if existing.payload_sha256 != payload_hash:
            raise _conflict(key)
        return _current_detail(session, existing.action_id), True

    action = session.scalar(
        select(RetentionAction).where(RetentionAction.id == action_id)
    )
    if action is None:
        raise ActionNotFoundError(f"retention action {action_id} was not found")

    plan = _plan_update(action, request)
    if plan is None:
        # No effective mutation: the optimistic guard still applies.
        if action.version != request.expected_version:
            raise ConcurrencyConflictError(
                f"retention action {action_id} was changed concurrently;"
                f" expected version {request.expected_version}"
            )
        record = RetentionActionIdempotency(
            idempotency_key=key,
            action_id=action_id,
            operation=ActionIdempotencyOperation.UPDATE,
            payload_sha256=payload_hash,
        )
        session.add(record)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            conflict = _translate_integrity(exc, key)
            if conflict is None:
                raise
            raise conflict from exc
        return _current_detail(session, action_id), False

    values = dict(plan.values)
    values["version"] = RetentionAction.version + 1
    values["updated_at"] = _now()
    values["updated_by"] = request.updated_by
    statement = (
        update(RetentionAction)
        .where(
            RetentionAction.id == action_id,
            RetentionAction.version == request.expected_version,
        )
        .values(values)
        .returning(RetentionAction.id)
    )
    try:
        updated_id = session.execute(statement).scalar_one_or_none()
    except IntegrityError as exc:
        session.rollback()
        conflict = _translate_integrity(exc, key)
        if conflict is None:
            raise
        raise conflict from exc
    if updated_id is None:
        session.rollback()
        exists = session.scalar(
            select(RetentionAction.id).where(RetentionAction.id == action_id)
        )
        if exists is None:
            raise ActionNotFoundError(f"retention action {action_id} was not found")
        raise ConcurrencyConflictError(
            f"retention action {action_id} was changed concurrently;"
            f" expected version {request.expected_version}"
        )

    event = RetentionActionEvent(
        action_id=action_id,
        event_type=plan.event_type,
        payload=plan.event_payload,
        actor=request.updated_by,
    )
    record = RetentionActionIdempotency(
        idempotency_key=key,
        action_id=action_id,
        operation=ActionIdempotencyOperation.UPDATE,
        payload_sha256=payload_hash,
    )
    session.add_all([event, record])
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        conflict = _translate_integrity(exc, key)
        if conflict is None:
            raise
        raise conflict from exc
    return _current_detail(session, action_id), False


def get_action(session: Session, action_id: uuid.UUID) -> RetentionActionDetail:
    """One action's current state plus its history, oldest first (issue #19)."""
    action = session.scalar(
        select(RetentionAction)
        .where(RetentionAction.id == action_id)
        .execution_options(populate_existing=True)
    )
    if action is None:
        raise ActionNotFoundError(f"retention action {action_id} was not found")
    return _to_detail(action, _load_events(session, action_id))


def list_actions(
    session: Session,
    *,
    params: PageParams,
    status: ActionStatus | None = None,
    action_type: ActionType | None = None,
    decision: ActionDecision | None = None,
    prediction_id: uuid.UUID | None = None,
    customer_id_ext: str | None = None,
    data_origin: DataOrigin | None = None,
) -> tuple[list[RetentionActionSummary], int]:
    """One deterministic page of retention actions plus the total.

    Ordering is ``created_at DESC`` with the ``id`` tie-break applied by
    ``paginate`` (#40), exactly the composite index the schema carries.
    ``data_origin`` filters through the N:1 join to the prediction — one
    row per action, so the join never duplicates; ``customer_id_ext``
    resolves through the customers table (an unknown id yields an empty
    page, not an error, like every other list of the API).
    """
    stmt: Select[RetentionAction] = select(RetentionAction)
    if data_origin is not None:
        stmt = stmt.join(
            ChurnPrediction, RetentionAction.prediction_id == ChurnPrediction.id
        ).where(ChurnPrediction.data_origin == data_origin)
    if status is not None:
        stmt = stmt.where(RetentionAction.status == status)
    if action_type is not None:
        stmt = stmt.where(RetentionAction.action_type == action_type)
    if decision is not None:
        stmt = stmt.where(RetentionAction.decision == decision)
    if prediction_id is not None:
        stmt = stmt.where(RetentionAction.prediction_id == prediction_id)
    if customer_id_ext is not None:
        normalized = customer_id_ext.strip()
        stmt = stmt.where(
            RetentionAction.customer_id.in_(
                select(Customer.id).where(Customer.customer_id_ext == normalized)
            )
        )
    rows, total = paginate(
        session,
        stmt,
        order_by=(RetentionAction.created_at.desc(),),
        tiebreak=RetentionAction.id,
        params=params,
    )
    return [_to_summary(row) for row in rows], total


def outcomes_report(
    session: Session, *, data_origin: DataOrigin
) -> RetentionActionOutcomesReport:
    """Aggregate observed outcomes by action type (issue #19, C4/C5).

    A read-only aggregation — no commit, no idempotency: the request
    scope closes the session without any pending work. Three fixed
    queries, no N+1 (the same precedence as the prediction listing):

    * the bucket rows group EXECUTED actions (``status = 'done'``) by
      ``action_type``, joining the prediction only to filter by origin —
      N:1, so the join never duplicates a row. The buckets partition
      ``done_actions`` exactly: ``churned`` reads ``actual_churn IS
      TRUE``, ``not_churned`` ``IS FALSE``, and the ``actual_churn IS
      NULL`` rest splits on the censoring marker (``censored_at`` present
      implies no outcome, the ``censored_without_outcome`` CHECK) into
      ``censored`` and ``without_outcome``. Outcome eligibility is the
      partition, never an exclusion. The action type cannot be NULL on a
      done action (the ``decision_action_bundle`` CHECK pairs a lifecycle
      status with the action, so a done row always carries its type): no
      defensive guard is added — a typeless done row would be a bank bug
      to surface, not a branch to hide. Rows come out ordered by
      ``action_type`` ascending — a deterministic output order, not a
      semantic claim.
    * ``actions_by_status`` / ``actions_by_decision`` report the WHOLE
      origin-filtered population as selection context (any status or
      decision, planned through failed — the report answers how the
      population was selected, not only what was executed). Decisions
      without an action (rejected/manual_review) carry no status and
      appear only in ``actions_by_decision``: the status dict build
      drops that NULL-status group (the single, reachable guard — the
      group exists whenever such decisions exist), keeping the
      ``dict[ActionStatus, int]`` contract free of null keys.

    Maturity is a WRITE-side guarantee: a prospective negative is only
    accepted by the ``ck_churn_predictions_prospective_negative_maturity``
    CHECK once ``COALESCE(outcome_updated_at, outcome_recorded_at)`` has
    passed ``outcome_window_end`` — this SELECT keeps no date criterion
    of its own. An empty population answers ``rows=[]`` with empty
    context dicts (read as zeros): an empty report is a valid 200, never
    an error.
    """
    bucket_statement = (
        select(
            RetentionAction.action_type,
            func.count().label("done_actions"),
            func.count()
            .filter(ChurnPrediction.actual_churn.is_(True))
            .label("churned"),
            func.count()
            .filter(ChurnPrediction.actual_churn.is_(False))
            .label("not_churned"),
            func.count()
            .filter(
                ChurnPrediction.actual_churn.is_(None)
                & ChurnPrediction.censored_at.is_not(None)
            )
            .label("censored"),
            func.count()
            .filter(
                ChurnPrediction.actual_churn.is_(None)
                & ChurnPrediction.censored_at.is_(None)
            )
            .label("without_outcome"),
        )
        .join(ChurnPrediction, RetentionAction.prediction_id == ChurnPrediction.id)
        .where(
            RetentionAction.status == ActionStatus.DONE,
            ChurnPrediction.data_origin == data_origin,
        )
        .group_by(RetentionAction.action_type)
        .order_by(RetentionAction.action_type.asc())
    )
    rows = [
        RetentionActionOutcomesRow(
            # The group key of a DONE-action population is non-null by the
            # decision_action_bundle CHECK (an executable decision always
            # carries the action): the generic Mapped[ActionType | None]
            # column type cannot express that population invariant, and a
            # runtime guard would be the unreachable branch lesson #54
            # forbids — a typeless done row is a bank bug for pydantic to
            # surface, never a branch to hide. Justification registered in
            # the PR's "Decisões e desvios".
            action_type=action_type,  # type: ignore[arg-type]
            done_actions=done_actions,
            churned=churned,
            not_churned=not_churned,
            censored=censored,
            without_outcome=without_outcome,
        )
        for (
            action_type,
            done_actions,
            churned,
            not_churned,
            censored,
            without_outcome,
        ) in session.execute(bucket_statement).all()
    ]

    status_statement = (
        select(RetentionAction.status, func.count().label("total"))
        .join(ChurnPrediction, RetentionAction.prediction_id == ChurnPrediction.id)
        .where(ChurnPrediction.data_origin == data_origin)
        .group_by(RetentionAction.status)
    )
    # Decisions without an action (rejected/manual_review) group under a
    # NULL status — the only NULL key this aggregation can produce, and a
    # REACHABLE one whenever they exist. They belong to the decision
    # context alone, so the dict build drops that group here (the single
    # guard; no SQL-side duplicate filter to hide its removal).
    actions_by_status = {
        status: total
        for status, total in session.execute(status_statement).all()
        if status is not None
    }

    decision_statement = (
        select(RetentionAction.decision, func.count().label("total"))
        .join(ChurnPrediction, RetentionAction.prediction_id == ChurnPrediction.id)
        .where(ChurnPrediction.data_origin == data_origin)
        .group_by(RetentionAction.decision)
    )
    actions_by_decision = {
        decision: total for decision, total in session.execute(decision_statement).all()
    }

    return RetentionActionOutcomesReport(
        data_origin=data_origin,
        rows=rows,
        actions_by_status=actions_by_status,
        actions_by_decision=actions_by_decision,
        notes=RetentionActionOutcomesNotes(),
    )
