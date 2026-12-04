"""Retention action service: decisions, idempotency, lifecycle (issue #19).

Real PostgreSQL, real migration-built schema, no ORM mocks (ADR-0012):
creation binds a decision to an identified prediction, retries replay the
CURRENT state, updates run one version-checked UPDATE, and races are
arbitrated by the two explicit unique constraints. Proofs cover the
service-level acceptance criteria; the HTTP mapping arrives with the
routes (PR 3).
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from alembic import command
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    ActionDecision,
    ActionEventType,
    ActionIdempotencyOperation,
    ActionStatus,
    ActionType,
    ChurnPrediction,
    DataOrigin,
    JsonValue,
    RetentionAction,
    RetentionActionIdempotency,
)
from app.schemas.pagination import PageParams
from app.schemas.retention_action import (
    RetentionActionCreateRequest,
    RetentionActionDetail,
    RetentionActionPatchRequest,
)
from app.services.actions import (
    _estimate_payload_bytes,
    _translate_integrity,
    canonical_create_hash,
    canonical_update_hash,
    create_action,
    get_action,
    list_actions,
    update_action,
)
from app.services.customers import register_customer
from app.services.errors import (
    ActionNotEditableError,
    ActionNotFoundError,
    ActionPayloadTooLargeError,
    ConcurrencyConflictError,
    IdempotencyConflictError,
    PredictionNotActionableError,
    PredictionNotFoundError,
)
from app.services.predictions import record_prediction
from tests.conftest import _alembic_config

SCORE_AT = datetime(2026, 1, 1, tzinfo=UTC)
SLA_DUE_AT = datetime(2026, 7, 1, tzinfo=UTC)
# The service clock, patched to a fixed future instant where exactness
# matters (the executed_at stamp and the updated_at clock proof).
FIXED_NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _seed(
    session: Session,
    customer_ext: str | None,
    *,
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
) -> ChurnPrediction:
    """A prediction as the API would record it; ``None`` seeds a sandbox."""
    customer = register_customer(session, customer_ext) if customer_ext else None
    return record_prediction(
        session,
        customer_id=customer.id if customer else None,
        batch_id=None,
        model_version="v1",
        churn_probability=0.8,
        decision_threshold=0.34,
        risk_band="high",
        factors={"method": "linear"},
        feature_snapshot={"tenure": 12},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=origin,
        score_at=SCORE_AT,
    )


def _create_request(
    prediction_id: uuid.UUID,
    **overrides: object,
) -> RetentionActionCreateRequest:
    """A valid executable (direct) decision; overrides reshape it."""
    fields: dict[str, object] = {
        "prediction_id": prediction_id,
        "decision": ActionDecision.DIRECT,
        "action_type": ActionType.CALL,
        "owner": "owner-a",
        "sla_due_at": SLA_DUE_AT,
        "created_by": "creator-a",
    }
    fields.update(overrides)
    return RetentionActionCreateRequest.model_validate(fields)


def _create_from(fields: dict[str, object]) -> RetentionActionCreateRequest:
    """A create request built from a whole payload dict (hash test)."""
    return RetentionActionCreateRequest.model_validate(fields)


def _patch_request(
    expected_version: int = 0,
    **overrides: object,
) -> RetentionActionPatchRequest:
    """A patch carrying only its context; overrides add the mutation."""
    fields: dict[str, object] = {
        "expected_version": expected_version,
        "updated_by": "patcher-a",
    }
    fields.update(overrides)
    return RetentionActionPatchRequest.model_validate(fields)


def _registry_row(
    session: Session,
    key: str,
) -> RetentionActionIdempotency | None:
    return session.scalar(
        select(RetentionActionIdempotency).where(
            RetentionActionIdempotency.idempotency_key == key
        )
    )


def test_create_direct_records_state_event_and_key(db_session: Session) -> None:
    prediction = _seed(db_session, "C-RA-CREATE")
    request = _create_request(
        prediction.id,
        owner="  owner-a  ",  # trimmed like the outcome contract trims authors
        created_by="  creator-a  ",
        decision_reason="  top worklist exposure  ",
        eligibility="  plan eligible until renewal  ",
        estimated_cost=Decimal("150.00"),
        notes="  call within the week  ",
    )
    detail, replay = create_action(db_session, request, idempotency_key="ret-create")
    assert replay is False
    assert detail.prediction_id == prediction.id
    # The customer is denormalized from the prediction row itself (issue #19).
    assert detail.customer_id == prediction.customer_id
    assert detail.decision is ActionDecision.DIRECT
    assert detail.action_type is ActionType.CALL
    assert detail.status is ActionStatus.PLANNED  # creation never accepts a status
    assert detail.owner == "owner-a"
    assert detail.decision_reason == "top worklist exposure"
    assert detail.eligibility == "plan eligible until renewal"
    assert detail.estimated_cost == Decimal("150.00")
    assert detail.notes == "call within the week"
    assert detail.sla_due_at == SLA_DUE_AT
    assert detail.executed_at is None
    assert detail.version == 0
    assert detail.created_by == "creator-a"
    assert detail.updated_by == "creator-a"

    [created] = detail.events
    assert created.event_type is ActionEventType.CREATED
    assert created.actor == "creator-a"
    assert created.payload == {
        "action_type": "call",
        "decision": "direct",
        "decision_reason": "top worklist exposure",
        "eligibility": "plan eligible until renewal",
        "estimated_cost": "150.00",
        "notes": "call within the week",
        "owner": "owner-a",
        "sla_due_at": SLA_DUE_AT.astimezone(UTC).isoformat(),
        "status": "planned",
        "suggestion": None,
    }

    record = _registry_row(db_session, "ret-create")
    assert record is not None
    assert record.action_id == detail.id
    assert record.operation is ActionIdempotencyOperation.CREATE
    assert record.payload_sha256 == canonical_create_hash(request)


def test_create_rejected_decision_carries_no_action(db_session: Session) -> None:
    prediction = _seed(db_session, "C-RA-REJ")
    request = _create_request(
        prediction.id,
        decision=ActionDecision.REJECTED,
        action_type=None,
        owner=None,
        decision_reason="customer already on an annual contract",
    )
    detail, replay = create_action(db_session, request, idempotency_key="ret-rej")
    assert replay is False
    # The bundle CHECK shape: a rejected decision carries no action at all.
    assert detail.action_type is None
    assert detail.status is None
    assert detail.decision_reason == "customer already on an annual contract"
    [created] = detail.events
    assert created.payload["action_type"] is None
    assert created.payload["status"] is None


def test_create_manual_review_pairs_suggestion_without_action(
    db_session: Session,
) -> None:
    prediction = _seed(db_session, "C-RA-MANUAL")
    request = _create_request(
        prediction.id,
        decision=ActionDecision.MANUAL_REVIEW,
        action_type=None,
        owner=None,
        suggestion={
            "source": "  worklist  ",
            "suggested_action_type": ActionType.EMAIL,
        },
    )
    detail, replay = create_action(db_session, request, idempotency_key="ret-manual")
    assert replay is False
    assert detail.status is None
    assert detail.action_type is None
    assert detail.suggestion_source == "worklist"
    assert detail.suggested_action_type is ActionType.EMAIL


def test_oversized_event_snapshot_is_refused_deterministically(
    db_session: Session,
) -> None:
    """Four 1000-character fields of 4-byte characters plus the author
    push the audit snapshot past the 16 KB payload limit: the guard
    measures the bytes before any INSERT and answers the domain error,
    never the CHECK's raw integrity failure (review finding I1)."""
    prediction = _seed(db_session, "C-RA-PAYLOAD")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.ACCEPTED,
            suggestion={
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            },
        ),
        idempotency_key="ret-payload",
    )
    wide = "😀" * 1000  # exactly four UTF-8 bytes per character
    with pytest.raises(ActionPayloadTooLargeError) as excinfo:
        update_action(
            db_session,
            detail.id,
            _patch_request(
                0,
                notes=wide,
                decision_reason=wide,
                eligibility=wide,
                owner="😀" * 128,
                suggestion={"source": wide, "suggested_action_type": ActionType.EMAIL},
            ),
            idempotency_key="ret-payload-go",
        )
    assert excinfo.value.status_code == 400
    # Nothing was written: the guard sits before the UPDATE and the event.
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == detail.id)
    )
    assert stored is not None
    assert stored.version == 0
    assert stored.notes is None
    # The same guard covers the create door: an oversized created snapshot
    # is refused before the action row exists at all.
    wide_prediction = _seed(db_session, "C-RA-PAYLOAD-CREATE")
    with pytest.raises(ActionPayloadTooLargeError):
        create_action(
            db_session,
            _create_request(
                wide_prediction.id,
                decision=ActionDecision.ACCEPTED,
                action_type=ActionType.CALL,
                owner="😀" * 128,
                decision_reason=wide,
                eligibility=wide,
                notes=wide,
                suggestion={"source": wide, "suggested_action_type": ActionType.EMAIL},
            ),
            idempotency_key="ret-payload-create",
        )
    assert _registry_row(db_session, "ret-payload-create") is None


