"""HTTP layer of the customer read API: listing and 360 view (issue #24).

Thin routes over the fixed-shape queries of ``app.services.customer_queries``:
the listing searches by case-insensitive prefix with a literal-wildcard
rule and the detail resolves the exact identity, both mapped to the
common error envelope. Rows are seeded through the real services — the
listing tests through the shared ``seeder`` fixture, the detail tests
through a local chain builder because the 360 view also reads service
snapshots and retention actions.

This module commits action rows (the event history is append-only by
trigger, D5 of issue #19, and every FK into it is RESTRICT), so — like
the action HTTP suite — it runs against its OWN migrated database: the
``migrated_db_url`` fixture below shadows the suite-wide one. Nothing
inside the module deletes those rows; the whole database is dropped at
module exit.

The N+1 instrument (``tests.conftest.statement_counter``, first of the
codebase) proves the fixed statement costs the service documents:
exactly three statements for the listing and exactly six for the detail,
independent of row volume.
"""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    ActionDecision,
    ActionType,
    DataOrigin,
    JsonValue,
)
from app.models.customer_service import FEATURE_SNAPSHOT_SERVICE_TYPE
from app.schemas.explanation import FACTORS_SCHEMA_VERSION
from app.schemas.retention_action import RetentionActionCreateRequest
from app.services.actions import create_action
from app.services.customers import register_customer, upsert_service_snapshot
from app.services.predictions import record_prediction
from tests.conftest import (
    SCORE_BASE,
    PredictionSeeder,
    _alembic_config,
    _create_database,
    _drop_database,
    _require_postgres,
    statement_counter,
)

# The snapshot attributes as the CSV import writes them (ADR-0013): the
# 19 serving contract features with contract-typed values.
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


@pytest.fixture(scope="module")
def migrated_db_url() -> Iterator[str]:
    """A module-wide migrated database, created and dropped here.

    Committed action rows are undeletable (append-only event history,
    RESTRICT FKs — issue #19), so this module cannot share the suite-wide
    database with the suites that assert retention-table totals globally
    (the ``#75`` precedent of the action HTTP suite).
    """
    _require_postgres()
    name, url = _create_database()
    command.upgrade(_alembic_config(url), "head")
    try:
        yield url
    finally:
        _drop_database(name)


def _list(client: TestClient, **params: str | int) -> httpx.Response:
    response: httpx.Response = client.get("/api/v1/customers", params=params)
    return response


def _exts(page: httpx.Response) -> list[str]:
    return [str(item["customer_id_ext"]) for item in page.json()["items"]]


def _register_only(db_url: str, ext: str) -> None:
    """Register a customer with no prediction through the real service."""
    engine = create_engine(db_url)
    try:
        with Session(engine) as session:
            register_customer(session, ext)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# The listing (page shape, pagination, search, band, exclusions)
# ---------------------------------------------------------------------------


