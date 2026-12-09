"""GET /predictions: paginated listing with server-side defaults (issue #10, D7).

Read side of the prediction history: prospective-only by default (demo,
backfill and anonymous rows never leak into the default page), stable
ordering under tied sort keys (#40), and filters that compose with the
unconditional exclusions instead of bypassing them. Rows are seeded
through the real services and removed after each test — the migrated
database is session-scoped and shared by every API test; the shared
``seeder`` fixture lives in ``tests/conftest.py`` (issue #18).
"""

from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import DataOrigin
from tests.conftest import SCORE_BASE, PredictionSeeder, statement_capture


def _list(client: TestClient, **params: str | int | bool) -> httpx.Response:
    response: httpx.Response = client.get("/api/v1/predictions", params=params)
    return response


def _page_ids(response: httpx.Response) -> list[str]:
    return [str(item["prediction_id"]) for item in response.json()["items"]]


def test_default_page_is_prospective_and_identified_only(
    predict_client: TestClient, seeder: PredictionSeeder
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
    predict_client: TestClient, seeder: PredictionSeeder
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
    predict_client: TestClient, seeder: PredictionSeeder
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
    assert historical_page.json()["items"][0]["outcome"]["actual_churn"] is False
    demo_page = _list(
        predict_client, origin="demo_backfill", model_version=seeder.marker
    )
    assert _page_ids(demo_page) == [str(demo)]


def test_anonymous_row_is_never_listed_under_matching_filters(
    predict_client: TestClient, seeder: PredictionSeeder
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
    predict_client: TestClient, seeder: PredictionSeeder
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
    predict_client: TestClient, seeder: PredictionSeeder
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


def test_model_version_filter(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    old = seeder.add(
        customer_id_ext=f"a-{seeder.marker}", model_version=f"{seeder.marker}-old"
    )
    new = seeder.add(customer_id_ext=f"b-{seeder.marker}")
    assert _page_ids(_list(predict_client, model_version=seeder.marker)) == [str(new)]
    assert _page_ids(_list(predict_client, model_version=f"  {seeder.marker}  ")) == [
        str(new)
    ]  # text filters are trimmed like the recorded values they match
    assert _page_ids(_list(predict_client, model_version=f"{seeder.marker}-old")) == [
        str(old)
    ]


def test_has_outcome_filter_separates_scored_from_unscored(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """No recorded outcome stays distinct from a recorded value (ADR-0005):
    ``actual_churn IS NULL`` covers both censored and still-observing rows —
    formal ``censored_at`` gets its writer with #18."""
    scored = seeder.add(customer_id_ext=f"a-{seeder.marker}", actual_churn=True)
    censored = seeder.add(customer_id_ext=f"b-{seeder.marker}")
    scored_page = _list(predict_client, has_outcome="true", model_version=seeder.marker)
    assert _page_ids(scored_page) == [str(scored)]
    censored_page = _list(
        predict_client, has_outcome="false", model_version=seeder.marker
    )
    assert _page_ids(censored_page) == [str(censored)]


def test_is_current_filter_follows_activation(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    ext = f"cust-{seeder.marker}"
    first = seeder.add(customer_id_ext=ext, activate=True)
    second = seeder.add(customer_id_ext=ext, activate=True)  # demotes the first
    current = _list(predict_client, customer_id_ext=ext, is_current="true")
    assert _page_ids(current) == [str(second)]
    history = _list(predict_client, customer_id_ext=ext, is_current="false")
    assert _page_ids(history) == [str(first)]


def test_is_current_filter_compiles_the_bare_column(
    client: TestClient,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeder: PredictionSeeder,
) -> None:
    """Both ``?is_current`` branches compile the bare column (issue #71):
    PostgreSQL proves a partial index predicate from the bare column but
    not from the ``IS true``/``IS false`` the ``.is_()`` rendering produces,
    so the page and its inherited count must carry the bare predicate —
    the SQL-text invariant the listing pins (measured plans are identical
    today: the non-partial origin/score index serves the page). The wiring
    of the customers instrument (test_customers_api): the statements are
    captured on the engine ``SessionLocal`` was repointed to, seeding
    outside the window."""
    current = seeder.add(customer_id_ext=f"cur-{seeder.marker}")
    superseded = seeder.add(customer_id_ext=f"old-{seeder.marker}", activate=False)
    engine = create_engine(migrated_db_url)
    try:
        monkeypatch.setattr(
            "app.db.session.SessionLocal",
            sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
        )
        for params, fragment, expected in (
            ({"is_current": "true"}, "AND churn_predictions.is_current", current),
            (
                {"is_current": "false"},
                "NOT churn_predictions.is_current",
                superseded,
            ),
        ):
            with statement_capture(engine) as capture:
                response = _list(
                    client, model_version=seeder.marker, limit=100, **params
                )
            assert response.status_code == 200
            assert _page_ids(response) == [str(expected)]  # semantics unchanged
            page = [
                s
                for s in capture.statements
                if "ORDER BY churn_predictions.score_at" in s
            ]
            count = [s for s in capture.statements if s.startswith("SELECT count(")]
            assert len(page) == 1 and len(count) == 1
            assert f"{fragment} ORDER BY" in page[0]
            assert fragment in count[0]
            assert "IS true" not in capture.joined()
            assert "IS false" not in capture.joined()
    finally:
        engine.dispose()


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
        parameter["name"]
        for parameter in listing["parameters"]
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
    origin_schema = spec["components"]["schemas"][origin_reference.rsplit("/", 1)[-1]]
    assert origin_schema["enum"] == [member.value for member in DataOrigin]
    assert origin_param["schema"]["default"] == DataOrigin.PROSPECTIVE.value