class _DiagOrigin(Exception):
    """A psycopg-shaped origin carrying only the diagnostic the helper reads."""

    def __init__(self, constraint_name: str | None) -> None:
        super().__init__("stub origin")
        self.diag = SimpleNamespace(constraint_name=constraint_name)


def test_translate_integrity_maps_only_the_two_uniques() -> None:
    """Constraint translation is a closed list: the two arbitrating
    uniques become domain conflicts, while a CHECK violation and a
    missing diagnostic stay untranslated — a raw IntegrityError there is
    a bug, never a client answer (review finding S-c)."""

    def integrity_with(constraint: str | None) -> IntegrityError:
        return IntegrityError(
            "INSERT INTO retention_actions ...", {}, _DiagOrigin(constraint)
        )

    open_conflict = _translate_integrity(
        integrity_with("uq_retention_actions_open"), "k"
    )
    assert isinstance(open_conflict, ConcurrencyConflictError)
    key_conflict = _translate_integrity(
        integrity_with("uq_retention_action_idempotency_key"), "k"
    )
    assert isinstance(key_conflict, IdempotencyConflictError)
    # A CHECK that reaches the bank is a bug: nothing to translate.
    assert (
        _translate_integrity(
            integrity_with("ck_retention_actions_decision_action_bundle"), "k"
        )
        is None
    )
    assert _translate_integrity(integrity_with(None), "k") is None


def test_negative_zero_renders_one_value_in_the_event(db_session: Session) -> None:
    """The event payload renders a negative-zero amount exactly as the
    canonical hash material does: one value, not two shapes of zero."""
    prediction = _seed(db_session, "C-RA-NEGZERO")
    detail, _ = create_action(
        db_session,
        _create_request(prediction.id),
        idempotency_key="ret-negzero",
    )
    edited, _ = update_action(
        db_session,
        detail.id,
        _patch_request(0, estimated_cost=Decimal("-0.00")),
        idempotency_key="ret-negzero-go",
    )
    updated = next(
        event for event in edited.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {"estimated_cost": {"from": None, "to": "0.00"}}
    }


def test_payload_estimate_counts_the_jsonb_jentries() -> None:
    """The estimate is conservative where a bare dump length is not: a
    payload of many small pairs fits the text budget while its jsonb form
    would overflow it — the 8-bytes-per-node term is what trips the guard
    (the CHECK's metric is ``pg_column_size``, not the text length)."""
    pairs: dict[str, JsonValue] = {f"k{index}": "v" for index in range(1000)}
    assert len(json.dumps(pairs, ensure_ascii=False).encode("utf-8")) < 16384
    assert _estimate_payload_bytes(pairs) > 16384


def test_create_unknown_or_anonymous_prediction_is_rejected(
    db_session: Session,
) -> None:
    """An unknown prediction is a 404 and an anonymous sandbox prediction
    is not actionable — both before anything is written (ADR-0014)."""
    with pytest.raises(PredictionNotFoundError):
        create_action(
            db_session,
            _create_request(uuid.uuid4()),
            idempotency_key="ret-404",
        )
    sandbox = _seed(db_session, None)
    with pytest.raises(PredictionNotActionableError):
        create_action(
            db_session,
            _create_request(sandbox.id),
            idempotency_key="ret-anon",
        )
    # A blank idempotency key is a caller contract violation, not a domain
    # outcome: the service refuses it before any lookup or write.
    with pytest.raises(ValueError):
        create_action(
            db_session,
            _create_request(sandbox.id),
            idempotency_key="   ",
        )
    with pytest.raises(ValueError):
        update_action(
            db_session,
            uuid.uuid4(),
            _patch_request(0, notes="x"),
            idempotency_key="  ",
        )
    assert _registry_row(db_session, "ret-404") is None
    assert _registry_row(db_session, "ret-anon") is None
    assert db_session.scalars(select(RetentionAction)).all() == []


def test_create_request_mirrors_database_bundles() -> None:
    """The DTO rejects, before the bank, every shape the CHECKs forbid."""
    prediction_id = uuid.uuid4()
    with pytest.raises(ValidationError):  # direct never cites a suggestion
        _create_request(
            prediction_id,
            suggestion={"source": "w", "suggested_action_type": ActionType.EMAIL},
        )
    for decision in (ActionDecision.ACCEPTED, ActionDecision.ADJUSTED):
        with pytest.raises(ValidationError):  # accepted/adjusted must cite one
            _create_request(prediction_id, decision=decision)
    with pytest.raises(ValidationError):  # manual_review carries no action
        _create_request(prediction_id, decision=ActionDecision.MANUAL_REVIEW)
    with pytest.raises(ValidationError):  # a rejection requires a reason
        _create_request(
            prediction_id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            owner=None,
        )
    with pytest.raises(ValidationError):  # executable requires an action_type
        _create_request(prediction_id, action_type=None)
    with pytest.raises(ValidationError):  # executable requires an owner
        _create_request(prediction_id, owner=None)
    with pytest.raises(ValidationError):  # negative cost violates the CHECK
        _create_request(prediction_id, estimated_cost=Decimal("-1.00"))
    with pytest.raises(ValidationError):  # a naive deadline cannot hash stably
        _create_request(prediction_id, sla_due_at=datetime(2026, 7, 1))
    with pytest.raises(ValidationError):  # a blank author after trim
        _create_request(prediction_id, created_by="   ")
    with pytest.raises(ValidationError):  # extra fields are forbidden
        _create_request(prediction_id, unknown="x")


