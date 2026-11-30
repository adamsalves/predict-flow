"""GET /predictions: paginated listing with server-side defaults (issue #10, D7).

Read side of the prediction history: prospective-only by default (demo,
backfill and anonymous rows never leak into the default page), stable
ordering under tied sort keys (#40), and filters that compose with the
unconditional exclusions instead of bypassing them. Rows are seeded
through the real services and removed after each test — the migrated
database is session-scoped and shared by every API test.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import ChurnPrediction, Customer, DataOrigin
from app.services.customers import register_customer
from app.services.predictions import record_outcome, record_prediction

SCORE_BASE = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _Seeder:
    """Seed predictions through the real services, tracked for cleanup."""

    def __init__(self, db_url: str) -> None:
        self._db_url = db_url
        self.marker = f"m-{uuid.uuid4().hex[:8]}"  # per-test universe key
        self.predictions: list[uuid.UUID] = []
        self._customers: list[uuid.UUID] = []

    def add(
        self,
        *,
        customer_id_ext: str | None,
        origin: DataOrigin = DataOrigin.PROSPECTIVE,
        score_at: datetime | None = None,
        model_version: str | None = None,
        actual_churn: bool | None = None,
        activate: bool = True,
    ) -> uuid.UUID:
        engine = create_engine(self._db_url)
        try:
            with Session(engine) as session:
                customer_id: uuid.UUID | None = None
                if customer_id_ext is not None:
                    customer = register_customer(session, customer_id_ext)
                    customer_id = customer.id
                    self._customers.append(customer.id)
                prediction = record_prediction(
                    session,
                    customer_id=customer_id,
                    batch_id=None,
                    model_version=model_version or self.marker,
                    churn_probability=0.8,
                    decision_threshold=0.34,
                    risk_band="high",
                    factors={"method": "linear"},
                    feature_snapshot={"tenure": 12},
                    feature_schema_version="1",
                    feature_schema_digest="a" * 64,
                    factors_schema_digest="b" * 64,
                    data_origin=origin,
                    score_at=score_at or SCORE_BASE,
                    activate=activate,
                )
                if actual_churn is not None:
                    record_outcome(
                        session,
                        prediction.id,
                        expected_version=0,
                        actual_churn=actual_churn,
                        origin=origin,
                        recorded_by="seeder",
                    )
                self.predictions.append(prediction.id)
                return prediction.id
        finally:
            engine.dispose()

    def cleanup(self) -> None:
        engine = create_engine(self._db_url)
        try:
            with Session(engine) as session:
                session.execute(
                    sa.delete(ChurnPrediction).where(
                        ChurnPrediction.id.in_(self.predictions)
                    )
                )
                session.execute(
                    sa.delete(Customer).where(Customer.id.in_(self._customers))
                )
                session.commit()
        finally:
            engine.dispose()


@pytest.fixture
def seeder(migrated_db_url: str) -> Iterator[_Seeder]:
    seeder = _Seeder(migrated_db_url)
    yield seeder
    seeder.cleanup()


def _list(client: TestClient, **params: str | int | bool) -> httpx.Response:
    response: httpx.Response = client.get("/api/v1/predictions", params=params)
    return response


def _page_ids(response: httpx.Response) -> list[str]:
    return [str(item["prediction_id"]) for item in response.json()["items"]]


def test_default_page_is_prospective_and_identified_only(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """Default exclusion is server-side (plan criteria 4/9): within one
    marker universe holding every origin plus an anonymous row, a page
    requested without any origin parameter returns only the identified
    prospective prediction — no hidden query parameter involved."""
    named = seeder.add(customer_id_ext=f"cust-{seeder.marker}")
    anonymous = seeder.add(customer_id_ext=None)
    historical = seeder.add(
        customer_id_ext=f"hist-{seeder.marker}", origin=DataOrigin.HISTORICAL_TEST
    )
    demo = seeder.add(
        customer_id_ext=f"demo-{seeder.marker}", origin=DataOrigin.DEMO_BACKFILL
    )
    body = _list(predict_client, model_version=seeder.marker, limit=100)
    assert _page_ids(body) == [str(named)]  # every exclusion proven at once
    assert (body.json()["total"], body.json()["limit"], body.json()["offset"]) == (
        1,
        100,
        0,
    )
    first_item = body.json()["items"][0]
    assert first_item["data_origin"] == "prospective"
    assert first_item["customer_id_ext"] == f"cust-{seeder.marker}"
    assert first_item["is_current"] is True
    for hidden in (anonymous, historical, demo):
        assert str(hidden) not in _page_ids(body)


def test_default_page_scan_without_any_filter(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """The no-parameter page carries zero demo/backfill/anonymous rows even
    mixed with leftovers of the shared database (plan criterion 9)."""
    seeder.add(
        customer_id_ext=f"hist-{seeder.marker}", origin=DataOrigin.HISTORICAL_TEST
    )
    seeder.add(customer_id_ext=None)
    response = _list(predict_client, limit=100)
    assert response.json()["limit"] == 100 and response.json()["offset"] == 0
    for item in response.json()["items"]:
        assert item["data_origin"] == "prospective"
        assert item["customer_id_ext"] is not None
        assert item["prediction_id"] not in {str(p) for p in seeder.predictions}


def test_explicit_origin_lists_requested_rows(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """Backfill rows are listable only by explicit request (D7): the
    default exclusion is a filter, never a wall."""
    historical = seeder.add(
        customer_id_ext=f"hist-{seeder.marker}",
        origin=DataOrigin.HISTORICAL_TEST,
        actual_churn=False,
    )
    demo = seeder.add(
        customer_id_ext=f"demo-{seeder.marker}", origin=DataOrigin.DEMO_BACKFILL
    )
    historical_page = _list(
        predict_client, origin="historical_test", model_version=seeder.marker
    )
    assert _page_ids(historical_page) == [str(historical)]
    assert (
        historical_page.json()["items"][0]["outcome"]["actual_churn"] is False
    )
    demo_page = _list(
        predict_client, origin="demo_backfill", model_version=seeder.marker
    )
    assert _page_ids(demo_page) == [str(demo)]


def test_anonymous_row_is_never_listed_under_matching_filters(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """The identity filter is unconditional (plan criterion 6): even a
    filter set the anonymous row would satisfy cannot surface it."""
    anonymous = seeder.add(customer_id_ext=None)
    for params in (
        {"origin": "prospective"},
        {"has_outcome": "false"},
        {"is_current": "false"},
        {"model_version": seeder.marker},
    ):
        response = _list(predict_client, limit=100, **params)
        assert str(anonymous) not in _page_ids(response)


def test_ordering_is_score_desc_stable_under_ties(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """Tied ``score_at`` values never repeat or skip rows across pages (#40):
    the ``id`` tie-break makes the sort total and pages deterministic."""
    seeded = [
        seeder.add(customer_id_ext=f"tied-{seeder.marker}-{n}", score_at=SCORE_BASE)
        for n in range(4)
    ]
    seeded.append(
        seeder.add(
            customer_id_ext=f"new-{seeder.marker}",
            score_at=SCORE_BASE + timedelta(days=1),
        )
    )
    seeded.append(
        seeder.add(
            customer_id_ext=f"old-{seeder.marker}",
            score_at=SCORE_BASE - timedelta(days=1),
        )
    )

    def walk() -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []
        for offset in (0, 2, 4):
            body = _list(
                predict_client,
                model_version=seeder.marker,
                limit=2,
                offset=offset,
            ).json()
            assert body["total"] == 6
            seen.extend(
                (str(item["score_at"]), str(item["prediction_id"]))
                for item in body["items"]
            )
        return seen

    first, second = walk(), walk()
    assert len(first) == 6
    assert {prediction_id for _, prediction_id in first} == {
        str(prediction) for prediction in seeded
    }
    assert first == second  # deterministic across repeated scans
    scores = [score for score, _ in first]
    assert scores == sorted(scores, reverse=True)
    for index in range(1, len(first)):
        if first[index][0] == first[index - 1][0]:
            assert first[index][1] > first[index - 1][1]  # ascending id tie-break


def test_page_bounds_and_unknown_origin_fail_with_envelope(
    predict_client: TestClient,
) -> None:
    """Out-of-range pagination and unknown origin values are 422s in the
    common envelope (#40), never silent clamps."""
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"origin": "nope"}):
        response = _list(predict_client, **params)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"


