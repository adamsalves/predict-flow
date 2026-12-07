"""HTTP layer of the retention action API (issue #19).

Thin routes over the idempotent service: a retry replays the action's
current stored state byte-identically, domain failures map to the common
envelope, and the DTOs reject what the client may never choose. Every
action is seeded through the real POST /predict with a unique
``customer_id_ext`` — identity, supersession and the actionable rule are
exercised end to end.

These tests COMMIT rows through the real HTTP app, and the event history
is append-only by trigger (D5): nothing can delete it afterwards. The
module therefore runs against its OWN migrated database (the
``migrated_db_url`` fixture below shadows the suite-wide one) — the
service and schema suites assert on the retention tables globally and
must stay untouched.
"""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import ChurnPrediction, DataOrigin, RetentionActionIdempotency
from app.services.customers import register_customer
from app.services.outcomes import apply_outcome
from app.services.predictions import record_prediction
from tests.conftest import (
    SAMPLE_INPUT,
    _alembic_config,
    _create_database,
    _drop_database,
    _require_postgres,
)


@pytest.fixture(scope="module")
def migrated_db_url() -> Iterator[str]:
    """A module-wide migrated database, created and dropped here.

    Committed rows plus an undeletable append-only history make the
    suite-wide database unusable for this module: every event written by
    POST/PATCH /api/v1/actions would live forever in the shared database
    and break the other suites' global assertions (the event count of
    ``test_retention_actions_db``, the listing totals of the service
    suite). A throwaway database per module keeps every suite's universe
    intact.
    """
    _require_postgres()
    name, url = _create_database()
    command.upgrade(_alembic_config(url), "head")
    try:
        yield url
    finally:
        _drop_database(name)


def _key() -> str:
    return f"test-{uuid.uuid4()}"


def _ext() -> str:
    return f"cust-{uuid.uuid4().hex[:12]}"


def _post_prediction(client: TestClient, customer_id_ext: str | None) -> httpx.Response:
    payload: dict[str, object] = dict(SAMPLE_INPUT)
    if customer_id_ext is not None:
        payload["customer_id_ext"] = customer_id_ext
    resp: httpx.Response = client.post(
        "/api/v1/predict",
        json=payload,
        headers={"Idempotency-Key": _key()},
    )
    return resp


def _create_body(prediction_id: str, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "prediction_id": prediction_id,
        "decision": "direct",
        "action_type": "call",
        "owner": "analyst-a",
        "created_by": "analyst-a",
    }
    body.update(overrides)
    return body


def _post_action(
    client: TestClient,
    prediction_id: str,
    key: str,
    body: dict[str, object],
) -> httpx.Response:
    resp: httpx.Response = client.post(
        "/api/v1/actions", json=body, headers={"Idempotency-Key": key}
    )
    return resp


def _patch_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "expected_version": 0,
        "updated_by": "analyst-b",
        "status": "done",
    }
    body.update(overrides)
    return body


def _patch_action(
    client: TestClient,
    action_id: str,
    key: str,
    body: dict[str, object],
) -> httpx.Response:
    resp: httpx.Response = client.patch(
        f"/api/v1/actions/{action_id}", json=body, headers={"Idempotency-Key": key}
    )
    return resp


def _count_registry(url: str, key: str) -> int:
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            return int(
                session.scalar(
                    select(func.count(RetentionActionIdempotency.action_id)).where(
                        RetentionActionIdempotency.idempotency_key == key
                    )
                )
                or 0
            )
    finally:
        engine.dispose()


# Service-seeding stamps: a past score date with a short window makes a
# prospective negative MATURE at write time — the HTTP path stamps a
# future window and the maturity CHECK refuses the negative there (the
# write-side guarantee the report's maturity note documents).
_SCORE_AT = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
_OBSERVED_AT = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)

_REPORT_URL = "/api/v1/actions/outcomes-report"