def test_retry_same_key_replays_current_state_without_writes(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prediction = _seed(db_session, "C-RA-REPLAY")
    request = _create_request(prediction.id)
    detail, replay = create_action(db_session, request, idempotency_key="ret-replay")
    assert replay is False

    # A later edit moves the stored state forward.
    update_action(
        db_session,
        detail.id,
        _patch_request(0, notes="changed after the first call"),
        idempotency_key="ret-replay-patch",
    )

    added: list[object] = []
    real_add = db_session.add

    def spy_add(instance: object) -> None:
        added.append(instance)
        real_add(instance)

    monkeypatch.setattr(db_session, "add", spy_add)
    replayed, replay_flag = create_action(
        db_session,
        _create_request(prediction.id),
        idempotency_key="ret-replay",
    )
    assert replay_flag is True
    # The retry never writes: no new row, event or registry entry.
    assert added == []
    # And the answer is the current state, not a snapshot (ADR-0014).
    assert replayed.notes == "changed after the first call"
    assert replayed.version == 1
    assert len(replayed.events) == 2


def test_replay_reflects_state_changed_by_another_session(fresh_db_url: str) -> None:
    """A replay answers the CURRENT stored state, not a snapshot: another
    session's committed edit shows up in the retry's answer through both
    doors — the create replay and the update replay (review finding I3,
    contract c). The reading session must hold a strong reference to the
    row it answered earlier: the identity map is weak, and a collected
    entry would make a stale answer look fresh even with the re-read
    intact (review finding N3)."""
    engine = _fresh_engine(fresh_db_url)
    try:
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        setup = factory()
        ext = f"C-RA-STALE-{uuid.uuid4().hex[:8]}"
        prediction = _seed(setup, ext)
        setup.close()

        reader = factory()
        writer = factory()
        try:
            created, created_replay = create_action(
                reader,
                _create_request(prediction.id, notes="first"),
                idempotency_key="ret-stale-create",
            )
            assert created_replay is False
            # Pin the row the reader already answered.
            held = reader.scalar(
                select(RetentionAction).where(RetentionAction.id == created.id)
            )
            assert held is not None

            edited, _ = update_action(
                writer,
                created.id,
                _patch_request(0, notes="edited elsewhere"),
                idempotency_key="ret-stale-patch",
            )
            assert edited.notes == "edited elsewhere"

            # The create door replays the key and answers the fresh state.
            replayed_create, create_replay = create_action(
                reader,
                _create_request(prediction.id, notes="first"),
                idempotency_key="ret-stale-create",
            )
            assert create_replay is True
            assert replayed_create.notes == "edited elsewhere"  # not "first"

            # The update door replays the patch key the same way.
            replayed_update, update_replay = update_action(
                reader,
                created.id,
                _patch_request(0, notes="edited elsewhere"),
                idempotency_key="ret-stale-patch",
            )
            assert update_replay is True
            assert replayed_update.notes == "edited elsewhere"
        finally:
            reader.close()
            writer.close()
    finally:
        engine.dispose()


def test_same_key_different_payload_conflicts(db_session: Session) -> None:
    prediction = _seed(db_session, "C-RA-CONF")
    first = _create_request(prediction.id)
    detail, replay = create_action(db_session, first, idempotency_key="ret-conf")
    assert replay is False
    record = _registry_row(db_session, "ret-conf")
    assert record is not None
    stored_hash = record.payload_sha256
    with pytest.raises(IdempotencyConflictError):
        create_action(
            db_session,
            _create_request(prediction.id, owner="owner-b"),
            idempotency_key="ret-conf",
        )
    record = _registry_row(db_session, "ret-conf")
    assert record is not None
    assert record.payload_sha256 == stored_hash == canonical_create_hash(first)
    # The conflict never touches the stored decision.
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == detail.id)
    )
    assert stored is not None
    assert stored.owner == "owner-a"


def test_same_key_other_prediction_conflicts(db_session: Session) -> None:
    """The operation is (key, prediction, payload): the same key with an
    otherwise equivalent payload against another prediction conflicts
    instead of replaying a state it never produced."""
    first = _seed(db_session, "C-RA-CROSS-A")
    second = _seed(db_session, "C-RA-CROSS-B")
    detail, replay = create_action(
        db_session,
        _create_request(first.id),
        idempotency_key="ret-cross",
    )
    assert replay is False
    with pytest.raises(IdempotencyConflictError):
        create_action(
            db_session,
            _create_request(second.id),
            idempotency_key="ret-cross",
        )
    record = _registry_row(db_session, "ret-cross")
    assert record is not None
    assert record.action_id == detail.id
    orphan = db_session.scalar(
        select(RetentionAction).where(RetentionAction.prediction_id == second.id)
    )
    assert orphan is None  # the second request never wrote


