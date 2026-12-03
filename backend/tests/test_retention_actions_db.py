"""retention_actions schema: catalog proofs and row behavior (issue #19).

Migration-level proofs read the database catalog (``pg_constraint``/
``pg_indexes``/``pg_trigger``/``pg_proc``), never the migration file
(lesson of PR #48: only the catalog proves a constraint exists).
Row behavior runs against a real Postgres (ADR-0012).
"""

import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.db.constraints import violated_constraint
from app.models import (
    ActionDecision,
    ActionEventType,
    ActionIdempotencyOperation,
    ActionStatus,
    ActionType,
    ChurnPrediction,
    Customer,
    DataOrigin,
    RetentionAction,
    RetentionActionEvent,
    RetentionActionIdempotency,
)
from app.models.base import Base
from tests.conftest import _alembic_config
from tests.test_batch_migration import (
    _constraint_names,
    _fk_delete_rules,
    _index_definition,
)
from tests.test_migrations import _table_names

PARENT = "0fc04b0925d0"
RETENTION_TABLES = {
    "retention_actions",
    "retention_action_events",
    "retention_action_idempotency",
}
TRIGGER_FUNCTION = "prevent_retention_action_event_mutation"
TRUNCATION_FUNCTION = "prevent_retention_action_event_truncation"
RETENTION_FKS = {
    "fk_retention_actions_prediction_id_churn_predictions",
    "fk_retention_actions_customer_id_customers",
    "fk_retention_action_events_action_id_retention_actions",
    "fk_retention_action_idempotency_action_id_retention_actions",
}


def test_retention_events_trigger_and_function_in_catalog(fresh_db_url: str) -> None:
    """Append-only enforcement is structural (ADR-0014 L19): the row-level
    mutation trigger and the statement-level TRUNCATE guard — with their
    plpgsql functions — exist in the catalog, not only in intent."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            triggers = {
                str(row[0])
                for row in connection.execute(
                    sa.text(
                        "SELECT tgname FROM pg_trigger"
                        " WHERE tgrelid = 'retention_action_events'::regclass"
                        " AND NOT tgisinternal"
                    )
                )
            }
            functions = {
                str(row[0])
                for row in connection.execute(
                    sa.text("SELECT proname FROM pg_proc WHERE proname = ANY(:names)"),
                    {"names": [TRIGGER_FUNCTION, TRUNCATION_FUNCTION]},
                )
            }
    finally:
        engine.dispose()
    assert triggers == {
        "retention_action_events_immutable",
        "retention_action_events_no_truncate",
    }
    assert functions == {TRIGGER_FUNCTION, TRUNCATION_FUNCTION}


def test_retention_schema_downgrades_to_parent(fresh_db_url: str) -> None:
    """Reversal is exact: the parent revision leaves no retention object
    behind — not the tables, not the trigger functions (the triggers die
    with their table)."""
    config = _alembic_config(fresh_db_url)
    command.upgrade(config, "head")
    assert RETENTION_TABLES <= _table_names(fresh_db_url)
    command.downgrade(config, PARENT)
    assert RETENTION_TABLES.isdisjoint(_table_names(fresh_db_url))
    engine = sa.create_engine(fresh_db_url)
    try:
        with engine.connect() as connection:
            leftovers = {
                str(row[0])
                for row in connection.execute(
                    sa.text("SELECT proname FROM pg_proc WHERE proname = ANY(:names)"),
                    {"names": [TRIGGER_FUNCTION, TRUNCATION_FUNCTION]},
                )
            }
    finally:
        engine.dispose()
    assert leftovers == set()


def test_retention_foreign_keys_restrict_delete(fresh_db_url: str) -> None:
    """Deletion never orphans history (ADR-0015): every retention FK is
    RESTRICT, verified by the catalog's delete rule, not by the file."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    rules = _fk_delete_rules(fresh_db_url)
    assert RETENTION_FKS <= rules.keys()
    assert all(rules[name] == "r" for name in RETENTION_FKS)