@contextmanager
def _service_db(migrated_db_url: str) -> Iterator[Session]:
    """A session on the module database for service-level seeding.

    Prediction and outcome writers commit their own units of work (the
    same services the API routes call); ``expire_on_commit=False`` keeps
    the seeded rows usable after the commit, and the engine is disposed
    when the context closes.
    """
    engine = create_engine(migrated_db_url)
    try:
        maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        with maker() as session:
            yield session
    finally:
        engine.dispose()


def _seed_prediction(
    session: Session,
    customer_id_ext: str,
    *,
    origin: DataOrigin = DataOrigin.PROSPECTIVE,
    score_at: datetime = _SCORE_AT,
    window_days: int | None = 30,
) -> ChurnPrediction:
    """Seed a prediction through the recording service (issue #10 path).

    Prospective rows carry the server-stamped window shape over a PAST
    score date, so a negative outcome is already mature when written —
    the HTTP path stamps a future window and the maturity CHECK would
    refuse the negative there. Non-prospective rows carry no window
    (D4/D6), like every backfill/batch row.
    """
    window_start: datetime | None = None
    window_end: datetime | None = None
    if origin is DataOrigin.PROSPECTIVE and window_days is not None:
        window_start = score_at
        window_end = score_at + timedelta(days=window_days)
    customer = register_customer(session, customer_id_ext)
    return record_prediction(
        session,
        customer_id=customer.id,
        batch_id=None,
        model_version="v1",
        churn_probability=0.5,
        decision_threshold=0.34,
        risk_band="high",
        factors={"method": "linear"},
        feature_snapshot={"tenure": 12},
        feature_schema_version="1",
        feature_schema_digest="a" * 64,
        factors_schema_digest="b" * 64,
        data_origin=origin,
        score_at=score_at,
        outcome_window_start=window_start,
        outcome_window_end=window_end,
    )


def _record_outcome(
    session: Session, prediction_id: uuid.UUID, actual_churn: bool
) -> None:
    """Record one outcome through the idempotent outcome service."""
    apply_outcome(
        session,
        prediction_id,
        idempotency_key=f"outcome-{uuid.uuid4()}",
        expected_version=0,
        actual_churn=actual_churn,
        recorded_by="analyst-outcome",
        observed_at=_OBSERVED_AT,
    )


def _censor(session: Session, prediction: ChurnPrediction) -> None:
    """Mark the formal censoring (censored_at present implies no outcome,
    the ``censored_without_outcome`` CHECK): the absence marker the
    report's censored bucket reads."""
    prediction.censored_at = _OBSERVED_AT
    session.commit()


def test_report_literal_path_wins_over_action_id(predict_client: TestClient) -> None:
    """D10: the literal report path is declared BEFORE ``{action_id}``, so
    the GET answers 200 with the report — never the 422 of the UUID
    fallback route (route order is the contract, not route luck)."""
    response = predict_client.get(_REPORT_URL)
    assert response.status_code == 200
    assert response.json()["report_name"] == "outcomes observados por ação"


def test_empty_population_answers_200_zeroed_report(
    predict_client: TestClient,
) -> None:
    """An empty population is a valid report: rows=[], empty context dicts
    (read as zeros) and the standing notes present — structure over
    error, so no 404 exists on this route (issue #19)."""
    response = predict_client.get(_REPORT_URL)
    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == []
    assert body["actions_by_status"] == {}
    assert body["actions_by_decision"] == {}
    assert body["data_origin"] == "prospective"  # the server-side default
    assert set(body["notes"]) == {
        "selection_note",
        "maturity_note",
        "uncertainty_note",
        "non_causal_note",
    }


def test_create_executable_action_answers_201_planned(
    predict_client: TestClient,
) -> None:
    """A fresh executable decision is stored planned with its created
    event embedded and version zero (issue #19)."""
    ext = _ext()
    prediction_id: str = _post_prediction(predict_client, ext).json()["prediction_id"]
    resp = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["prediction_id"] == prediction_id
    assert body["decision"] == "direct"
    assert body["status"] == "planned"
    assert body["action_type"] == "call"
    assert body["owner"] == "analyst-a"
    assert body["created_by"] == "analyst-a"
    assert body["version"] == 0
    assert body["executed_at"] is None
    assert len(body["events"]) == 1
    assert body["events"][0]["event_type"] == "created"
    assert body["events"][0]["actor"] == "analyst-a"