def test_canonical_hashes_normalize_equivalent_payloads() -> None:
    """Equivalent retries hash identically; every semantic difference does
    not — including the target (the operation is key+target+payload)."""
    base_kwargs: dict[str, object] = {
        "decision_reason": "why",
        "sla_due_at": SLA_DUE_AT,
        "estimated_cost": Decimal("10.50"),
    }
    base = _create_request(uuid.UUID(int=1), **base_kwargs)
    first_hash = canonical_create_hash(base)
    assert len(first_hash) == 64
    # The same instant at another offset and the same amount in another
    # decimal shape hash identically (the canonical form normalizes).
    equivalent = dict(base.model_dump())
    equivalent["sla_due_at"] = datetime(
        2026, 6, 30, 21, 0, tzinfo=timezone(timedelta(hours=-3))
    )  # the same midnight UTC, declared at another offset
    equivalent["estimated_cost"] = Decimal("10.5")
    assert canonical_create_hash(_create_from(equivalent)) == first_hash
    # Every material difference — target, one field value, the author —
    # is a different operation.
    for override in (
        {"prediction_id": uuid.UUID(int=2)},
        {"action_type": ActionType.EMAIL},
        {"owner": "owner-b"},
        {"decision_reason": "other"},
        {"sla_due_at": SLA_DUE_AT + timedelta(days=1)},
        {"estimated_cost": Decimal("11.00")},
        {"created_by": "creator-b"},
        {"notes": "note"},
        {"eligibility": "eligible"},
        {
            "decision": ActionDecision.ACCEPTED,
            "suggestion": {"source": "w", "suggested_action_type": ActionType.CALL},
        },
    ):
        variant = dict(base.model_dump())
        variant.update(override)
        assert first_hash != canonical_create_hash(_create_from(variant)), override

    patch_kwargs: dict[str, object] = {
        "status": ActionStatus.CANCELLED,
        "status_reason": "bye",
        "notes": "same",
        "sla_due_at": SLA_DUE_AT,
    }
    patch = _patch_request(3, **patch_kwargs)
    update_hash = canonical_update_hash(uuid.UUID(int=7), patch)
    assert len(update_hash) == 64

    def variant_hash(version: int, **overrides: object) -> str:
        fields = dict(patch_kwargs)
        fields.update(overrides)
        return canonical_update_hash(
            uuid.UUID(int=7), _patch_request(version, **fields)
        )

    # The target action takes part in the material, as do the version and
    # the author; only sent fields do.
    assert update_hash != canonical_update_hash(uuid.UUID(int=8), patch)
    assert update_hash != variant_hash(4)
    assert update_hash != variant_hash(3, status_reason="later")
    assert update_hash != variant_hash(3, notes="other")
    assert update_hash != variant_hash(3, status=ActionStatus.FAILED)
    # Omitting a field the first patch sent changes the operation too
    # (keep is not clear), while an explicit null differs from both.
    without_notes = dict(patch_kwargs)
    del without_notes["notes"]
    assert update_hash != canonical_update_hash(
        uuid.UUID(int=7), _patch_request(3, **without_notes)
    )
    assert update_hash != variant_hash(3, notes=None)
    # The author takes part in the material, like the outcome contract.
    assert update_hash != canonical_update_hash(
        uuid.UUID(int=7),
        _patch_request(3, updated_by="author-b", **patch_kwargs),
    )
    # Negative zero and plain zero are the same amount: one canonical
    # string, not two shapes of the same value (review finding S-c).
    assert canonical_update_hash(
        uuid.UUID(int=7),
        _patch_request(3, estimated_cost=Decimal("-0.00")),
    ) == canonical_update_hash(
        uuid.UUID(int=7),
        _patch_request(3, estimated_cost=Decimal("0.00")),
    )
    # An equivalent patch at other UTC offsets / decimal shapes is the
    # same operation.
    shifted = _patch_request(
        3,
        notes="same",
        sla_due_at=datetime(2026, 7, 1, 15, 0, tzinfo=timezone(timedelta(hours=3))),
    )
    reference = _patch_request(
        3,
        notes="same",
        sla_due_at=datetime(2026, 7, 1, 12, 0, tzinfo=UTC),
    )
    assert canonical_update_hash(uuid.UUID(int=7), shifted) == canonical_update_hash(
        uuid.UUID(int=7), reference
    )


def test_patch_status_transitions_stamp_execution_and_reason(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``planned → done`` stamps ``executed_at`` and moves ``updated_at``
    — the bulk UPDATE pins both to the same patched service clock (the
    ORM's own ``onupdate`` would stamp the DB clock instead) — while
    ``planned → cancelled`` carries the client's reason into the event."""
    monkeypatch.setattr("app.services.actions._now", lambda: FIXED_NOW)

    done_prediction = _seed(db_session, "C-RA-DONE")
    detail, _ = create_action(
        db_session,
        _create_request(done_prediction.id),
        idempotency_key="ret-done",
    )
    closed, replay = update_action(
        db_session,
        detail.id,
        _patch_request(0, status=ActionStatus.DONE, updated_by="  patcher-a  "),
        idempotency_key="ret-done-close",
    )
    assert replay is False
    assert closed.version == 1
    assert closed.status is ActionStatus.DONE
    assert closed.executed_at == FIXED_NOW
    # The clock proof: updated_at carries the same patched service instant
    # as executed_at — deterministically past the creation stamp, which the
    # ORM's onupdate (DB clock) could not provide.
    assert closed.updated_at == FIXED_NOW
    assert closed.created_at < FIXED_NOW
    assert closed.updated_by == "patcher-a"
    # Within the test's outer transaction every event shares one
    # ``now()``: identity by type, order comes later (real transactions).
    assert {event.event_type for event in closed.events} == {
        ActionEventType.CREATED,
        ActionEventType.STATUS_CHANGED,
    }
    status_changed = next(
        event
        for event in closed.events
        if event.event_type is ActionEventType.STATUS_CHANGED
    )
    assert status_changed.payload == {"status": {"from": "planned", "to": "done"}}

    cancelled_prediction = _seed(db_session, "C-RA-CANCEL")
    other, _ = create_action(
        db_session,
        _create_request(cancelled_prediction.id),
        idempotency_key="ret-cancel",
    )
    aborted, _ = update_action(
        db_session,
        other.id,
        _patch_request(
            0,
            status=ActionStatus.CANCELLED,
            status_reason="  customer refused  ",
        ),
        idempotency_key="ret-cancel-stop",
    )
    assert aborted.executed_at is None  # only done stamps execution
    assert aborted.version == 1
    changed = next(
        event
        for event in aborted.events
        if event.event_type is ActionEventType.STATUS_CHANGED
    )
    assert changed.payload == {
        "status": {"from": "planned", "to": "cancelled"},
        "reason": "customer refused",
    }


def test_terminal_freezes_execution_but_notes_stay_editable(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.actions._now", lambda: FIXED_NOW)
    prediction = _seed(db_session, "C-RA-FROZEN")
    detail, _ = create_action(
        db_session,
        _create_request(prediction.id),
        idempotency_key="ret-frozen",
    )
    update_action(
        db_session,
        detail.id,
        _patch_request(0, status=ActionStatus.DONE),
        idempotency_key="ret-frozen-close",
    )
    for attempt in (
        {"owner": "owner-b"},
        {"estimated_cost": Decimal("1.00")},
        {"decision_reason": "after the fact"},
        {"action_type": ActionType.EMAIL},
        {"sla_due_at": SLA_DUE_AT + timedelta(days=1)},
        {
            "suggestion": {
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            }
        },
        {"status": ActionStatus.CANCELLED, "status_reason": "late attempt"},
    ):
        with pytest.raises(ActionNotEditableError):
            update_action(
                db_session,
                detail.id,
                _patch_request(1, **attempt),
                idempotency_key=f"ret-frozen-{uuid.uuid4().hex[:8]}",
            )
    # A decision never transitions out of a terminal state either: with
    # the stored suggestion and execution block complete, the only thing
    # standing between this patch and the bank is immutability itself.
    accepted_prediction = _seed(db_session, "C-RA-FROZEN-ACC")
    accepted, _ = create_action(
        db_session,
        _create_request(
            accepted_prediction.id,
            decision=ActionDecision.ACCEPTED,
            suggestion={
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            },
        ),
        idempotency_key="ret-frozen-acc",
    )
    update_action(
        db_session,
        accepted.id,
        _patch_request(0, status=ActionStatus.DONE),
        idempotency_key="ret-frozen-acc-close",
    )
    with pytest.raises(ActionNotEditableError):
        update_action(
            db_session,
            accepted.id,
            _patch_request(1, decision=ActionDecision.ADJUSTED),
            idempotency_key="ret-frozen-acc-decision",
        )
    # Every attempt above rolled back: the closed action is untouched.
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == detail.id)
    )
    assert stored is not None
    assert stored.version == 1

    # Notes are the one field a terminal action still accepts.
    edited, replay = update_action(
        db_session,
        detail.id,
        _patch_request(1, notes="a late note on a closed action"),
        idempotency_key="ret-frozen-notes",
    )
    assert replay is False
    assert edited.version == 2
    assert edited.notes == "a late note on a closed action"
    updated = next(
        event for event in edited.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {"notes": {"from": None, "to": "a late note on a closed action"}}
    }


def test_patch_stale_version_conflicts_without_touching_state(
    db_session: Session,
) -> None:
    prediction = _seed(db_session, "C-RA-STALE")
    detail, _ = create_action(
        db_session,
        _create_request(prediction.id),
        idempotency_key="ret-stale",
    )
    with pytest.raises(ConcurrencyConflictError):
        update_action(
            db_session,
            detail.id,
            _patch_request(7, notes="stale patch"),
            idempotency_key="ret-stale-1",
        )
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == detail.id)
    )
    assert stored is not None
    assert stored.version == 0
    assert stored.notes is None
    assert _registry_row(db_session, "ret-stale-1") is None
    # A patch built on the current version serializes normally.
    fixed, replay = update_action(
        db_session,
        detail.id,
        _patch_request(0, notes="fresh patch"),
        idempotency_key="ret-stale-2",
    )
    assert replay is False
    assert fixed.version == 1