def test_default_page_shape_and_ordering(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The default page answers the #40 convention (plan criteria 2/5):
    ``limit`` 20 / ``offset`` 0 in the envelope, ``total`` spanning the
    whole marker universe and items ordered by ``customer_id_ext`` ASC —
    seeded deliberately out of order so the default sort is visible."""
    for suffix in ("c", "a", "b"):
        seeder.add(customer_id_ext=f"shape-{seeder.marker}-{suffix}")
    body = _list(predict_client, customer_id_ext=f"shape-{seeder.marker}").json()
    assert body["limit"] == 20  # DEFAULT_PAGE_SIZE, stated by the envelope
    assert body["offset"] == 0
    assert body["total"] == 3
    assert _exts(
        predict_client.get(
            "/api/v1/customers", params={"customer_id_ext": f"shape-{seeder.marker}"}
        )
    ) == [
        f"shape-{seeder.marker}-a",
        f"shape-{seeder.marker}-b",
        f"shape-{seeder.marker}-c",
    ]
    item = body["items"][0]
    assert set(item) == {"customer_id_ext", "created_at", "current_predictions"}
    assert item["created_at"] is not None


def test_listing_walks_pages_without_repeat_or_gap(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """Stable pagination (plan criterion 5): two pages over five seeded
    customers never repeat or skip a row and stay sorted across pages."""
    expected = [
        f"walk-{seeder.marker}-{suffix}" for suffix in ("e", "a", "c", "b", "d")
    ]
    for ext in expected:
        seeder.add(customer_id_ext=ext)
    term = f"walk-{seeder.marker}"
    first = _list(predict_client, customer_id_ext=term, limit=2, offset=0).json()
    second = _list(predict_client, customer_id_ext=term, limit=2, offset=2).json()
    third = _list(predict_client, customer_id_ext=term, limit=2, offset=4).json()
    assert first["total"] == second["total"] == third["total"] == 5
    # The envelope echoes the requested pagination state — a client walks
    # by continuing from the offset it just read.
    assert (second["limit"], second["offset"]) == (2, 2)
    assert (third["limit"], third["offset"]) == (2, 4)
    walked = [
        item["customer_id_ext"]
        for item in (first["items"] + second["items"] + third["items"])
    ]
    assert walked == sorted(expected)  # five distinct exts: no repeat, no gap


def test_search_is_case_insensitive_prefix(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The search term matches by case-insensitive prefix (plan criterion
    4): the stored casing never has to be known by the caller."""
    seeder.add(customer_id_ext=f"pf-srch-ABC-{seeder.marker}")
    seeder.add(customer_id_ext=f"pf-srch-ZZZ-{seeder.marker}")
    page = _list(predict_client, customer_id_ext="PF-SRCH-ab")
    assert page.status_code == 200
    assert page.json()["total"] == 1
    assert _exts(page) == [f"pf-srch-ABC-{seeder.marker}"]


def test_search_unknown_term_yields_an_empty_page(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """A term no stored identity starts with is a valid 200 empty page,
    never an error (plan criterion 4): an empty page is data. One known
    customer is seeded first so the empty page is earned by the filter,
    not by an empty universe."""
    seeder.add(customer_id_ext=f"known-{seeder.marker}")
    response = _list(predict_client, customer_id_ext="zzz-nobody")
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_search_treats_wildcards_literally(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The service escapes ``_``/``%``, so the term means "starts with the
    literal text" (plan criterion 4): ``pf_wild`` matches only the
    underscore spelling (a wildcard ``_`` would also match the filler
    variant) and ``pf%`` matches only the percent spelling (an unescaped
    ``%`` would list every customer)."""
    underscore = f"pf_wild-{seeder.marker}"
    filler = f"pfXwild-{seeder.marker}"
    percent = f"pf%star-{seeder.marker}"
    for ext in (underscore, filler, percent):
        seeder.add(customer_id_ext=ext)
    assert _exts(_list(predict_client, customer_id_ext="pf_wild")) == [underscore]
    assert _exts(_list(predict_client, customer_id_ext="pf%")) == [percent]


def test_risk_band_filter_composes_with_search(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """``risk_band`` matches the customer whose ANY current prediction
    carries the band (D4, plan criterion 4) and composes with the prefix
    search instead of bypassing it."""
    high_a = f"band-{seeder.marker}-a"
    low = f"band-{seeder.marker}-b"
    high_c = f"band-{seeder.marker}-c"
    seeder.add(customer_id_ext=high_a, risk_band="high")
    seeder.add(customer_id_ext=low, risk_band="low")
    seeder.add(customer_id_ext=high_c, churn_probability=0.2, risk_band="high")
    high_page = _list(
        predict_client,
        customer_id_ext=f"band-{seeder.marker}",
        risk_band="high",
    )
    assert high_page.json()["total"] == 2
    assert set(_exts(high_page)) == {high_a, high_c}
    low_page = _list(
        predict_client,
        customer_id_ext=f"band-{seeder.marker}",
        risk_band="low",
    )
    assert set(_exts(low_page)) == {low}
    # Composition: the search narrows to the low-band spelling, the band
    # filter keeps it empty — a missing combination is an empty page.
    composed = _list(
        predict_client,
        customer_id_ext=f"band-{seeder.marker}-b",
        risk_band="high",
    )
    assert composed.json()["total"] == 0


def test_customer_without_predictions_lists_an_empty_current(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """A customer that never scored is a listed item with an empty
    ``current_predictions`` (plan criterion 7) — the common demo case,
    an item, not an omission."""
    ext = f"bare-{uuid.uuid4().hex[:12]}"
    _register_only(migrated_db_url, ext)
    page = _list(predict_client, customer_id_ext=ext)
    assert page.json()["total"] == 1
    item = page.json()["items"][0]
    assert item["customer_id_ext"] == ext
    assert item["current_predictions"] == []


def test_anonymous_sandbox_prediction_never_lists_a_customer(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The anonymous sandbox row (``customer_id NULL``, issue #9) has no
    customer to list (plan criterion 6): only the identified prediction
    of the universe surfaces, and the anonymous prediction id appears in
    no item's currents."""
    named_ext = f"anon-{seeder.marker}"
    seeder.add(customer_id_ext=named_ext)
    anonymous = seeder.add(customer_id_ext=None)
    page = _list(predict_client, customer_id_ext=f"anon-{seeder.marker}")
    assert page.json()["total"] == 1
    items = page.json()["items"]
    assert len(items) == 1
    assert items[0]["customer_id_ext"] == named_ext
    currents = items[0]["current_predictions"]
    assert len(currents) == 1
    assert currents[0]["prediction_id"] != str(anonymous)


def test_multi_origin_customer_lists_one_entry_per_origin(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """Currency is per (customer, origin), never merged (ADR-0015, plan
    criterion 8): one current prediction per origin, listed explicitly —
    the case the demo never produces."""
    ext = f"multi-{seeder.marker}"
    seeder.add(customer_id_ext=ext, origin=DataOrigin.PROSPECTIVE)
    seeder.add(customer_id_ext=ext, origin=DataOrigin.HISTORICAL_TEST)
    page = _list(predict_client, customer_id_ext=ext)
    assert page.json()["total"] == 1
    currents = page.json()["items"][0]["current_predictions"]
    # Deterministic within the customer: the grouping sorts by origin.
    assert [current["data_origin"] for current in currents] == [
        "historical_test",
        "prospective",
    ]
    assert all(current["customer_id_ext"] == ext for current in currents)
    assert all(current["is_current"] is True for current in currents)


def test_out_of_bounds_list_params_fail_with_envelope(
    predict_client: TestClient,
) -> None:
    """Pagination bounds and the band domain are validated (plan criterion
    9): ``limit=0``, a negative ``offset`` and an unknown band are 422s in
    the common envelope, never silent clamps."""
    for params in (
        {"limit": 0},
        {"offset": -1},
        {"risk_band": "mid"},
    ):
        response = _list(predict_client, **params)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
        assert response.json()["error"]["request_id"] != ""


def test_out_of_bounds_detail_limits_fail_with_envelope(
    predict_client: TestClient,
) -> None:
    """``timeline_limit``/``actions_limit`` bounds are validated in the
    annotation (R3, plan criterion 9): out of the 1–50 range is a 422 in
    the common envelope, and validation runs before any lookup."""
    for params in (
        {"timeline_limit": 0},
        {"timeline_limit": 51},
        {"actions_limit": 0},
        {"actions_limit": 51},
    ):
        response = predict_client.get("/api/v1/customers/any-customer", params=params)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"


# ---------------------------------------------------------------------------
# The 360 view (sections, identity, limits)
# ---------------------------------------------------------------------------


def _valid_factors(model_version: str, marker: float) -> dict[str, JsonValue]:
    """A valid explanation payload: the timeline parses the stored JSONB
    against the stable contract (ADR-0018), so the seed must satisfy it —
    a thinner payload would surface as the documented fail-closed 500."""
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


def _seed_full_chain(
    db_url: str,
    ext: str,
    *,
    predictions: int = 1,
    actions: int = 0,
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
    varied_scores: bool = False,
) -> None:
    """Seed a customer chain through the real services: the customer, one
    current prediction per call (each activation supersedes the previous,
    so ``predictions=30`` means 29 historical rows plus the current one),
    a ``feature_snapshot`` service snapshot, and — when ``actions`` is
    positive — one open action on each of the first ``actions``
    predictions (the partial unique index allows exactly one open action
    per prediction).

    Everything stays committed: the event history is append-only by
    trigger and the FKs into it are RESTRICT (issue #19), so the chain is
    undeletable — the reason this module owns its database.
    """
    engine = create_engine(db_url)
    try:
        with Session(engine) as session:
            customer = register_customer(session, ext)
            predictions_rows: list[uuid.UUID] = []
            for index in range(predictions):
                score_at = (
                    SCORE_BASE + timedelta(minutes=index)
                    if varied_scores
                    else SCORE_BASE
                )
                window_start = score_at if origin is DataOrigin.PROSPECTIVE else None
                window_end = (
                    score_at + timedelta(days=90)
                    if origin is DataOrigin.PROSPECTIVE
                    else None
                )
                prediction = record_prediction(
                    session,
                    customer_id=customer.id,
                    batch_id=None,
                    model_version=ext,
                    churn_probability=0.8,
                    decision_threshold=0.34,
                    risk_band="high",
                    factors=_valid_factors(ext, 1.0 + index),
                    feature_snapshot={"tenure": 12},
                    feature_schema_version="1",
                    feature_schema_digest="a" * 64,
                    factors_schema_digest="b" * 64,
                    data_origin=origin,
                    score_at=score_at,
                    outcome_window_start=window_start,
                    outcome_window_end=window_end,
                    activate=True,
                )
                predictions_rows.append(prediction.id)
            upsert_service_snapshot(
                session,
                customer_id=customer.id,
                data_origin=DataOrigin.PROSPECTIVE,
                service_type=FEATURE_SNAPSHOT_SERVICE_TYPE,
                attributes=dict(_ATTRIBUTES),
            )
            for action_index, prediction_id in enumerate(predictions_rows[:actions]):
                create_action(
                    session,
                    RetentionActionCreateRequest(
                        prediction_id=prediction_id,
                        decision=ActionDecision.DIRECT,
                        action_type=ActionType.CALL,
                        owner="seeder",
                        created_by="seeder",
                    ),
                    idempotency_key=f"{ext}-action-{action_index}",
                )
    finally:
        engine.dispose()


def test_detail_returns_all_five_sections(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """One request carries the five sections (plan criteria 1/3): profile,
    current service snapshots (per origin), current predictions with
    their outcome state, the timeline with factors and the outcome
    window, and the actions with their decision — plus
    ``timeline_total`` for the complete history."""
    ext = f"full-{uuid.uuid4().hex[:12]}"
    _seed_full_chain(migrated_db_url, ext, actions=1)
    response = predict_client.get(f"/api/v1/customers/{ext}")
    assert response.status_code == 200
    detail = response.json()
    assert set(detail) == {
        "customer_id_ext",
        "created_at",
        "services",
        "current_predictions",
        "timeline",
        "timeline_total",
        "actions",
    }
    assert detail["customer_id_ext"] == ext
    assert detail["services"][0]["data_origin"] == "prospective"
    assert detail["services"][0]["attributes"]["Contract"] == "Month-to-month"
    current = detail["current_predictions"][0]
    assert current["is_current"] is True
    assert current["risk_band"] == "high"
    assert current["outcome"]["actual_churn"] is None  # born censored
    assert current["outcome"]["outcome_version"] == 0
    assert detail["timeline_total"] == 1
    entry = detail["timeline"][0]
    assert entry["factors"]["method"] == "linear"
    assert entry["factors"]["output_value"] == 1.0
    assert entry["outcome_window_start"] == entry["score_at"]
    assert entry["outcome_window_end"] is not None
    action = detail["actions"][0]
    assert action["decision"] == "direct"
    assert action["status"] == "planned"


def test_detail_without_data_has_all_sections_empty(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """A customer that never scored has every optional section empty
    (plan criterion 7) and ``timeline_total`` 0 — the common demo case
    answered honestly, not an error."""
    ext = f"bare-detail-{uuid.uuid4().hex[:12]}"
    _register_only(migrated_db_url, ext)
    detail = predict_client.get(f"/api/v1/customers/{ext}").json()
    assert detail["services"] == []
    assert detail["current_predictions"] == []
    assert detail["timeline"] == []
    assert detail["timeline_total"] == 0
    assert detail["actions"] == []


def test_detail_timeline_limit_and_total(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """``timeline_limit`` bounds the served window while ``timeline_total``
    stays the complete-history size (D7, plan criterion 3): with a volume
    above the limit the window is truncated and the total is not."""
    ext = f"volume-{uuid.uuid4().hex[:12]}"
    _seed_full_chain(migrated_db_url, ext, predictions=30, varied_scores=True)
    detail = predict_client.get(
        f"/api/v1/customers/{ext}", params={"timeline_limit": 1}
    ).json()
    assert len(detail["timeline"]) == 1
    assert detail["timeline_total"] == 30


def test_detail_actions_limit_is_honored(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """``actions_limit`` caps the section (D9): one open action per
    prediction, so two actions need two predictions; the limit of 1
    serves exactly one and the default serves both."""
    ext = f"acts-{uuid.uuid4().hex[:12]}"
    _seed_full_chain(migrated_db_url, ext, predictions=2, actions=2)
    capped = predict_client.get(
        f"/api/v1/customers/{ext}", params={"actions_limit": 1}
    ).json()
    assert len(capped["actions"]) == 1
    default = predict_client.get(f"/api/v1/customers/{ext}").json()
    assert len(default["actions"]) == 2


def test_detail_identity_is_exact_and_search_is_fuzzy(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """The detail resolves the EXACT stored identity (plan criterion 10):
    the same letters in another casing are an unknown customer (404 in
    the common envelope), while the listing search still finds the
    stored casing fuzzily — the two entry points never blur."""
    stored = f"PF-CASE-{uuid.uuid4().hex[:12]}"
    _register_only(migrated_db_url, stored)
    detail = predict_client.get(f"/api/v1/customers/{stored.lower()}")
    assert detail.status_code == 404
    assert detail.json()["error"]["code"] == "customer_not_found"
    assert detail.json()["error"]["request_id"] != ""
    ghost = predict_client.get("/api/v1/customers/ghost-customer")
    assert ghost.status_code == 404
    assert ghost.json()["error"]["code"] == "customer_not_found"
    listing = _list(predict_client, customer_id_ext=stored.lower())
    assert listing.json()["total"] == 1
    assert _exts(listing) == [stored]


# ---------------------------------------------------------------------------
# The OpenAPI sentinel and the N+1 instrument
# ---------------------------------------------------------------------------


def test_openapi_declares_the_customer_routes(predict_client: TestClient) -> None:
    """The contract is the spec (plan criterion 11, lesson of PR #72): the
    listing page shape with its four query parameters, the detail's five
    sections with its two bounded limits, the declared 404 and the
    common codes on both routes."""
    spec = predict_client.get("/api/openapi.json").json()
    listing = spec["paths"]["/api/v1/customers"]["get"]
    assert listing["tags"] == ["customers"]
    assert set(listing["responses"]) >= {"200", "422", "500"}
    listing_ref: str = listing["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    page_schema = spec["components"]["schemas"][listing_ref.rsplit("/", 1)[-1]]
    assert set(page_schema["properties"]) == {"items", "total", "limit", "offset"}
    items_ref: str = page_schema["properties"]["items"]["items"]["$ref"]
    assert items_ref.endswith("CustomerSummary")
    listing_query_names = {
        parameter["name"]
        for parameter in listing["parameters"]
        if parameter["in"] == "query"
    }
    assert listing_query_names == {
        "limit",
        "offset",
        "customer_id_ext",
        "risk_band",
    }
    detail = spec["paths"]["/api/v1/customers/{customer_id_ext}"]["get"]
    assert detail["tags"] == ["customers"]
    assert set(detail["responses"]) >= {"200", "404", "422", "500"}
    detail_ref: str = detail["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    assert detail_ref.endswith("CustomerDetail")
    detail_schema = spec["components"]["schemas"][detail_ref.rsplit("/", 1)[-1]]
    assert set(detail_schema["properties"]) == {
        "customer_id_ext",
        "created_at",
        "services",
        "current_predictions",
        "timeline",
        "timeline_total",
        "actions",
    }
    detail_query_names = {
        parameter["name"]
        for parameter in detail["parameters"]
        if parameter["in"] == "query"
    }
    assert detail_query_names == {"timeline_limit", "actions_limit"}
    detail_query_defaults: dict[str, object] = {
        parameter["name"]: parameter["schema"]["default"]
        for parameter in detail["parameters"]
        if parameter["in"] == "query"
    }
    assert detail_query_defaults == {"timeline_limit": 10, "actions_limit": 10}
    not_found = detail["responses"]["404"]
    assert "customer_not_found" in not_found["description"]


def test_statement_costs_are_fixed_regardless_of_volume(
    client: TestClient,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first N+1 instrument of the codebase (D12): the listing costs
    exactly three statements and the detail exactly six — the fixed
    contracts ``customer_queries`` documents — whatever the row volume.
    Thirty predictions on one customer change nothing; the served
    timeline is the bounded window and ``timeline_total`` the complete
    history."""
    ext = f"instr-{uuid.uuid4().hex[:12]}"
    _seed_full_chain(migrated_db_url, ext, predictions=30, varied_scores=True)
    engine = create_engine(migrated_db_url)
    try:
        # The pattern of the shared read wiring (conftest ``predict_client``):
        # repoint ``SessionLocal`` to an engine of this test so the counted
        # statements are exactly the ones the requests below run.
        monkeypatch.setattr(
            "app.db.session.SessionLocal",
            sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
        )
        with statement_counter(engine) as listing_counter:
            page = _list(client, customer_id_ext=ext)
        assert page.status_code == 200
        assert page.json()["total"] == 1
        assert listing_counter.statements == 3  # count + page + current batch
        with statement_counter(engine) as detail_counter:
            detail = client.get(f"/api/v1/customers/{ext}").json()
        assert detail["timeline_total"] == 30
        assert len(detail["timeline"]) == 10  # the default window
        assert detail_counter.statements == 6  # fixed shape, volume-free
        # The instrument cleans up after itself (the stated contract): no
        # listener stays attached to the engine once the counted windows
        # close — otherwise every later window would carry the stale
        # closures along.
        assert list(engine.dispatch.before_cursor_execute) == []
    finally:
        engine.dispose()