def test_retry_replays_byte_identically_without_new_event(
    predict_client: TestClient,
) -> None:
    """An equivalent retry answers 200 byte-identical (ADR-0014) and the
    action keeps its version and single event."""
    ext = _ext()
    prediction_id: str = _post_prediction(predict_client, ext).json()["prediction_id"]
    key = _key()
    first = _post_action(
        predict_client, prediction_id, key, _create_body(prediction_id)
    )
    assert first.status_code == 201
    second = _post_action(
        predict_client, prediction_id, key, _create_body(prediction_id)
    )
    assert second.status_code == 200
    assert second.json() == first.json()
    action_id: str = first.json()["id"]
    fetched = predict_client.get(f"/api/v1/actions/{action_id}")
    assert fetched.status_code == 200
    assert fetched.json() == first.json()
    assert fetched.json()["version"] == 0
    assert len(fetched.json()["events"]) == 1


def test_retry_with_divergent_payload_conflicts(predict_client: TestClient) -> None:
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    key = _key()
    assert (
        _post_action(
            predict_client, prediction_id, key, _create_body(prediction_id)
        ).status_code
        == 201
    )
    conflict = _post_action(
        predict_client,
        prediction_id,
        key,
        _create_body(prediction_id, notes="divergent payload"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_unknown_prediction_is_not_found(predict_client: TestClient) -> None:
    missing = str(uuid.uuid4())
    resp = _post_action(predict_client, missing, _key(), _create_body(missing))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "prediction_not_found"


def test_anonymous_prediction_is_not_actionable(predict_client: TestClient) -> None:
    """A sandbox POST /predict carries no identity (``customer_id_ext``
    absent = sandbox, the request contract): the service refuses the
    decision with 400 before writing anything (issue #19)."""
    pred = _post_prediction(predict_client, None)
    assert pred.status_code == 201
    prediction_id: str = pred.json()["prediction_id"]
    resp = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "prediction_not_actionable"


def test_validation_failures_use_the_envelope(predict_client: TestClient) -> None:
    """Missing or blank Idempotency-Key and an extra body field fail with
    the 422 envelope, never a bare validation dump (issue #40): the
    annotation rejects the blank key before the service is reached. The
    ids need no real prediction — validation fails before any lookup."""
    unknown = str(uuid.uuid4())
    url = "/api/v1/actions"
    missing = predict_client.post(url, json=_create_body(unknown))
    blank = predict_client.post(
        url,
        json=_create_body(unknown),
        headers={"Idempotency-Key": "   "},
    )
    extra = predict_client.post(
        url,
        json={**_create_body(unknown), "status": "done"},
        headers={"Idempotency-Key": _key()},
    )
    for resp in (missing, blank, extra):
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "validation_error"


def test_patch_to_done_stamps_execution_and_replays(predict_client: TestClient) -> None:
    """Closing the lifecycle stamps ``executed_at``, bumps the version,
    appends the status event, and an equivalent retry replays 200
    byte-identical without re-executing (ADR-0014)."""
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    action_id: str = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    ).json()["id"]
    key = _key()
    first = _patch_action(predict_client, action_id, key, _patch_body())
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "done"
    assert body["executed_at"] is not None
    assert body["version"] == 1
    assert body["updated_by"] == "analyst-b"
    second = _patch_action(predict_client, action_id, key, _patch_body())
    assert second.status_code == 200
    assert second.json() == first.json()
    fetched = predict_client.get(f"/api/v1/actions/{action_id}").json()
    assert fetched == body  # the replay wrote nothing new
    event_types = [event["event_type"] for event in fetched["events"]]
    assert event_types == ["created", "status_changed"]


def test_patch_stale_version_and_divergent_key_conflict(
    predict_client: TestClient,
) -> None:
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    action_id: str = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    ).json()["id"]
    stale = _patch_action(
        predict_client, action_id, _key(), _patch_body(expected_version=7)
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "concurrency_conflict"
    key = _key()
    assert (
        _patch_action(predict_client, action_id, key, _patch_body()).status_code == 200
    )
    conflict = _patch_action(
        predict_client, action_id, key, _patch_body(notes="diverged")
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_patch_unknown_action_and_frozen_fields(predict_client: TestClient) -> None:
    """An unknown action is a 404 envelope and a terminal action freezes
    its execution fields — notes stay editable, an owner change does not."""
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    action_id: str = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    ).json()["id"]
    unknown = _patch_action(predict_client, str(uuid.uuid4()), _key(), _patch_body())
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "action_not_found"
    assert (
        _patch_action(predict_client, action_id, _key(), _patch_body()).status_code
        == 200
    )
    frozen = _patch_action(
        predict_client,
        action_id,
        _key(),
        _patch_body(expected_version=1, owner="analyst-c"),
    )
    assert frozen.status_code == 409
    assert frozen.json()["error"]["code"] == "action_not_editable"


def test_get_action_history_ascending_and_unknown(predict_client: TestClient) -> None:
    """GET answers the current state with the append-only history oldest
    first; an unknown action is a 404 envelope."""
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    action_id: str = _post_action(
        predict_client, prediction_id, _key(), _create_body(prediction_id)
    ).json()["id"]
    notes_only: dict[str, object] = {
        "expected_version": 0,
        "updated_by": "analyst-b",
        "notes": "call scheduled",
    }
    assert (
        _patch_action(predict_client, action_id, _key(), notes_only).status_code == 200
    )
    assert (
        _patch_action(
            predict_client, action_id, _key(), _patch_body(expected_version=1)
        ).status_code
        == 200
    )
    fetched = predict_client.get(f"/api/v1/actions/{action_id}")
    assert fetched.status_code == 200
    event_types = [event["event_type"] for event in fetched.json()["events"]]
    assert event_types == ["created", "updated", "status_changed"]
    missing = predict_client.get(f"/api/v1/actions/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "action_not_found"


def test_list_page_shape_order_and_customer_filter(predict_client: TestClient) -> None:
    """The listing is a #40 page, newest first, filtered by customer; an
    unknown identity yields an empty page, not an error."""
    ext = _ext()
    first_prediction: str = _post_prediction(predict_client, ext).json()[
        "prediction_id"
    ]
    second_prediction: str = _post_prediction(predict_client, ext).json()[
        "prediction_id"
    ]
    first = _post_action(
        predict_client, first_prediction, _key(), _create_body(first_prediction)
    )
    second = _post_action(
        predict_client, second_prediction, _key(), _create_body(second_prediction)
    )
    assert first.status_code == 201
    assert second.status_code == 201
    listing = predict_client.get("/api/v1/actions", params={"customer_id_ext": ext})
    assert listing.status_code == 200
    page = listing.json()
    assert set(page) == {"items", "total", "limit", "offset"}
    assert page["total"] == 2
    assert page["limit"] == 20  # the #40 default
    assert page["offset"] == 0
    ids = [item["id"] for item in page["items"]]
    assert ids == [second.json()["id"], first.json()["id"]]  # created_at DESC
    empty = predict_client.get(
        "/api/v1/actions", params={"customer_id_ext": f"unknown-{uuid.uuid4().hex}"}
    )
    assert empty.status_code == 200
    assert empty.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_supersession_keeps_action_bound_to_its_prediction(
    predict_client: TestClient,
) -> None:
    """A newer prediction supersedes the current one, but an existing
    action stays bound to its own prediction: done on a superseded
    prediction is fine (``is_current`` is not required), and the same
    prediction accepts a new planned action once the previous one
    closed (issue #19, C7/D12)."""
    ext = _ext()
    first_prediction: str = _post_prediction(predict_client, ext).json()[
        "prediction_id"
    ]
    action_id: str = _post_action(
        predict_client, first_prediction, _key(), _create_body(first_prediction)
    ).json()["id"]
    second_prediction: str = _post_prediction(predict_client, ext).json()[
        "prediction_id"
    ]
    assert second_prediction != first_prediction
    fetched = predict_client.get(f"/api/v1/actions/{action_id}")
    assert fetched.status_code == 200
    assert fetched.json()["prediction_id"] == first_prediction
    done = _patch_action(predict_client, action_id, _key(), _patch_body())
    assert done.status_code == 200
    again = _post_action(
        predict_client,
        first_prediction,
        _key(),
        _create_body(first_prediction, notes="second round"),
    )
    assert again.status_code == 201
    assert again.json()["status"] == "planned"


def test_concurrent_same_key_posts_leave_exactly_one_action(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """The concurrent first write is arbitrated by the bank: exactly one
    action, one event and one registry row survive; the loser replays
    (200) or conflicts (409) — never a duplicate (ADR-0014)."""
    prediction_id: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    key = _key()
    body = _create_body(prediction_id)
    # Each thread gets its own TestClient: same app, same app.state, but
    # no shared httpx client across threads.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                _post_action, TestClient(predict_client.app), prediction_id, key, body
            )
            for _ in range(2)
        ]
        responses: list[httpx.Response] = [future.result() for future in futures]
    statuses = sorted(resp.status_code for resp in responses)
    # Exactly one creator (201); the loser replays (200) or conflicts
    # (409) — both safe, both arbitrated by the bank's uniques.
    assert statuses in ([200, 201], [201, 409])
    listing = predict_client.get(
        "/api/v1/actions", params={"prediction_id": prediction_id}
    )
    assert listing.status_code == 200
    page = listing.json()
    assert page["total"] == 1
    action_id: str = page["items"][0]["id"]
    detail = predict_client.get(f"/api/v1/actions/{action_id}").json()
    assert len(detail["events"]) == 1
    assert _count_registry(migrated_db_url, key) == 1


def test_openapi_declares_the_action_routes(predict_client: TestClient) -> None:
    """The contract is the spec: the replay 200 on the POST, the declared
    domain codes per route, the required Idempotency-Key, the actions tag
    and the paged listing shape (lesson of PR #72)."""
    spec = predict_client.get("/api/openapi.json").json()
    post = spec["paths"]["/api/v1/actions"]["post"]
    assert set(post["responses"]) >= {"200", "201", "400", "404", "409", "422", "500"}
    created_ref: str = post["responses"]["201"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    assert created_ref.endswith("RetentionActionDetail")
    patch = spec["paths"]["/api/v1/actions/{action_id}"]["patch"]
    assert set(patch["responses"]) >= {"200", "400", "404", "409", "422", "500"}
    get_one = spec["paths"]["/api/v1/actions/{action_id}"]["get"]
    assert set(get_one["responses"]) >= {"200", "404", "422", "500"}
    for route in (post, patch):
        required_headers = [
            parameter
            for parameter in route["parameters"]
            if parameter["in"] == "header" and parameter["required"]
        ]
        assert len(required_headers) == 1  # the Idempotency-Key (ADR-0014)
        assert route["tags"] == ["actions"]
    listing = spec["paths"]["/api/v1/actions"]["get"]
    listing_ref: str = listing["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    page_schema = spec["components"]["schemas"][listing_ref.rsplit("/", 1)[-1]]
    assert set(page_schema["properties"]) == {"items", "total", "limit", "offset"}
    items_ref: str = page_schema["properties"]["items"]["items"]["$ref"]
    assert items_ref.endswith("RetentionActionSummary")
    query_names = {
        parameter["name"]
        for parameter in listing["parameters"]
        if parameter["in"] == "query"
    }
    assert query_names == {
        "limit",
        "offset",
        "status",
        "action_type",
        "decision",
        "prediction_id",
        "customer_id_ext",
        "data_origin",
    }


def test_done_only_rows_with_eligibility_partition(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """Only executed (done) actions enter the rows, and the buckets
    partition their observed outcomes: a planned action stays outside the
    counts while it still counts in the selection context (issue #19)."""
    before = predict_client.get(_REPORT_URL).json()
    # A planned action whose prediction already observed churn: outside
    # the rows (not done), inside the context (planned +1).
    planned_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    _post_action(
        predict_client,
        planned_prediction,
        _key(),
        _create_body(planned_prediction, action_type="email"),
    )
    with _service_db(migrated_db_url) as session:
        _record_outcome(session, uuid.UUID(planned_prediction), actual_churn=True)
    # A done action whose prediction churned: the churned bucket.
    churned_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    churned_action: str = _post_action(
        predict_client,
        churned_prediction,
        _key(),
        _create_body(churned_prediction, action_type="email"),
    ).json()["id"]
    assert (
        _patch_action(predict_client, churned_action, _key(), _patch_body()).status_code
        == 200
    )
    with _service_db(migrated_db_url) as session:
        _record_outcome(session, uuid.UUID(churned_prediction), actual_churn=True)
    # A done action with an open window and no outcome: without_outcome.
    open_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    open_action: str = _post_action(
        predict_client,
        open_prediction,
        _key(),
        _create_body(open_prediction, action_type="email"),
    ).json()["id"]
    assert (
        _patch_action(predict_client, open_action, _key(), _patch_body()).status_code
        == 200
    )

    after = predict_client.get(_REPORT_URL).json()
    email_rows = [row for row in after["rows"] if row["action_type"] == "email"]
    assert len(email_rows) == 1  # one row per action type, created here only
    row = email_rows[0]
    assert row["done_actions"] == 2
    assert row["churned"] == 1
    assert row["without_outcome"] == 1
    assert row["not_churned"] == 0
    assert row["censored"] == 0
    assert row["done_actions"] == (
        row["churned"] + row["not_churned"] + row["censored"] + row["without_outcome"]
    )
    assert (
        after["actions_by_status"]["planned"]
        == before["actions_by_status"].get("planned", 0) + 1
    )
    assert (
        after["actions_by_status"]["done"]
        == before["actions_by_status"].get("done", 0) + 2
    )
    assert (
        after["actions_by_decision"]["direct"]
        == before["actions_by_decision"].get("direct", 0) + 3
    )
    # Cross-invariant over the WHOLE report: executed rows never disagree
    # with the status context (same done population, same origin).
    assert (
        sum(item["done_actions"] for item in after["rows"])
        == after["actions_by_status"]["done"]
    )


def test_not_churned_and_censored_buckets_partition_the_null_rest(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """A mature negative reads as not_churned and a censored observation
    (censored_at present, no outcome) reads as censored — the NULL rest
    of the outcomes splits on the censoring marker (issue #19)."""
    before = predict_client.get(_REPORT_URL).json()
    # not_churned: a mature window seeded through the service, then the
    # negative recorded by the outcome service (the HTTP path would
    # refuse it: the API-stamped window is still open).
    with _service_db(migrated_db_url) as session:
        negative_prediction = str(_seed_prediction(session, _ext()).id)
    negative_action: str = _post_action(
        predict_client,
        negative_prediction,
        _key(),
        _create_body(negative_prediction, action_type="offer_discount"),
    ).json()["id"]
    assert (
        _patch_action(
            predict_client, negative_action, _key(), _patch_body()
        ).status_code
        == 200
    )
    with _service_db(migrated_db_url) as session:
        _record_outcome(session, uuid.UUID(negative_prediction), actual_churn=False)
    # censored: the formal absence marker, no outcome at all.
    with _service_db(migrated_db_url) as session:
        censored_prediction = _seed_prediction(session, _ext())
        _censor(session, censored_prediction)
        censored_prediction_id = str(censored_prediction.id)
    censored_action: str = _post_action(
        predict_client,
        censored_prediction_id,
        _key(),
        _create_body(censored_prediction_id, action_type="plan_change"),
    ).json()["id"]
    assert (
        _patch_action(
            predict_client, censored_action, _key(), _patch_body()
        ).status_code
        == 200
    )

    after = predict_client.get(_REPORT_URL).json()
    offer_rows = [
        row for row in after["rows"] if row["action_type"] == "offer_discount"
    ]
    assert len(offer_rows) == 1
    offer_row = offer_rows[0]
    assert offer_row["done_actions"] == 1
    assert offer_row["not_churned"] == 1
    assert offer_row["churned"] == 0
    assert offer_row["censored"] == 0
    assert offer_row["without_outcome"] == 0
    plan_rows = [row for row in after["rows"] if row["action_type"] == "plan_change"]
    assert len(plan_rows) == 1
    plan_row = plan_rows[0]
    assert plan_row["done_actions"] == 1
    assert plan_row["censored"] == 1
    assert plan_row["churned"] == 0
    assert plan_row["not_churned"] == 0
    assert plan_row["without_outcome"] == 0
    for bucketed in (offer_row, plan_row):
        assert bucketed["done_actions"] == (
            bucketed["churned"]
            + bucketed["not_churned"]
            + bucketed["censored"]
            + bucketed["without_outcome"]
        )
    assert (
        after["actions_by_status"]["done"]
        == before["actions_by_status"].get("done", 0) + 2
    )
    assert (
        after["actions_by_decision"]["direct"]
        == before["actions_by_decision"].get("direct", 0) + 2
    )


def test_rows_group_by_action_type(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """Two executed action types land as two separate rows — the
    aggregation is per action type, never a single merged bucket (the
    GROUP BY killer, issue #19)."""
    before = predict_client.get(_REPORT_URL).json()
    call_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    call_action: str = _post_action(
        predict_client, call_prediction, _key(), _create_body(call_prediction)
    ).json()["id"]
    assert (
        _patch_action(predict_client, call_action, _key(), _patch_body()).status_code
        == 200
    )
    email_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    email_action: str = _post_action(
        predict_client,
        email_prediction,
        _key(),
        _create_body(email_prediction, action_type="email"),
    ).json()["id"]
    assert (
        _patch_action(predict_client, email_action, _key(), _patch_body()).status_code
        == 200
    )

    after = predict_client.get(_REPORT_URL).json()
    types = [row["action_type"] for row in after["rows"]]
    assert len(types) == len(set(types))  # exactly one row per action type
    assert {"call", "email"} <= set(types)
    before_counts = {row["action_type"]: row["done_actions"] for row in before["rows"]}
    after_counts = {row["action_type"]: row["done_actions"] for row in after["rows"]}
    # Each fresh action joins its OWN type's row — the counts moved one by
    # one, never merged into a single bucket.
    assert after_counts["call"] == before_counts.get("call", 0) + 1
    assert after_counts["email"] == before_counts.get("email", 0) + 1
    assert (
        sum(row["done_actions"] for row in after["rows"])
        == after["actions_by_status"]["done"]
    )


def test_default_origin_is_prospective_and_other_origins_stay_out(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """The server default is prospective (like the prediction listing): an
    executed action over a historical_test prediction never leaks into
    the default report and appears only under the explicit origin."""
    default_before = predict_client.get(_REPORT_URL).json()
    with _service_db(migrated_db_url) as session:
        historical_prediction = str(
            _seed_prediction(session, _ext(), origin=DataOrigin.HISTORICAL_TEST).id
        )
    historical_action: str = _post_action(
        predict_client,
        historical_prediction,
        _key(),
        _create_body(historical_prediction, action_type="call"),
    ).json()["id"]
    assert (
        _patch_action(
            predict_client, historical_action, _key(), _patch_body()
        ).status_code
        == 200
    )

    default_after = predict_client.get(_REPORT_URL).json()
    assert default_after == default_before  # the historical action leaks nowhere
    explicit = predict_client.get(
        _REPORT_URL, params={"data_origin": "historical_test"}
    )
    assert explicit.status_code == 200
    body = explicit.json()
    assert body["data_origin"] == "historical_test"
    # The historical population of the module is exactly this test's row.
    assert [row["action_type"] for row in body["rows"]] == ["call"]
    row = body["rows"][0]
    assert row["done_actions"] == 1
    assert row["without_outcome"] == 1  # no outcome recorded for it
    assert row["churned"] == 0
    assert row["not_churned"] == 0
    assert row["censored"] == 0
    # Enum-key serialization is locked here: plain values, never class
    # names ("done", not "ActionStatus.DONE").
    assert body["actions_by_status"] == {"done": 1}
    assert body["actions_by_decision"] == {"direct": 1}
    assert (
        sum(item["done_actions"] for item in body["rows"])
        == body["actions_by_status"]["done"]
    )


def test_selection_context_reports_decisions_without_actions(
    predict_client: TestClient,
) -> None:
    """C4: rejected and manual_review decisions — which carry no action
    and no outcome — still count in actions_by_decision: the selection
    context reports how the whole population was decided (issue #19)."""
    before = predict_client.get(_REPORT_URL).json()
    rejected_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    rejected = predict_client.post(
        "/api/v1/actions",
        json={
            "prediction_id": rejected_prediction,
            "decision": "rejected",
            "decision_reason": "outside the contact budget",
            "created_by": "analyst-a",
        },
        headers={"Idempotency-Key": _key()},
    )
    assert rejected.status_code == 201
    review_prediction: str = _post_prediction(predict_client, _ext()).json()[
        "prediction_id"
    ]
    review = predict_client.post(
        "/api/v1/actions",
        json={
            "prediction_id": review_prediction,
            "decision": "manual_review",
            "created_by": "analyst-a",
        },
        headers={"Idempotency-Key": _key()},
    )
    assert review.status_code == 201

    after = predict_client.get(_REPORT_URL).json()
    assert (
        after["actions_by_decision"]["rejected"]
        == before["actions_by_decision"].get("rejected", 0) + 1
    )
    assert (
        after["actions_by_decision"]["manual_review"]
        == before["actions_by_decision"].get("manual_review", 0) + 1
    )
    assert after["rows"] == before["rows"]  # neither decision creates an action
    assert after["actions_by_status"] == before["actions_by_status"]


def test_report_shape_carries_no_effect_claim(predict_client: TestClient) -> None:
    """C5: the response shape is frozen — the six top-level keys, the six
    row keys of raw counts and the four note fields — with no effect,
    ROI or incremental field to fill, and the non-causal note always
    present and non-empty (ADR-0011)."""
    body = predict_client.get(_REPORT_URL).json()
    assert set(body) == {
        "report_name",
        "data_origin",
        "rows",
        "actions_by_status",
        "actions_by_decision",
        "notes",
    }
    for row in body["rows"]:
        assert set(row) == {
            "action_type",
            "done_actions",
            "churned",
            "not_churned",
            "censored",
            "without_outcome",
        }
    assert set(body["notes"]) == {
        "selection_note",
        "maturity_note",
        "uncertainty_note",
        "non_causal_note",
    }
    assert body["notes"]["non_causal_note"].strip() != ""
    assert "ADR-0011" in body["notes"]["non_causal_note"]
    effect_tokens = ("roi", "effect", "incremental", "uplift", "efficacy")
    keys = (
        [key for key in body]
        + [key for row in body["rows"] for key in row]
        + list(body["notes"])
    )
    assert not any(token in key for key in keys for token in effect_tokens)


def test_openapi_declares_the_report_route(predict_client: TestClient) -> None:
    """The report path is declared in the contract with exactly the common
    error responses — no 404 (an empty population is a 200 report) and no
    503 (no route needs the model) — and without the Idempotency-Key the
    write routes require (read-only aggregation, issue #19)."""
    spec = predict_client.get("/api/openapi.json").json()
    report = spec["paths"]["/api/v1/actions/outcomes-report"]["get"]
    assert set(report["responses"]) == {"200", "422", "500"}
    report_ref: str = report["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    assert report_ref.endswith("RetentionActionOutcomesReport")
    assert report["tags"] == ["actions"]
    query_params = {
        parameter["name"]
        for parameter in report["parameters"]
        if parameter["in"] == "query"
    }
    assert query_params == {"data_origin"}
    origin_param = next(
        parameter
        for parameter in report["parameters"]
        if parameter["name"] == "data_origin"
    )
    assert origin_param["required"] is False
    assert origin_param["schema"]["default"] == "prospective"
    required_headers = [
        parameter
        for parameter in report["parameters"]
        if parameter["in"] == "header" and parameter["required"]
    ]
    assert required_headers == []  # read-only: no Idempotency-Key