def test_noop_patch_registers_key_without_event_or_bump(db_session: Session) -> None:
    prediction = _seed(db_session, "C-RA-NOOP")
    detail, _ = create_action(
        db_session,
        _create_request(prediction.id, notes="unchanged"),
        idempotency_key="ret-noop",
    )
    before = get_action(db_session, detail.id)
    noop, replay = update_action(
        db_session,
        detail.id,
        _patch_request(0, notes="unchanged"),
        idempotency_key="ret-noop-patch",
    )
    assert replay is False  # the call itself decided nothing to change
    assert noop.version == 0  # no bump without an effective mutation
    assert len(noop.events) == len(before.events) == 1
    record = _registry_row(db_session, "ret-noop-patch")
    assert record is not None
    assert record.action_id == detail.id
    assert record.operation is ActionIdempotencyOperation.UPDATE
    # The registered retry replays; a stale no-op still conflicts, because
    # the optimistic guard applies to the state the patch was built from.
    again, again_replay = update_action(
        db_session,
        detail.id,
        _patch_request(0, notes="unchanged"),
        idempotency_key="ret-noop-patch",
    )
    assert again_replay is True
    assert again.version == 0
    # A different patch behind the same key is a different operation.
    with pytest.raises(IdempotencyConflictError):
        update_action(
            db_session,
            detail.id,
            _patch_request(0, notes="changed"),
            idempotency_key="ret-noop-patch",
        )
    with pytest.raises(ConcurrencyConflictError):
        update_action(
            db_session,
            detail.id,
            _patch_request(5, notes="unchanged"),
            idempotency_key="ret-noop-stale",
        )


def test_rejected_decision_freezes_but_notes_stay_editable(
    db_session: Session,
) -> None:
    """A rejected decision is terminal from birth (review decision I2):
    the reason, the owner and every execution field freeze, while notes
    stay editable with the usual bump and updated event."""
    prediction = _seed(db_session, "C-RA-REJ-FROZEN")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            owner="owner-a",
            decision_reason="already on an annual contract",
        ),
        idempotency_key="ret-rej-frozen",
    )
    assert detail.status is None
    with pytest.raises(ActionNotEditableError):  # the reason is frozen too
        update_action(
            db_session,
            detail.id,
            _patch_request(0, decision_reason="a different reason"),
            idempotency_key="ret-rej-frozen-1",
        )
    with pytest.raises(ActionNotEditableError):  # the owner freezes as well
        update_action(
            db_session,
            detail.id,
            _patch_request(0, owner="owner-b"),
            idempotency_key="ret-rej-frozen-2",
        )
    # Notes are the one field a rejected decision still accepts.
    edited, replay = update_action(
        db_session,
        detail.id,
        _patch_request(0, notes="context for the annual audit"),
        idempotency_key="ret-rej-frozen-3",
    )
    assert replay is False
    assert edited.version == 1
    assert edited.notes == "context for the annual audit"
    updated = next(
        event for event in edited.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {"notes": {"from": None, "to": "context for the annual audit"}}
    }


def test_manual_review_transition_to_direct_is_one_update_event(
    db_session: Session,
) -> None:
    """A decision transition out of manual_review that becomes executable
    implies ``planned`` and rides the SAME UPDATE — one updated event, no
    separate status_changed."""
    prediction = _seed(db_session, "C-RA-MR-DIRECT")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
            suggestion={
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            },
        ),
        idempotency_key="ret-mr-direct",
    )
    decided, replay = update_action(
        db_session,
        detail.id,
        _patch_request(
            0,
            decision=ActionDecision.DIRECT,
            suggestion=None,  # direct never cites one: cleared in the same UPDATE
            action_type=ActionType.CALL,
            owner="owner-a",
        ),
        idempotency_key="ret-mr-direct-go",
    )
    assert replay is False
    assert decided.decision is ActionDecision.DIRECT
    assert decided.status is ActionStatus.PLANNED
    assert decided.action_type is ActionType.CALL
    assert decided.owner == "owner-a"
    assert decided.suggestion_source is None
    assert decided.suggested_action_type is None
    assert decided.version == 1
    # One updated event — no status_changed for the decision transition.
    assert {event.event_type for event in decided.events} == {
        ActionEventType.CREATED,
        ActionEventType.UPDATED,
    }
    updated = next(
        event for event in decided.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {
            "decision": {"from": "manual_review", "to": "direct"},
            "status": {"from": None, "to": "planned"},
            "action_type": {"from": None, "to": "call"},
            "owner": {"from": None, "to": "owner-a"},
            "suggestion": {
                "from": {"source": "worklist", "suggested_action_type": "email"},
                "to": None,
            },
        }
    }