def test_retention_enum_checks_are_per_column(fresh_db_url: str) -> None:
    """Every enum column carries its own CHECK (lesson of PR #48:
    ``retention_actions`` holds two columns of the ``action_type`` domain
    — ``action_type`` and ``suggested_action_type`` — and the CHECK name
    must be per column)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    actions = _constraint_names(fresh_db_url, "retention_actions", "c")
    assert {
        "ck_retention_actions_action_type",
        "ck_retention_actions_suggested_action_type",
        "ck_retention_actions_status",
        "ck_retention_actions_decision",
    } <= actions
    assert {
        "ck_retention_action_events_event_type",
        "ck_retention_action_events_payload_object_limit",
        "ck_retention_action_events_actor_non_empty",
    } <= _constraint_names(fresh_db_url, "retention_action_events", "c")
    assert {
        "ck_retention_action_idempotency_operation",
        "ck_retention_action_idempotency_payload_sha256_hex",
    } <= _constraint_names(fresh_db_url, "retention_action_idempotency", "c")


def test_retention_action_idempotency_key_unique_in_catalog(fresh_db_url: str) -> None:
    """The key's unique constraint is named and real: the follow-up
    service resolves the concurrent first-write race by reading the
    driver-reported name (ADR-0014)."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    assert "uq_retention_action_idempotency_key" in _constraint_names(
        fresh_db_url, "retention_action_idempotency", "u"
    )


def test_retention_listing_index_is_descending(fresh_db_url: str) -> None:
    """Listing order (follow-up PR): newest first — the ``DESC`` on
    ``created_at`` is part of the catalog definition, not assumed."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    definition = _index_definition(fresh_db_url, "ix_retention_actions_created_at")
    assert "created_at" in definition
    assert "DESC" in definition


def test_model_declares_exactly_the_catalog_checks(fresh_db_url: str) -> None:
    """The ORM metadata mirrors the migration's named CHECKs, both ways.
    The ``alembic check`` gate does not compare CHECK constraints
    (verified: removing one from the model passes the gate), so this
    parity is what keeps a future autogenerate from dropping one."""
    command.upgrade(_alembic_config(fresh_db_url), "head")
    engine = sa.create_engine(fresh_db_url)
    try:
        for table_name in (
            "retention_actions",
            "retention_action_events",
            "retention_action_idempotency",
        ):
            table = Base.metadata.tables[table_name]
            model_checks = {
                str(constraint.name)
                for constraint in table.constraints
                if isinstance(constraint, sa.CheckConstraint)
            }
            assert model_checks == _constraint_names(fresh_db_url, table_name, "c"), (
                table_name
            )
    finally:
        engine.dispose()


SCORE_AT = datetime(2026, 1, 1, tzinfo=UTC)
EXECUTED_AT = datetime(2026, 1, 5, tzinfo=UTC)


def _customer(session: Session, ext_id: str) -> Customer:
    customer = Customer(customer_id_ext=ext_id)
    session.add(customer)
    session.flush()
    return customer


def _prediction(session: Session, customer_id: uuid.UUID) -> ChurnPrediction:
    prediction = ChurnPrediction(
        customer_id=customer_id,
        model_version="v1",
        churn_probability=0.5,
        decision_threshold=0.34,
        risk_band="high",
        factors={"method": "linear"},
        feature_snapshot={"tenure": 12},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=DataOrigin.PROSPECTIVE,
        score_at=SCORE_AT,
    )
    session.add(prediction)
    session.flush()
    return prediction


def _action(
    prediction_id: uuid.UUID, customer_id: uuid.UUID, **overrides: object
) -> RetentionAction:
    """A valid executable action: direct, planned call owned by ops."""
    action = RetentionAction(
        prediction_id=prediction_id,
        customer_id=customer_id,
        decision=ActionDecision.DIRECT,
        action_type=ActionType.CALL,
        status=ActionStatus.PLANNED,
        owner="ops",
        created_by="ana",
        updated_by="ana",
    )
    for key, value in overrides.items():
        setattr(action, key, value)
    return action


def _event(action_id: uuid.UUID, **overrides: object) -> RetentionActionEvent:
    event = RetentionActionEvent(
        action_id=action_id,
        event_type=ActionEventType.CREATED,
        payload={"decision": "direct"},
        actor="ana",
    )
    for key, value in overrides.items():
        setattr(event, key, value)
    return event


def _registration(
    action_id: uuid.UUID, key: str, **overrides: object
) -> RetentionActionIdempotency:
    registration = RetentionActionIdempotency(
        action_id=action_id,
        idempotency_key=key,
        operation=ActionIdempotencyOperation.CREATE,
        payload_sha256="c" * 64,
    )
    for field, value in overrides.items():
        setattr(registration, field, value)
    return registration


def _mutation_rejected(session: Session, statement: str, event_id: uuid.UUID) -> None:
    """Run a history mutation inside a savepoint; the trigger must raise."""
    nested = session.begin_nested()
    try:
        session.execute(sa.text(statement), {"id": event_id})
    except ProgrammingError:
        nested.rollback()
    else:
        nested.commit()
        pytest.fail(f"mutation accepted: {statement}")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"status": None}, id="executable-without-status"),
        pytest.param(
            {
                "decision": ActionDecision.REJECTED,
                "action_type": ActionType.EMAIL,
                "status": None,
                "owner": None,
            },
            id="rejected-with-action",
        ),
    ],
)
def test_decision_action_bundle_rejects_mismatched_shapes(
    db_session: Session, overrides: dict[str, object]
) -> None:
    customer = _customer(db_session, "C-DAB")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id, **overrides))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_every_valid_decision_shape_is_accepted(db_session: Session) -> None:
    """The five shapes the API produces all persist: executable direct,
    rejected with reason and provenance, accepted with provenance and
    cost, a failed plan_change, and a bare manual_review (issue #19)."""
    first_customer = _customer(db_session, "C-VAL1")
    first = _prediction(db_session, first_customer.id)
    second_customer = _customer(db_session, "C-VAL2")
    second = _prediction(db_session, second_customer.id)
    third_customer = _customer(db_session, "C-VAL3")
    third = _prediction(db_session, third_customer.id)
    db_session.add(_action(first.id, first_customer.id))
    db_session.add(
        _action(
            first.id,
            first_customer.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            status=None,
            owner=None,
            decision_reason="customer already churned",
            suggestion_source="challenger",
            suggested_action_type=ActionType.EMAIL,
        )
    )
    db_session.add(
        _action(
            second.id,
            second_customer.id,
            decision=ActionDecision.ACCEPTED,
            suggestion_source="challenger",
            suggested_action_type=ActionType.EMAIL,
            estimated_cost=Decimal("19.90"),
        )
    )
    db_session.add(
        _action(
            third.id,
            third_customer.id,
            action_type=ActionType.PLAN_CHANGE,
            status=ActionStatus.FAILED,
        )
    )
    db_session.add(
        _action(
            second.id,
            second_customer.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            status=None,
            owner=None,
        )
    )
    db_session.flush()


@pytest.mark.parametrize("reason", [None, "   "])
def test_rejection_requires_reason(db_session: Session, reason: str | None) -> None:
    customer = _customer(db_session, "C-RR")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            status=None,
            owner=None,
            decision_reason=reason,
            suggestion_source="challenger",
            suggested_action_type=ActionType.EMAIL,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_rejected_with_reason_accepted(db_session: Session) -> None:
    customer = _customer(db_session, "C-RW")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            status=None,
            owner=None,
            decision_reason="not worth the call",
            suggestion_source="challenger",
            suggested_action_type=ActionType.EMAIL,
        )
    )
    db_session.flush()


