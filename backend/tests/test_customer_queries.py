"""Customer query proofs against real PostgreSQL (issue #24).

Real schema built by the migration, seeded ONLY through the real
services (``register_customer``/``record_prediction``/
``upsert_service_snapshot``/``create_action``), no ORM mocks — the same
standard as the outcome service proofs (issue #10). Every proof names
the behavior it pins, not the mechanism; the HTTP layer (routes and the
N+1 instrument) arrives with the next PR of the issue.
"""

import uuid
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ActionDecision,
    ActionType,
    ChurnPrediction,
    DataOrigin,
    JsonValue,
    RetentionAction,
)
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.schemas.customer import CustomerDetail
from app.schemas.explanation import FACTORS_SCHEMA_VERSION, LocalExplanation
from app.schemas.pagination import PageParams
from app.schemas.retention_action import RetentionActionCreateRequest
from app.services.actions import create_action
from app.services.customer_queries import (
    get_customer_detail,
    list_customers,
)
from app.services.customers import register_customer, upsert_service_snapshot
from app.services.errors import CustomerNotFoundError
from app.services.predictions import record_prediction
from tests.conftest import SCORE_BASE

# The snapshot attributes as the CSV import writes them: the 19 serving
# contract features (ADR-0013) with contract-typed values — numbers as
# numbers, strings as strings, no booleans.
_ATTRIBUTES: dict[str, JsonValue] = {
    "gender": "Female",
    "SeniorCitizen": 0,
    "Partner": "Yes",
    "Dependents": "No",
    "tenure": 12,
    "PhoneService": "Yes",
    "MultipleLines": "No",
    "InternetService": "Fiber optic",
    "OnlineSecurity": "No",
    "OnlineBackup": "Yes",
    "DeviceProtection": "No",
    "TechSupport": "No",
    "StreamingTV": "Yes",
    "StreamingMovies": "No",
    "Contract": "Month-to-month",
    "PaperlessBilling": "Yes",
    "PaymentMethod": "Electronic check",
    "MonthlyCharges": 89.5,
    "TotalCharges": 1074.0,
}


def _factors(model_version: str, marker: float) -> dict[str, JsonValue]:
    """A valid explanation payload, identifiable by its output value."""
    return {
        "schema_version": FACTORS_SCHEMA_VERSION,
        "method": "linear",
        "unit": "log_odds",
        "model_version": model_version,
        "base_value": -2.0,
        "output_value": marker,
        "top_k": 2,
        "factors": [
            {"feature": "tenure", "value": 12, "contribution": 0.4},
            {
                "feature": "Contract",
                "value": "Month-to-month",
                "contribution": -0.1,
            },
        ],
        "interpretation_note": "test note",
    }


def _record(
    session: Session,
    customer_id: uuid.UUID | None,
    *,
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
    score_at: datetime = SCORE_BASE,
    risk_band: str = "high",
    churn_probability: float = 0.8,
    marker: float = 1.0,
    model_version: str = "v1",
) -> ChurnPrediction:
    """A prediction as the writers stamp it: the outcome window only on
    prospective rows (issue #10), the sandbox never current (issue #7)."""
    window_start: datetime | None = None
    window_end: datetime | None = None
    if origin is DataOrigin.PROSPECTIVE:
        window_start = score_at
        window_end = score_at + timedelta(days=90)
    return record_prediction(
        session,
        customer_id=customer_id,
        batch_id=None,
        model_version=model_version,
        churn_probability=churn_probability,
        decision_threshold=0.34,
        risk_band=risk_band,
        factors=_factors(model_version, marker),
        feature_snapshot={"tenure": 12},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=origin,
        score_at=score_at,
        outcome_window_start=window_start,
        outcome_window_end=window_end,
    )


def _snapshot(
    session: Session,
    customer_id: uuid.UUID,
    *,
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
) -> None:
    upsert_service_snapshot(
        session,
        customer_id=customer_id,
        data_origin=origin,
        service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
        attributes=dict(_ATTRIBUTES),
    )