def test_decision_transition_requires_a_complete_target_shape(
    db_session: Session,
) -> None:
    """Out of manual_review, every target must end bundle-complete — the
    executable targets need an action_type (the stored row has none) and
    an owner, a rejection needs its reason, and nothing may turn a live
    action's owner or action_type off — all before the bank."""
    prediction = _seed(db_session, "C-RA-MR-SHAPE")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
        ),
        idempotency_key="ret-mr-shape",
    )
    action_id = detail.id
    with pytest.raises(ActionNotEditableError):  # executable needs an action_type
        update_action(
            db_session,
            action_id,
            _patch_request(0, decision=ActionDecision.DIRECT, owner="owner-a"),
            idempotency_key="ret-shape-1",
        )
    with pytest.raises(ActionNotEditableError):  # executable needs an owner
        update_action(
            db_session,
            action_id,
            _patch_request(
                0, decision=ActionDecision.DIRECT, action_type=ActionType.CALL
            ),
            idempotency_key="ret-shape-2",
        )
    with pytest.raises(ActionNotEditableError):  # accepted needs a suggestion
        update_action(
            db_session,
            action_id,
            _patch_request(
                0,
                decision=ActionDecision.ACCEPTED,
                action_type=ActionType.CALL,
                owner="owner-a",
            ),
            idempotency_key="ret-shape-3",
        )
    with pytest.raises(ActionNotEditableError):  # a rejection needs a reason
        update_action(
            db_session,
            action_id,
            _patch_request(0, decision=ActionDecision.REJECTED),
            idempotency_key="ret-shape-4",
        )
    with pytest.raises(  # an explicit status on a decision without an action
        ActionNotEditableError
    ):
        update_action(
            db_session,
            action_id,
            _patch_request(0, status=ActionStatus.CANCELLED, status_reason="why"),
            idempotency_key="ret-shape-5",
        )
    with pytest.raises(  # an action_type without an executable decision
        ActionNotEditableError
    ):
        update_action(
            db_session,
            action_id,
            _patch_request(0, action_type=ActionType.CALL),
            idempotency_key="ret-shape-6",
        )
    # Even with an owner stored, a manual_review decision never carries an
    # action: the bundle shape is the guard, not the owner rule.
    owned_prediction = _seed(db_session, "C-RA-MR-SHAPE-OWNED")
    owned, _ = create_action(
        db_session,
        _create_request(
            owned_prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner="owner-a",
        ),
        idempotency_key="ret-shape-owned",
    )
    with pytest.raises(ActionNotEditableError):
        update_action(
            db_session,
            owned.id,
            _patch_request(0, action_type=ActionType.CALL),
            idempotency_key="ret-shape-6b",
        )
    # ``direct`` must not end up citing a suggestion: a stored one (from
    # the reviewed decision) has to be cleared explicitly, and a new one
    # is never accepted on a live direct row.
    cited_prediction = _seed(db_session, "C-RA-MR-SHAPE-CITED")
    cited, _ = create_action(
        db_session,
        _create_request(
            cited_prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
            suggestion={
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            },
        ),
        idempotency_key="ret-shape-cited",
    )
    with pytest.raises(ActionNotEditableError):
        update_action(
            db_session,
            cited.id,
            _patch_request(
                0,
                decision=ActionDecision.DIRECT,
                action_type=ActionType.CALL,
                owner="owner-a",
            ),
            idempotency_key="ret-shape-8",
        )
    # Clearing the owner of a live action is equally impossible.
    live_prediction = _seed(db_session, "C-RA-MR-SHAPE-LIVE")
    live, _ = create_action(
        db_session,
        _create_request(live_prediction.id),
        idempotency_key="ret-shape-live",
    )
    with pytest.raises(ActionNotEditableError):
        update_action(
            db_session,
            live.id,
            _patch_request(0, owner=None),
            idempotency_key="ret-shape-7",
        )
    with pytest.raises(ActionNotEditableError):
        update_action(
            db_session,
            live.id,
            _patch_request(
                0,
                suggestion={
                    "source": "worklist",
                    "suggested_action_type": ActionType.EMAIL,
                },
            ),
            idempotency_key="ret-shape-9",
        )
    # Nothing above moved the manual_review decision.
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == action_id)
    )
    assert stored is not None
    assert stored.decision is ActionDecision.MANUAL_REVIEW
    assert stored.version == 0


def test_manual_review_transition_to_accepted_keeps_suggestion(
    db_session: Session,
) -> None:
    """The accepted target keeps the cited suggestion and lands planned:
    one updated event records the decision, the implied status and the
    action block the row never had (review finding S-e)."""
    prediction = _seed(db_session, "C-RA-MR-ACC")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
            suggestion={
                "source": "worklist",
                "suggested_action_type": ActionType.EMAIL,
            },
        ),
        idempotency_key="ret-mr-acc",
    )
    decided, replay = update_action(
        db_session,
        detail.id,
        _patch_request(
            0,
            decision=ActionDecision.ACCEPTED,
            action_type=ActionType.CALL,
            owner="owner-a",
        ),
        idempotency_key="ret-mr-acc-go",
    )
    assert replay is False
    assert decided.decision is ActionDecision.ACCEPTED
    assert decided.status is ActionStatus.PLANNED
    assert decided.action_type is ActionType.CALL
    assert decided.owner == "owner-a"
    assert decided.suggestion_source == "worklist"  # kept, not cleared
    assert decided.suggested_action_type is ActionType.EMAIL
    assert decided.version == 1
    updated = next(
        event for event in decided.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {
            "decision": {"from": "manual_review", "to": "accepted"},
            "status": {"from": None, "to": "planned"},
            "action_type": {"from": None, "to": "call"},
            "owner": {"from": None, "to": "owner-a"},
        }
    }


def test_manual_review_transition_to_rejected_keeps_reason(
    db_session: Session,
) -> None:
    prediction = _seed(db_session, "C-RA-MR-REJ")
    detail, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
        ),
        idempotency_key="ret-mr-rej",
    )
    decided, replay = update_action(
        db_session,
        detail.id,
        _patch_request(
            0,
            decision=ActionDecision.REJECTED,
            decision_reason="no evidence of risk",
        ),
        idempotency_key="ret-mr-rej-go",
    )
    assert replay is False
    assert decided.decision is ActionDecision.REJECTED
    assert decided.status is None  # a rejected decision still carries no action
    assert decided.decision_reason == "no evidence of risk"
    assert decided.version == 1
    updated = next(
        event for event in decided.events if event.event_type is ActionEventType.UPDATED
    )
    assert updated.payload == {
        "changes": {
            "decision": {"from": "manual_review", "to": "rejected"},
            "decision_reason": {"from": None, "to": "no evidence of risk"},
        }
    }


def test_decision_transition_conflicts_with_open_action(db_session: Session) -> None:
    """Making a manual_review decision executable enters the partial
    unique index: a prediction that already has a planned action keeps
    exactly one — the bank, not timing, is the arbiter."""
    prediction = _seed(db_session, "C-RA-MR-OPEN")
    first, _ = create_action(
        db_session,
        _create_request(prediction.id),
        idempotency_key="ret-mr-open-1",
    )
    review, _ = create_action(
        db_session,
        _create_request(
            prediction.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            owner=None,
        ),
        idempotency_key="ret-mr-open-2",
    )
    with pytest.raises(ConcurrencyConflictError):
        update_action(
            db_session,
            review.id,
            _patch_request(
                0,
                decision=ActionDecision.DIRECT,
                action_type=ActionType.EMAIL,
                owner="owner-b",
            ),
            idempotency_key="ret-mr-open-go",
        )
    db_session.expire_all()
    stored = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == review.id)
    )
    assert stored is not None
    assert stored.decision is ActionDecision.MANUAL_REVIEW  # rolled back
    assert stored.status is None
    reopened = db_session.scalar(
        select(RetentionAction).where(RetentionAction.id == first.id)
    )
    assert reopened is not None
    assert reopened.status is ActionStatus.PLANNED