def test_rejected_without_provenance_accepted(db_session: Session) -> None:
    """Provenance is optional for rejections: a case with no suggestion
    behind it can still be closed as rejected — only accepted/adjusted
    demand a cited suggestion (decision of 2026-12-03)."""
    customer = _customer(db_session, "C-RN")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            status=None,
            owner=None,
            decision_reason="customer unreachable",
        )
    )
    db_session.flush()


def test_rejected_suggestion_pair_travels_together(db_session: Session) -> None:
    """When a rejection cites a suggestion, the citation is complete:
    half-provenance (source without type) is rejected by the bundle."""
    customer = _customer(db_session, "C-RP")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            decision=ActionDecision.REJECTED,
            action_type=None,
            status=None,
            owner=None,
            decision_reason="not worth the call",
            suggestion_source="challenger",
            suggested_action_type=None,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_manual_review_without_suggestion_can_be_rejected(
    db_session: Session,
) -> None:
    """The transition the previous bundle blocked: park a case for review
    with no suggestion behind it, then close it as rejected in ONE
    statement (transitions are single-UPDATE — contract for the service
    of the follow-up PR)."""
    customer = _customer(db_session, "C-MRR")
    prediction = _prediction(db_session, customer.id)
    action = _action(
        prediction.id,
        customer.id,
        decision=ActionDecision.MANUAL_REVIEW,
        action_type=None,
        status=None,
        owner=None,
    )
    db_session.add(action)
    db_session.flush()
    action.decision = ActionDecision.REJECTED
    action.decision_reason = "no retention worth attempting"
    db_session.flush()