def _action(session: Session, prediction_id: uuid.UUID, key: str) -> None:
    create_action(
        session,
        RetentionActionCreateRequest(
            prediction_id=prediction_id,
            decision=ActionDecision.DIRECT,
            action_type=ActionType.CALL,
            owner="seeder",
            created_by="seeder",
        ),
        idempotency_key=key,
    )


def _detail(
    session: Session,
    customer_id_ext: str,
    *,
    timeline_limit: int = 10,
    actions_limit: int = 10,
) -> CustomerDetail:
    return get_customer_detail(
        session,
        customer_id_ext=customer_id_ext,
        timeline_limit=timeline_limit,
        actions_limit=actions_limit,
    )


def _ordered_history(rows: list[ChurnPrediction]) -> list[ChurnPrediction]:
    """``(data_origin ASC, score_at DESC, id ASC)`` as the SQL renders it:
    pre-sort by the ascending tie-break, then stable-sort by the leading
    keys with the timestamp negated for DESC."""
    return sorted(
        sorted(rows, key=lambda row: row.id),
        key=lambda row: (row.data_origin.value, -row.score_at.timestamp()),
    )


def _ordered_actions(rows: list[RetentionAction]) -> list[RetentionAction]:
    """``(created_at DESC, id ASC)``: pre-sort by the ascending tie-break,
    then stable-sort DESC."""
    return sorted(
        sorted(rows, key=lambda row: row.id),
        key=lambda row: row.created_at,
        reverse=True,
    )


# ---------------------------------------------------------------------------
# The list (page params, stable ordering, search, band filter, item shape)
# ---------------------------------------------------------------------------


def test_list_customers_paginates_with_total(db_session: Session) -> None:
    for index in range(5):
        register_customer(db_session, f"pf-page-{index:02d}")
    first, total = list_customers(db_session, params=PageParams(limit=2))
    assert total == 5
    assert [item.customer_id_ext for item in first] == ["pf-page-00", "pf-page-01"]
    assert first[0].created_at is not None
    last, total_last = list_customers(db_session, params=PageParams(limit=2, offset=4))
    assert [item.customer_id_ext for item in last] == ["pf-page-04"]
    assert total_last == 5
    beyond, total_beyond = list_customers(
        db_session, params=PageParams(limit=2, offset=10)
    )
    assert beyond == []
    assert total_beyond == 5


def test_list_customers_pages_walk_without_gaps(db_session: Session) -> None:
    # Seeded out of order on purpose: the walk must still come out sorted.
    exts = [
        "pf-walk-e",
        "pf-walk-a",
        "pf-walk-c",
        "pf-walk-b",
        "pf-walk-d",
        "pf-walk-g",
        "pf-walk-f",
    ]
    for ext in exts:
        register_customer(db_session, ext)
    collected: list[str] = []
    offset = 0
    total = -1
    while True:
        items, total = list_customers(
            db_session, params=PageParams(limit=3, offset=offset)
        )
        if not items:
            break
        collected.extend(item.customer_id_ext for item in items)
        offset += 3
    assert total == 7
    assert len(collected) == 7  # seven distinct exts: no repeats, no gaps
    assert set(collected) == set(exts)
    assert collected == sorted(collected)  # stable order across pages