def test_customer_filter_matches_trimmed_identity(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """Identity filter normalizes input like the recorded values (#7)."""
    ext = f"cust-{seeder.marker}"
    mine = seeder.add(customer_id_ext=ext)
    seeder.add(customer_id_ext=f"other-{seeder.marker}")
    body = _list(
        predict_client, customer_id_ext=f"  {ext}  ", model_version=seeder.marker
    )
    assert _page_ids(body) == [str(mine)]
    unknown = _list(predict_client, customer_id_ext=f"ghost-{seeder.marker}")
    assert unknown.json()["items"] == []
    assert unknown.json()["total"] == 0


def test_model_version_filter(predict_client: TestClient, seeder: _Seeder) -> None:
    old = seeder.add(
        customer_id_ext=f"a-{seeder.marker}", model_version=f"{seeder.marker}-old"
    )
    new = seeder.add(customer_id_ext=f"b-{seeder.marker}")
    assert _page_ids(_list(predict_client, model_version=seeder.marker)) == [str(new)]
    assert _page_ids(_list(predict_client, model_version=f"  {seeder.marker}  ")) == [
        str(new)
    ]  # text filters are trimmed like the recorded values they match
    assert _page_ids(
        _list(predict_client, model_version=f"{seeder.marker}-old")
    ) == [str(old)]


def test_has_outcome_filter_separates_scored_from_unscored(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    """No recorded outcome stays distinct from a recorded value (ADR-0005):
    ``actual_churn IS NULL`` covers both censored and still-observing rows —
    formal ``censored_at`` gets its writer with #18."""
    scored = seeder.add(customer_id_ext=f"a-{seeder.marker}", actual_churn=True)
    censored = seeder.add(customer_id_ext=f"b-{seeder.marker}")
    scored_page = _list(
        predict_client, has_outcome="true", model_version=seeder.marker
    )
    assert _page_ids(scored_page) == [str(scored)]
    censored_page = _list(
        predict_client, has_outcome="false", model_version=seeder.marker
    )
    assert _page_ids(censored_page) == [str(censored)]


def test_is_current_filter_follows_activation(
    predict_client: TestClient, seeder: _Seeder
) -> None:
    ext = f"cust-{seeder.marker}"
    first = seeder.add(customer_id_ext=ext, activate=True)
    second = seeder.add(customer_id_ext=ext, activate=True)  # demotes the first
    current = _list(predict_client, customer_id_ext=ext, is_current="true")
    assert _page_ids(current) == [str(second)]
    history = _list(predict_client, customer_id_ext=ext, is_current="false")
    assert _page_ids(history) == [str(first)]


def test_openapi_declares_the_list_route(predict_client: TestClient) -> None:
    spec = predict_client.get("/api/openapi.json").json()
    listing = spec["paths"]["/api/v1/predictions"]["get"]
    reference: str = listing["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    page_schema = spec["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    assert set(page_schema["properties"]) == {"items", "total", "limit", "offset"}
    items_reference: str = page_schema["properties"]["items"]["items"]["$ref"]
    assert items_reference.endswith("PredictionSummary")
    query_names = {
        parameter["name"] for parameter in listing["parameters"]
        if parameter["in"] == "query"
    }
    assert query_names == {
        "limit",
        "offset",
        "origin",
        "customer_id_ext",
        "model_version",
        "has_outcome",
        "is_current",
    }
    origin_param = next(
        parameter
        for parameter in listing["parameters"]
        if parameter["name"] == "origin" and parameter["in"] == "query"
    )
    origin_reference: str = origin_param["schema"]["$ref"]
    origin_schema = spec["components"]["schemas"][
        origin_reference.rsplit("/", 1)[-1]
    ]
    assert origin_schema["enum"] == [member.value for member in DataOrigin]
    assert origin_param["schema"]["default"] == DataOrigin.PROSPECTIVE.value