@pytest.mark.parametrize("owner", [None, "   "])
def test_executable_action_requires_owner(
    db_session: Session, owner: str | None
) -> None:
    customer = _customer(db_session, "C-OW")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id, owner=owner))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_executed_at_with_open_status_rejected(db_session: Session) -> None:
    customer = _customer(db_session, "C-EA")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id, executed_at=EXECUTED_AT))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_executed_at_with_done_accepted(db_session: Session) -> None:
    customer = _customer(db_session, "C-ED")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            status=ActionStatus.DONE,
            executed_at=EXECUTED_AT,
        )
    )
    db_session.flush()


def test_direct_decision_cannot_cite_a_suggestion(db_session: Session) -> None:
    customer = _customer(db_session, "C-DS")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            suggestion_source="challenger",
            suggested_action_type=ActionType.EMAIL,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_accepted_decision_requires_provenance(db_session: Session) -> None:
    customer = _customer(db_session, "C-AP")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(prediction.id, customer.id, decision=ActionDecision.ACCEPTED)
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


@pytest.mark.parametrize("suggested", [None, ActionType.EMAIL])
def test_manual_review_suggestion_pair_travels_together(
    db_session: Session, suggested: ActionType | None
) -> None:
    """manual_review may or may not have received a suggestion, but the
    pair cannot be half-answered."""
    customer = _customer(db_session, "C-MR")
    prediction = _prediction(db_session, customer.id)
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            decision=ActionDecision.MANUAL_REVIEW,
            action_type=None,
            status=None,
            owner=None,
            suggestion_source=None if suggested is None else "challenger",
            suggested_action_type=suggested,
        )
    )
    db_session.flush()


def test_negative_estimated_cost_rejected(db_session: Session) -> None:
    customer = _customer(db_session, "C-EC")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id, estimated_cost=Decimal("-1.00")))
    with pytest.raises(IntegrityError):
        db_session.flush()


@pytest.mark.parametrize("field", ["created_by", "updated_by"])
@pytest.mark.parametrize("value", ["", "   "])
def test_author_field_must_be_non_empty(
    db_session: Session, field: str, value: str
) -> None:
    customer = _customer(db_session, "C-AU")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id, **{field: value}))
    with pytest.raises(IntegrityError):
        db_session.flush()


@pytest.mark.parametrize("bytes_count", [20000, 12000])
def test_event_payload_over_limit_rejected(
    db_session: Session, bytes_count: int
) -> None:
    customer = _customer(db_session, "C-EV")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    # Random hex stays incompressible, so the limit applies either way
    # (lesson of issue #7). The smaller blob (24 KB when hexed) pins the
    # boundary at 16 KB — a relaxed 32 KB limit would accept it.
    db_session.add(_event(action.id, payload={"blob": os.urandom(bytes_count).hex()}))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_small_event_payload_accepted(db_session: Session) -> None:
    customer = _customer(db_session, "C-SP")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    db_session.add(_event(action.id))
    db_session.flush()


@pytest.mark.parametrize("actor", [None, "   "])
def test_event_actor_must_be_non_empty(db_session: Session, actor: str | None) -> None:
    customer = _customer(db_session, "C-AC")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    db_session.add(_event(action.id, actor=actor))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_column_defaults_are_served_by_the_database(db_session: Session) -> None:
    """``version`` starts at 0 and timestamps come from ``now()``:
    server-side defaults, not client-side conventions."""
    customer = _customer(db_session, "C-DEF")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    event = _event(action.id)
    db_session.add(event)
    db_session.flush()
    assert action.version == 0
    assert action.created_at is not None
    assert action.updated_at is not None
    assert action.created_at <= action.updated_at
    assert action.created_at.tzinfo is not None
    assert event.created_at is not None
    assert event.created_at.tzinfo is not None