def test_list_customers_search_is_case_insensitive_prefix(
    db_session: Session,
) -> None:
    register_customer(db_session, "pf-srch-ABC-1")
    register_customer(db_session, "PF-SRCH-abc-2")
    register_customer(db_session, "pf-srch-XYZ")
    found, total = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext="pf-srch-ab"
    )
    assert total == 2
    assert {item.customer_id_ext for item in found} == {
        "pf-srch-ABC-1",
        "PF-SRCH-abc-2",
    }
    # The term is trimmed like every other text filter of the API.
    trimmed, _ = list_customers(
        db_session,
        params=PageParams(limit=10),
        customer_id_ext="  pf-srch-ab  ",
    )
    assert {item.customer_id_ext for item in trimmed} == {
        "pf-srch-ABC-1",
        "PF-SRCH-abc-2",
    }
    # A longer prefix narrows: search answers "starts with", not "contains".
    exact, total_exact = list_customers(
        db_session,
        params=PageParams(limit=10),
        customer_id_ext="PF-SRCH-abc-2",
    )
    assert total_exact == 1
    assert [item.customer_id_ext for item in exact] == ["PF-SRCH-abc-2"]


def test_list_customers_search_treats_wildcards_literally(
    db_session: Session,
) -> None:
    register_customer(db_session, "pf-wac_1")  # the underscore is literal
    register_customer(db_session, "pf-wacb1")  # would match `pf-wac_1%` wild
    register_customer(db_session, "pf-pct-50%")  # the percent is literal
    register_customer(db_session, "pf-pct-50X")  # would match `pf-pct-50%%`
    underscore, _ = list_customers(
        db_session,
        params=PageParams(limit=10),
        customer_id_ext="pf-wac_1",
    )
    assert [item.customer_id_ext for item in underscore] == ["pf-wac_1"]
    percent, _ = list_customers(
        db_session,
        params=PageParams(limit=10),
        customer_id_ext="pf-pct-50%",
    )
    assert [item.customer_id_ext for item in percent] == ["pf-pct-50%"]
    # A bare wildcard term is a literal too: no customer starts with '%'.
    wildcard, total_wildcard = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext="%"
    )
    assert (wildcard, total_wildcard) == ([], 0)


def test_list_customers_unknown_and_empty_search_match_nothing(
    db_session: Session,
) -> None:
    register_customer(db_session, "pf-none-1")
    unknown, total = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext="pf-zzz"
    )
    assert (unknown, total) == ([], 0)
    # An empty term cannot match any customer: exts are stored trimmed and
    # non-empty, so the empty page is the exact semantics (not match-all).
    empty, total_empty = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext=""
    )
    assert (empty, total_empty) == ([], 0)
    blank, total_blank = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext="   "
    )
    assert (blank, total_blank) == ([], 0)


def test_list_customers_risk_band_matches_any_current_origin(
    db_session: Session,
) -> None:
    high = register_customer(db_session, "pf-band-high")
    _record(db_session, high.id, risk_band="high", marker=1.1)
    low = register_customer(db_session, "pf-band-low")
    _record(db_session, low.id, risk_band="low", marker=1.2)
    register_customer(db_session, "pf-band-none")
    both = register_customer(db_session, "pf-band-both")
    _record(db_session, both.id, origin=DataOrigin.PROSPECTIVE, marker=1.3)
    _record(
        db_session,
        both.id,
        origin=DataOrigin.HISTORICAL_TEST,
        risk_band="low",
        marker=1.4,
    )
    highs, total_highs = list_customers(
        db_session, params=PageParams(limit=10), risk_band="high"
    )
    assert total_highs == 2
    assert {item.customer_id_ext for item in highs} == {
        "pf-band-high",
        "pf-band-both",
    }
    lows, total_lows = list_customers(
        db_session, params=PageParams(limit=10), risk_band="low"
    )
    assert total_lows == 2
    assert {item.customer_id_ext for item in lows} == {
        "pf-band-low",
        "pf-band-both",
    }
    # The customer without predictions never matches any band.
    plain, _ = list_customers(db_session, params=PageParams(limit=10), risk_band="high")
    assert "pf-band-none" not in {item.customer_id_ext for item in plain}


