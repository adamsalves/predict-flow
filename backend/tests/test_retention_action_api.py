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

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.models import RetentionActionIdempotency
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