def test_events_reject_update_and_delete_but_accept_appends(
    db_session: Session,
) -> None:
    """Append-only is structural (ADR-0014 L19): the migration trigger
    raises on every mutation, while multiple inserts — the append path —
    keep working."""
    customer = _customer(db_session, "C-IM")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    first = _event(action.id)
    second = _event(
        action.id,
        event_type=ActionEventType.STATUS_CHANGED,
        payload={"status": "done"},
        actor="bob",
    )
    third = _event(
        action.id,
        event_type=ActionEventType.UPDATED,
        payload={"notes": "called"},
        actor="carol",
    )
    db_session.add_all([first, second, third])
    db_session.flush()
    count = db_session.scalar(
        sa.select(sa.func.count()).select_from(RetentionActionEvent)
    )
    assert count == 3
    _mutation_rejected(
        db_session,
        "UPDATE retention_action_events SET actor = 'x' WHERE id = :id",
        first.id,
    )
    _mutation_rejected(
        db_session, "DELETE FROM retention_action_events WHERE id = :id", second.id
    )


def test_events_reject_truncate(db_session: Session) -> None:
    """TRUNCATE never fires row-level triggers: the statement-level guard
    is what keeps the append-only promise complete against the one silent
    path a row trigger cannot see."""
    nested = db_session.begin_nested()
    try:
        db_session.execute(sa.text("TRUNCATE retention_action_events"))
    except ProgrammingError:
        nested.rollback()
    else:
        nested.commit()
        pytest.fail("TRUNCATE accepted on retention_action_events")


def test_prediction_delete_restricted_by_retention_action(
    db_session: Session,
) -> None:
    customer = _customer(db_session, "C-DEL")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id))
    db_session.flush()
    db_session.delete(prediction)
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_second_open_action_for_same_prediction_rejected(
    db_session: Session,
) -> None:
    customer = _customer(db_session, "C-2A")
    prediction = _prediction(db_session, customer.id)
    db_session.add(_action(prediction.id, customer.id))
    db_session.flush()
    db_session.add(_action(prediction.id, customer.id, action_type=ActionType.EMAIL))
    with pytest.raises(IntegrityError) as exc_info:
        db_session.flush()
    assert violated_constraint(exc_info.value) == "uq_retention_actions_open"


def test_new_open_action_allowed_once_previous_is_closed(
    db_session: Session,
) -> None:
    """The partial index only guards open (planned) rows: a closed action
    frees the prediction for a new planned one, and two closed rows (one
    done, one cancelled) for the same prediction coexist."""
    customer = _customer(db_session, "C-OP")
    prediction = _prediction(db_session, customer.id)
    first = _action(prediction.id, customer.id)
    db_session.add(first)
    db_session.flush()
    first.status = ActionStatus.DONE
    db_session.flush()
    db_session.add(_action(prediction.id, customer.id, action_type=ActionType.EMAIL))
    db_session.flush()
    db_session.add(
        _action(
            prediction.id,
            customer.id,
            action_type=ActionType.OFFER_DISCOUNT,
            status=ActionStatus.CANCELLED,
        )
    )
    db_session.flush()


def test_open_actions_are_scoped_per_prediction(db_session: Session) -> None:
    first_customer = _customer(db_session, "C-2P1")
    first = _prediction(db_session, first_customer.id)
    second_customer = _customer(db_session, "C-2P2")
    second = _prediction(db_session, second_customer.id)
    db_session.add(_action(first.id, first_customer.id))
    db_session.add(_action(second.id, second_customer.id))
    db_session.flush()


def test_retention_idempotency_key_unique_with_named_constraint(
    db_session: Session,
) -> None:
    customer = _customer(db_session, "C-IDK")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    db_session.add(_registration(action.id, "key-1"))
    db_session.flush()
    db_session.add(
        _registration(action.id, "key-1", operation=ActionIdempotencyOperation.UPDATE)
    )
    with pytest.raises(IntegrityError) as exc_info:
        db_session.flush()
    assert violated_constraint(exc_info.value) == "uq_retention_action_idempotency_key"


@pytest.mark.parametrize("digest", ["xyz", "A" * 64, "a" * 63])
def test_retention_payload_sha256_must_be_hex64(
    db_session: Session, digest: str
) -> None:
    customer = _customer(db_session, "C-IDD")
    prediction = _prediction(db_session, customer.id)
    action = _action(prediction.id, customer.id)
    db_session.add(action)
    db_session.flush()
    db_session.add(_registration(action.id, "key-1", payload_sha256=digest))
    with pytest.raises(IntegrityError):
        db_session.flush()