def test_list_customers_combines_search_and_risk_band(
    db_session: Session,
) -> None:
    # Filters compose: neither the prefix nor the band may be dropped by
    # the other. Each filter alone matches a different, larger set, so a
    # combined total of 1 pins the composition (not a substitution).
    high = register_customer(db_session, "pf-comb-h")
    _record(db_session, high.id, risk_band="high", marker=3.1)
    low = register_customer(db_session, "pf-comb-l")
    _record(db_session, low.id, risk_band="low", marker=3.2)
    other = register_customer(db_session, "pf-other-h")
    _record(db_session, other.id, risk_band="high", marker=3.3)
    combined, total = list_customers(
        db_session,
        params=PageParams(limit=10),
        customer_id_ext="pf-comb",
        risk_band="high",
    )
    assert total == 1
    assert [item.customer_id_ext for item in combined] == ["pf-comb-h"]
    _, total_search = list_customers(
        db_session, params=PageParams(limit=10), customer_id_ext="pf-comb"
    )
    assert total_search == 2
    _, total_band = list_customers(
        db_session, params=PageParams(limit=10), risk_band="high"
    )
    assert total_band == 2


def test_list_customers_item_lists_one_entry_per_origin(
    db_session: Session,
) -> None:
    single = register_customer(db_session, "pf-orig-single")
    _record(db_session, single.id, marker=2.1)
    multi = register_customer(db_session, "pf-orig-multi")
    _record(db_session, multi.id, origin=DataOrigin.PROSPECTIVE, marker=2.2)
    _record(db_session, multi.id, origin=DataOrigin.HISTORICAL_TEST, marker=2.3)
    register_customer(db_session, "pf-orig-empty")
    items, total = list_customers(db_session, params=PageParams(limit=10))
    assert total == 3
    by_ext = {item.customer_id_ext: item for item in items}
    # One entry per origin (ADR-0015), deterministic within the customer.
    assert [p.data_origin for p in by_ext["pf-orig-single"].current_predictions] == [
        DataOrigin.PROSPECTIVE
    ]
    assert [p.data_origin for p in by_ext["pf-orig-multi"].current_predictions] == [
        DataOrigin.HISTORICAL_TEST,
        DataOrigin.PROSPECTIVE,
    ]
    assert all(
        isinstance(p.prediction_id, uuid.UUID)
        for item in items
        for p in item.current_predictions
    )
    # A customer without predictions is an item with an empty list — the
    # common demo case, not an omission.
    assert by_ext["pf-orig-empty"].current_predictions == []


def test_list_customers_never_lists_sandbox(db_session: Session) -> None:
    identified = register_customer(db_session, "pf-sandbox-known")
    _record(db_session, identified.id, marker=3.1)
    _record(db_session, None, marker=3.2)  # anonymous sandbox prediction
    items, total = list_customers(db_session, params=PageParams(limit=10))
    assert total == 1
    assert [item.customer_id_ext for item in items] == ["pf-sandbox-known"]
    assert all(
        p.customer_id_ext == "pf-sandbox-known"
        for item in items
        for p in item.current_predictions
    )


# ---------------------------------------------------------------------------
# The 360 view (sections, snapshots, timeline, actions, 404)
# ---------------------------------------------------------------------------


def test_get_customer_detail_returns_all_sections(db_session: Session) -> None:
    customer = register_customer(db_session, "pf-detail-full")
    _snapshot(db_session, customer.id)
    prediction = _record(db_session, customer.id, marker=4.1)
    _action(db_session, prediction.id, key="pf-detail-action-1")
    detail = _detail(db_session, "pf-detail-full")
    assert detail.customer_id_ext == "pf-detail-full"
    assert detail.created_at == customer.created_at
    assert [snap.data_origin for snap in detail.services] == [DataOrigin.PROSPECTIVE]
    assert detail.services[0].attributes == _ATTRIBUTES  # the 19 features
    assert [p.prediction_id for p in detail.current_predictions] == [prediction.id]
    current = detail.current_predictions[0]
    assert current.customer_id_ext == "pf-detail-full"
    assert current.is_current is True
    assert current.churn_probability == 0.8
    assert current.risk_band == "high"
    assert current.outcome.actual_churn is None  # born censored
    assert current.outcome.outcome_version == 0
    assert detail.timeline_total == 1
    assert len(detail.timeline) == 1
    entry = detail.timeline[0]
    assert entry.prediction_id == prediction.id
    assert entry.factors == LocalExplanation.model_validate(_factors("v1", 4.1))
    assert entry.outcome_window_start == entry.score_at
    assert entry.outcome_window_end == entry.score_at + timedelta(days=90)
    assert len(detail.actions) == 1
    assert detail.actions[0].decision == ActionDecision.DIRECT
    assert detail.actions[0].status is not None