def _create_with_key(
    session: Session,
    prediction_id: uuid.UUID,
    key: str,
) -> tuple[RetentionActionDetail, bool]:
    return create_action(session, _create_request(prediction_id), idempotency_key=key)


def _fresh_engine(fresh_db_url: str) -> Engine:
    """A real migration-built database per test: the append-only event
    trigger makes row deletion impossible, so races and ordered reads run
    on throwaway databases (the fixture drops them afterwards)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    return create_engine(fresh_db_url)


def test_create_race_same_key_single_registry_row(
    fresh_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same key, same payload, different predictions, deterministic
    rendezvous at the registry insert: the unique constraint — not
    timing — picks the winner, and the loser conflicts (with the target
    in the canonical hash, the race loser can never be a replay)."""
    engine = _fresh_engine(fresh_db_url)
    try:
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        setup = factory()
        ext_a = f"C-RA-RACE-A-{uuid.uuid4().hex[:8]}"
        ext_b = f"C-RA-RACE-B-{uuid.uuid4().hex[:8]}"
        prediction_a = _seed(setup, ext_a)
        prediction_b = _seed(setup, ext_b)
        setup.close()

        first = factory()
        second = factory()
        key = f"ret-race-{uuid.uuid4().hex[:8]}"
        # The registry INSERT flushes inside commit (nothing is flushed
        # before it in create): the rendezvous holds both commits while
        # each transaction still holds its pending registry row —
        # deterministic race, no sleeps (lesson #80).
        barrier = threading.Barrier(2)
        commit_waits: list[int] = []
        real_commit = Session.commit

        def barrier_commit(self: Session) -> None:
            if any(isinstance(obj, RetentionActionIdempotency) for obj in self.new):
                barrier.wait(timeout=10)
                commit_waits.append(1)
            real_commit(self)

        monkeypatch.setattr(Session, "commit", barrier_commit)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(_create_with_key, first, prediction_a.id, key),
                    pool.submit(_create_with_key, second, prediction_b.id, key),
                ]
                outcomes: list[
                    tuple[RetentionActionDetail, bool] | IdempotencyConflictError
                ] = []
                for future in futures:
                    try:
                        outcomes.append(future.result())
                    except IdempotencyConflictError as exc:
                        outcomes.append(exc)
            winner = next(e for e in outcomes if isinstance(e, tuple))
            loser = next(e for e in outcomes if isinstance(e, IdempotencyConflictError))
            detail, replay = winner
            assert replay is False
            assert isinstance(loser, IdempotencyConflictError)
            # Exactly one rendezvous per thread.
            assert len(commit_waits) == 2

            check = factory()
            try:
                records = check.scalars(
                    select(RetentionActionIdempotency).where(
                        RetentionActionIdempotency.idempotency_key == key
                    )
                ).all()
                assert len(records) == 1
                assert records[0].action_id == detail.id
                # Exactly one action exists — the winner's; the loser's
                # prediction was left untouched by the rolled-back write.
                actions = check.scalars(
                    select(RetentionAction).where(
                        RetentionAction.prediction_id.in_(
                            [prediction_a.id, prediction_b.id]
                        )
                    )
                ).all()
                assert len(actions) == 1
                assert actions[0].id == detail.id
            finally:
                check.close()
        finally:
            first.close()
            second.close()
    finally:
        engine.dispose()