def test_get_customer_detail_shows_only_current_snapshot_per_origin(
    db_session: Session,
) -> None:
    customer = register_customer(db_session, "pf-snap-current")
    _snapshot(db_session, customer.id)  # superseded by the re-upsert below
    _snapshot(db_session, customer.id)  # the current prospective snapshot
    _snapshot(db_session, customer.id, origin=DataOrigin.HISTORICAL_TEST)
    detail = _detail(db_session, "pf-snap-current")
    # One CURRENT snapshot per (customer, origin): the closed one is gone,
    # the other origin keeps its own currency (ADR-0015).
    assert [snap.data_origin for snap in detail.services] == [
        DataOrigin.HISTORICAL_TEST,
        DataOrigin.PROSPECTIVE,
    ]
    assert len({snap.valid_from for snap in detail.services}) == 2


def test_get_customer_detail_unknown_raises_customer_not_found(
    db_session: Session,
) -> None:
    with pytest.raises(CustomerNotFoundError) as excinfo:
        _detail(db_session, "pf-unknown-404")
    assert excinfo.value.status_code == 404
    assert excinfo.value.code == "customer_not_found"


def test_get_customer_detail_matches_trimmed_identity_exactly(
    db_session: Session,
) -> None:
    register_customer(db_session, "pf-trim-me")
    register_customer(db_session, "pf-trim-me-x")  # must NOT be matched
    detail = _detail(db_session, "  pf-trim-me  ")
    assert detail.customer_id_ext == "pf-trim-me"


def test_get_customer_detail_identity_is_case_sensitive(
    db_session: Session,
) -> None:
    # The external identity is case-sensitive: the UNIQUE constraint stores
    # both casings as distinct rows, so only the exact casing may resolve
    # the 360 view. The list search is the fuzzy entry point; the detail
    # lookup is the exact one — a case-insensitive lookup would return an
    # arbitrary row between two case variants.
    register_customer(db_session, "PF-CASE-1")
    with pytest.raises(CustomerNotFoundError):
        _detail(db_session, "pf-case-1")


def test_get_customer_detail_all_sections_optional(db_session: Session) -> None:
    register_customer(db_session, "pf-bare-customer")
    detail = _detail(db_session, "pf-bare-customer")
    assert detail.services == []
    assert detail.current_predictions == []
    assert detail.timeline == []
    assert detail.timeline_total == 0
    assert detail.actions == []


def test_get_customer_detail_timeline_is_bounded_and_ordered(
    db_session: Session,
) -> None:
    customer = register_customer(db_session, "pf-timeline-vol")
    seeded: list[ChurnPrediction] = []
    for index in range(25):
        seeded.append(
            _record(
                db_session,
                customer.id,
                origin=DataOrigin.PROSPECTIVE,
                score_at=SCORE_BASE + timedelta(minutes=index),
                marker=10.0 + index,
            )
        )
    for index in range(5):
        seeded.append(
            _record(
                db_session,
                customer.id,
                origin=DataOrigin.HISTORICAL_TEST,
                score_at=SCORE_BASE + timedelta(hours=index),
                marker=40.0 + index,
            )
        )
    detail = _detail(db_session, "pf-timeline-vol", timeline_limit=10)
    assert detail.timeline_total == 30  # the complete history size
    assert len(detail.timeline) == 10  # the served window only
    expected_page = _ordered_history(seeded)[:10]
    assert [entry.prediction_id for entry in detail.timeline] == [
        row.id for row in expected_page
    ]
    # Every entry is projected with the customer's external identity —
    # never an anonymous one.
    assert all(entry.customer_id_ext == "pf-timeline-vol" for entry in detail.timeline)
    assert [(entry.data_origin, entry.score_at) for entry in detail.timeline] == [
        (row.data_origin, row.score_at) for row in expected_page
    ]
    seeded_by_id = {row.id: row for row in seeded}
    for entry in detail.timeline:
        # Faithful to the exact seeded row: a factors payload of any other
        # row (or a dropped field) fails the round-trip comparison.
        assert entry.factors == LocalExplanation.model_validate(
            seeded_by_id[entry.prediction_id].factors
        )
        if entry.data_origin is DataOrigin.PROSPECTIVE:
            assert entry.outcome_window_start == entry.score_at
            assert entry.outcome_window_end == entry.score_at + timedelta(days=90)
        else:
            # historical_test carries no window: historical labelling is
            # never presented as prospective follow-up (ADR-0009).
            assert entry.outcome_window_start is None
            assert entry.outcome_window_end is None
    # Currency stays per origin under volume (ADR-0015): the last row of
    # each origin is current, and the view lists both explicitly.
    assert [p.data_origin for p in detail.current_predictions] == [
        DataOrigin.HISTORICAL_TEST,
        DataOrigin.PROSPECTIVE,
    ]
    assert all(p.is_current for p in detail.current_predictions)


def test_get_customer_detail_actions_bounded_and_newest_first(
    db_session: Session,
) -> None:
    customer = register_customer(db_session, "pf-actions-3")
    # One open (planned) action per prediction (partial unique index), so
    # three actions for this customer need three predictions of theirs.
    for index in range(3):
        prediction = _record(
            db_session,
            customer.id,
            score_at=SCORE_BASE + timedelta(minutes=index),
            marker=5.1 + index,
        )
        _action(db_session, prediction.id, key=f"pf-actions-key-{index}")
    # Clock control: the seeding services commit inside the outer test
    # transaction, so ``now()`` (the transaction timestamp) is ONE shared
    # instant for every seed — but production commits are distinct
    # transactions with distinct instants, and the created_at DESC
    # ordering must be exercised against distinct instants to mean
    # anything at all. The UPDATEs below stamp known, distinct moments;
    # ids, decisions and states stay exactly as the services wrote them.
    action_ids = list(
        db_session.scalars(
            select(RetentionAction.id).where(RetentionAction.customer_id == customer.id)
        ).all()
    )
    assert len(action_ids) == 3
    for index, action_id in enumerate(action_ids):
        db_session.execute(
            sa.update(RetentionAction)
            .where(RetentionAction.id == action_id)
            .values(created_at=SCORE_BASE - timedelta(minutes=index))
        )
    db_session.commit()
    stored = list(
        db_session.scalars(
            select(RetentionAction)
            .where(RetentionAction.customer_id == customer.id)
            .execution_options(populate_existing=True)
        ).all()
    )
    assert len(stored) == 3
    detail = _detail(db_session, "pf-actions-3", actions_limit=2)
    assert [a.id for a in detail.actions] == [
        a.id for a in _ordered_actions(stored)[:2]
    ]
    newest_first = [a.created_at for a in detail.actions]
    assert newest_first == sorted(newest_first, reverse=True)
    assert detail.actions[0].decision == ActionDecision.DIRECT
    # A customer without actions lists an empty actions section.
    register_customer(db_session, "pf-actions-none")
    empty_detail = _detail(db_session, "pf-actions-none")
    assert empty_detail.actions == []