def test_create_race_same_prediction_open_action_conflicts(
    fresh_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Different keys, same prediction, two executable decisions: the
    partial unique index — not timing — picks the winner, and after the
    winner closes (done) a new planned action passes again."""
    engine = _fresh_engine(fresh_db_url)
    try:
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        setup = factory()
        ext = f"C-RA-OPEN-{uuid.uuid4().hex[:8]}"
        prediction = _seed(setup, ext)
        setup.close()

        first = factory()
        second = factory()
        key_a = f"ret-open-a-{uuid.uuid4().hex[:8]}"
        key_b = f"ret-open-b-{uuid.uuid4().hex[:8]}"
        # The action INSERT leaves at the service's explicit flush (the id
        # feeds the event and the registry row), not inside commit: the
        # rendezvous holds both sessions at the flush, immediately before
        # the statements contend for the same partial-index entry (lesson
        # #80: the barrier sits at the conflicting statement). Scoped by
        # ``racing`` — the reopen phase below also pends an action, and an
        # unscoped barrier would hang a one-party wait (review finding N2).
        racing = True
        barrier = threading.Barrier(2)
        flush_waits: list[int] = []
        real_flush = Session.flush

        def barrier_flush(self: Session) -> None:
            if racing and any(isinstance(obj, RetentionAction) for obj in self.new):
                barrier.wait(timeout=10)
                flush_waits.append(1)
            real_flush(self)

        monkeypatch.setattr(Session, "flush", barrier_flush)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(_create_with_key, first, prediction.id, key_a),
                    pool.submit(_create_with_key, second, prediction.id, key_b),
                ]
                outcomes: list[
                    tuple[RetentionActionDetail, bool] | ConcurrencyConflictError
                ] = []
                for future in futures:
                    try:
                        outcomes.append(future.result())
                    except ConcurrencyConflictError as exc:
                        outcomes.append(exc)
            winner = next(e for e in outcomes if isinstance(e, tuple))
            loser = next(e for e in outcomes if isinstance(e, ConcurrencyConflictError))
            detail, replay = winner
            assert replay is False
            assert detail.status is ActionStatus.PLANNED
            assert isinstance(loser, ConcurrencyConflictError)
            # Exactly one rendezvous per thread: the barrier made the race
            # deterministic instead of timing-dependent.
            assert len(flush_waits) == 2
        finally:
            first.close()
            second.close()
        racing = False

        # After the winner closes, the prediction leaves the partial
        # index: a NEW planned action passes (the worklist rule of #19).
        closer = factory()
        try:
            closed, closed_replay = update_action(
                closer,
                detail.id,
                _patch_request(0, status=ActionStatus.DONE),
                idempotency_key=f"ret-done-{uuid.uuid4().hex[:8]}",
            )
            assert closed_replay is False
            assert closed.status is ActionStatus.DONE
            reopened, _ = create_action(
                closer,
                _create_request(
                    prediction.id, action_type=ActionType.EMAIL, owner="owner-b"
                ),
                idempotency_key=f"ret-reopen-{uuid.uuid4().hex[:8]}",
            )
            assert reopened.status is ActionStatus.PLANNED
            assert reopened.id != detail.id
        finally:
            closer.close()
    finally:
        engine.dispose()


def test_get_action_lists_history_oldest_first(fresh_db_url: str) -> None:
    """Real sequential transactions stamp distinct ``created_at`` values,
    so the audit reads forward: created, then each update in order."""
    engine = _fresh_engine(fresh_db_url)
    try:
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        setup = factory()
        ext = f"C-RA-GET-{uuid.uuid4().hex[:8]}"
        prediction = _seed(setup, ext)
        setup.close()

        session = factory()
        try:
            detail, _ = create_action(
                session,
                _create_request(prediction.id, notes="initial"),
                idempotency_key="ret-get",
            )
            update_action(
                session,
                detail.id,
                _patch_request(0, notes="amended"),
                idempotency_key="ret-get-1",
            )
            update_action(
                session,
                detail.id,
                _patch_request(
                    1, status=ActionStatus.FAILED, status_reason="contact failed"
                ),
                idempotency_key="ret-get-2",
            )
            fetched = get_action(session, detail.id)
            assert fetched.version == 2
            assert fetched.notes == "amended"
            assert [event.event_type for event in fetched.events] == [
                ActionEventType.CREATED,
                ActionEventType.UPDATED,
                ActionEventType.STATUS_CHANGED,
            ]
            stamps = [event.created_at for event in fetched.events]
            assert stamps == sorted(stamps)
            assert len(set(stamps)) == 3  # one per transaction, strictly apart
            with pytest.raises(ActionNotFoundError):
                get_action(session, uuid.uuid4())
            # The update path answers a vanished action the same way,
            # before any planning or write.
            with pytest.raises(ActionNotFoundError):
                update_action(
                    session,
                    uuid.uuid4(),
                    _patch_request(0, notes="x"),
                    idempotency_key="ret-404-update",
                )
        finally:
            session.close()
    finally:
        engine.dispose()


def test_list_actions_filters_orders_and_tiebreaks(db_session: Session) -> None:
    """``created_at DESC`` with the id tiebreak, every filter, and an
    unknown external id yielding an empty page (the listing convention
    of #40)."""
    prospective_a = _seed(db_session, "C-LA-A")
    prospective_b = _seed(db_session, "C-LA-B")
    historical = _seed(db_session, "C-LA-C", origin=DataOrigin.HISTORICAL_TEST)
    planned_call, _ = create_action(
        db_session,
        _create_request(prospective_a.id),
        idempotency_key="ret-list-1",
    )
    rejected, _ = create_action(
        db_session,
        _create_request(
            prospective_b.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            owner=None,
            decision_reason="not a fit",
        ),
        idempotency_key="ret-list-2",
    )
    historical_planned, _ = create_action(
        db_session,
        _create_request(historical.id, action_type=ActionType.EMAIL),
        idempotency_key="ret-list-3",
    )

    # Ties are forced with two raw rows sharing one instant — the service
    # has no knob for created_at, and the pagination suite seeds models
    # directly for the same reason (the tiebreak is schema-level).
    tied_prediction = _seed(db_session, "C-LA-D")
    tied_stamp = datetime(2026, 5, 1, tzinfo=UTC)
    tied = [
        RetentionAction(
            id=uuid.uuid4(),
            prediction_id=tied_prediction.id,
            customer_id=tied_prediction.customer_id,
            decision=ActionDecision.REJECTED,
            decision_reason="tied one",
            created_by="seed",
            updated_by="seed",
            created_at=tied_stamp,
            updated_at=tied_stamp,
            version=0,
        ),
        RetentionAction(
            id=uuid.uuid4(),
            prediction_id=tied_prediction.id,
            customer_id=tied_prediction.customer_id,
            decision=ActionDecision.REJECTED,
            decision_reason="tied two",
            created_by="seed",
            updated_by="seed",
            created_at=tied_stamp,
            updated_at=tied_stamp,
            version=0,
        ),
    ]
    db_session.add_all(tied)
    db_session.flush()

    rows, total = list_actions(db_session, params=PageParams(limit=10, offset=0))
    assert total == 5
    ids = [row.id for row in rows]
    # Newest first: the service-created actions lead, the tied pair
    # closes the page in id order (the tiebreak makes the sort total).
    assert set(ids[:3]) == {planned_call.id, rejected.id, historical_planned.id}
    assert ids[3:] == sorted([tied[0].id, tied[1].id])
    page, total = list_actions(db_session, params=PageParams(limit=2, offset=3))
    assert total == 5
    assert [row.id for row in page] == ids[3:]

    rows, total = list_actions(
        db_session, params=PageParams(limit=10), status=ActionStatus.PLANNED
    )
    assert total == 2
    assert {row.id for row in rows} == {planned_call.id, historical_planned.id}
    rows, total = list_actions(
        db_session, params=PageParams(limit=10), decision=ActionDecision.REJECTED
    )
    assert total == 3
    rows, total = list_actions(
        db_session, params=PageParams(limit=10), action_type=ActionType.EMAIL
    )
    assert total == 1
    assert rows[0].id == historical_planned.id
    rows, total = list_actions(
        db_session,
        params=PageParams(limit=10),
        prediction_id=prospective_a.id,
    )
    assert total == 1
    assert rows[0].id == planned_call.id
    rows, total = list_actions(
        db_session, params=PageParams(limit=10), customer_id_ext="C-LA-B"
    )
    assert total == 1
    assert rows[0].id == rejected.id
    rows, total = list_actions(
        db_session, params=PageParams(limit=10), customer_id_ext="C-UNKNOWN"
    )
    assert (rows, total) == ([], 0)  # unknown ext: empty page, not an error
    rows, total = list_actions(
        db_session,
        params=PageParams(limit=10),
        data_origin=DataOrigin.HISTORICAL_TEST,
    )
    assert total == 1
    assert rows[0].id == historical_planned.id
    rows, total = list_actions(
        db_session,
        params=PageParams(limit=10),
        status=ActionStatus.PLANNED,
        data_origin=DataOrigin.HISTORICAL_TEST,
    )
    assert total == 1  # the join composes with the column filters
    rows, total = list_actions(
        db_session, params=PageParams(limit=10), data_origin=DataOrigin.PROSPECTIVE
    )
    assert total == 4


def test_patch_request_rejects_contextless_or_meaningless_bodies() -> None:
    with pytest.raises(ValidationError):  # no mutable field at all
        _patch_request(0)
    with pytest.raises(ValidationError):  # cancelling requires the reason
        _patch_request(0, status=ActionStatus.CANCELLED)
    with pytest.raises(ValidationError):  # failing requires the reason
        _patch_request(0, status=ActionStatus.FAILED)
    with pytest.raises(ValidationError):  # a reason without a status change
        _patch_request(0, status_reason="orphan")
    with pytest.raises(ValidationError):  # a naive deadline cannot hash stably
        _patch_request(0, notes="x", sla_due_at=datetime(2026, 7, 1))
    with pytest.raises(ValidationError):  # negative cost violates the CHECK
        _patch_request(0, notes="x", estimated_cost=Decimal("-0.01"))
    with pytest.raises(ValidationError):  # extra fields are forbidden
        _patch_request(0, notes="x", unexpected=1)
    with pytest.raises(ValidationError):  # direct never cites a suggestion
        _patch_request(
            0,
            decision=ActionDecision.DIRECT,
            suggestion={"source": "w", "suggested_action_type": ActionType.CALL},
        )
