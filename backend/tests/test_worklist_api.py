"""GET /worklist: the exposure-ranked contact queue (issue #18).

The monthly bill the current prediction puts at stake
(``churn_probability × monthly_charges``, computed by the indexed SQL
expression in float8) ranks the queue DESC NULLS LAST with the ``id``
tie-break: predictions whose snapshot lacks the charge go last and pages
never repeat or skip rows. The queue is prospective by default,
identified and current only — anonymous sandbox rows and superseded
predictions never appear. Rows are seeded through the real services
(shared ``seeder`` fixture) and removed after each test.
"""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.models import DataOrigin
from tests.conftest import SAMPLE_INPUT, PredictionSeeder

# (probability, monthly_charges) pairs whose exposure ranking reproduces
# neither factor alone and whose seed order diverges from the sort key.
CASES: list[tuple[float, float]] = [
    (0.10, 500.0),  #  50.0 — biggest charge, smallest exposure
    (0.60, 300.0),  # 180.0 — top of the queue
    (0.80, 100.0),  #  80.0
    (0.20, 350.0),  #  70.0
    (0.30, 400.0),  # 120.0
    (0.40, 250.0),  # 100.0 — tie group: same product, different factors
    (0.50, 200.0),  # 100.0 — tie group: same product, different factors
]


def _worklist(client: TestClient, **params: str | int) -> httpx.Response:
    response: httpx.Response = client.get("/api/v1/worklist", params=params)
    return response


def _page_ids(response: httpx.Response) -> list[str]:
    return [str(item["prediction_id"]) for item in response.json()["items"]]


def test_ordering_ranks_by_exposure_with_id_tiebreak(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The queue follows the indexed exposure expression, never one factor
    alone: exposure DESC, ``id`` ASC under a real tie (the tie group
    shares the product with different factors), and the served exposure
    equals the factors' product for every item."""
    seeded = [
        (
            seeder.add(
                customer_id_ext=f"wl-{seeder.marker}-{index}",
                churn_probability=probability,
                monthly_charges=charges,
            ),
            probability,
            charges,
        )
        for index, (probability, charges) in enumerate(CASES)
    ]
    body = _worklist(predict_client, model_version=seeder.marker).json()
    assert body["total"] == len(CASES)
    assert body["limit"] == 20  # the WORKLIST_CAPACITY default page
    expected = sorted(seeded, key=lambda row: (-(row[1] * row[2]), str(row[0])))
    assert [str(item["prediction_id"]) for item in body["items"]] == [
        str(row[0]) for row in expected
    ]
    for item, (prediction_id, probability, charges) in zip(
        body["items"], expected, strict=True
    ):
        assert item["prediction_id"] == str(prediction_id)
        # Exact float equality: the SQL product is float8, the test
        # product is float64 — the same IEEE arithmetic (measured
        # equivalent over the live historical_test base).
        assert item["monthly_exposure"] == probability * charges
        assert item["monthly_charges"] == charges
        assert item["churn_probability"] == probability


def test_prediction_without_monthly_charges_sorts_last(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """A snapshot without ``MonthlyCharges`` leaves the generated column
    NULL (no CHECK blocks it) and NULLS LAST keeps it off the top: a high
    probability alone never leads the queue, and the item serves both
    exposure fields as None."""
    blind = seeder.add(customer_id_ext=f"blind-{seeder.marker}", churn_probability=0.99)
    billed = [
        seeder.add(
            customer_id_ext=f"bill-{seeder.marker}-{index}",
            churn_probability=0.30,
            monthly_charges=100.0 * (index + 1),
        )
        for index in range(3)
    ]
    body = _worklist(predict_client, model_version=seeder.marker).json()
    ids = [str(item["prediction_id"]) for item in body["items"]]
    # Billed exposures are 90.0, 60.0, 30.0 — descending by construction.
    assert ids[:-1] == [str(prediction) for prediction in reversed(billed)]
    assert ids[-1] == str(blind)
    last = body["items"][-1]
    assert last["monthly_charges"] is None
    assert last["monthly_exposure"] is None


def test_default_origin_is_prospective_with_explicit_queues(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """Server-side origin default (D21, ADR-0006): without parameters the
    queue ranks only the identified prospective current rows;
    ``demo_backfill`` and ``historical_test`` are separate queues, visible
    only by explicit request."""
    named = seeder.add(customer_id_ext=f"wl-{seeder.marker}")
    demo = seeder.add(
        customer_id_ext=f"demo-{seeder.marker}", origin=DataOrigin.DEMO_BACKFILL
    )
    historical = seeder.add(
        customer_id_ext=f"hist-{seeder.marker}", origin=DataOrigin.HISTORICAL_TEST
    )
    default_page = _worklist(predict_client, model_version=seeder.marker)
    assert _page_ids(default_page) == [str(named)]
    assert _page_ids(
        _worklist(predict_client, origin="demo_backfill", model_version=seeder.marker)
    ) == [str(demo)]
    assert _page_ids(
        _worklist(predict_client, origin="historical_test", model_version=seeder.marker)
    ) == [str(historical)]


def test_anonymous_rows_never_enter_the_worklist(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The identity exclusion is unconditional (D19): the sandbox row stays
    out while the identified current row is ranked — the page cannot be
    emptied nor the sandbox surfaced by any mutation of the exclusions."""
    anonymous = seeder.add(customer_id_ext=None)
    named = seeder.add(customer_id_ext=f"wl-{seeder.marker}")
    response = _worklist(predict_client, model_version=seeder.marker)
    assert _page_ids(response) == [str(named)]
    assert str(anonymous) not in _page_ids(response)


def test_superseded_predictions_leave_the_queue(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """``is_current`` is fixed, not a parameter (D21): a superseded
    prediction disappears entirely and the fresh one re-ranks the
    customer's currency — the old exposure never shadows the queue."""
    ext = f"wl-{seeder.marker}"
    superseded = seeder.add(
        customer_id_ext=ext, churn_probability=0.90, monthly_charges=400.0
    )
    current = seeder.add(
        customer_id_ext=ext, churn_probability=0.10, monthly_charges=50.0
    )
    other = seeder.add(
        customer_id_ext=f"other-{seeder.marker}",
        churn_probability=0.20,
        monthly_charges=100.0,
    )
    body = _worklist(predict_client, model_version=seeder.marker).json()
    ids = [str(item["prediction_id"]) for item in body["items"]]
    assert ids == [str(other), str(current)]  # 20.0 then 5.0; 360.0 gone
    assert str(superseded) not in ids
    assert body["total"] == 2


def test_risk_band_filter_reads_the_stored_band(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """The optional band filter reads the band recorded on the row (D21),
    never a recomputation: high and low are separate slices and no filter
    ranks both."""
    high = seeder.add(
        customer_id_ext=f"high-{seeder.marker}",
        churn_probability=0.80,
        risk_band="high",
        monthly_charges=100.0,
    )
    low = seeder.add(
        customer_id_ext=f"low-{seeder.marker}",
        churn_probability=0.10,
        risk_band="low",
        monthly_charges=300.0,
    )
    assert _page_ids(
        _worklist(predict_client, risk_band="high", model_version=seeder.marker)
    ) == [str(high)]
    assert _page_ids(
        _worklist(predict_client, risk_band="low", model_version=seeder.marker)
    ) == [str(low)]
    both = _worklist(predict_client, model_version=seeder.marker).json()
    assert [str(item["prediction_id"]) for item in both["items"]] == [
        str(high),
        str(low),
    ]  # exposure 80.0 ranks above 30.0 — the filter composes with the order
    assert both["total"] == 2


def test_model_version_filter_matches_trimmed_value(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """Version filter normalizes input like the recorded values (#7)."""
    old = seeder.add(
        customer_id_ext=f"a-{seeder.marker}",
        model_version=f"{seeder.marker}-old",
        monthly_charges=100.0,
    )
    new = seeder.add(customer_id_ext=f"b-{seeder.marker}", monthly_charges=200.0)
    assert _page_ids(_worklist(predict_client, model_version=seeder.marker)) == [
        str(new)
    ]
    assert _page_ids(
        _worklist(predict_client, model_version=f"  {seeder.marker}  ")
    ) == [str(new)]
    assert _page_ids(
        _worklist(predict_client, model_version=f"{seeder.marker}-old")
    ) == [str(old)]


def test_worklist_capacity_wires_the_default_page(
    predict_client: TestClient,
    seeder: PredictionSeeder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``WORKLIST_CAPACITY`` decides the default page end-to-end (env →
    settings → endpoint); an explicit ``limit`` still wins and obeys the
    #40 bounds."""
    for index in range(5):
        seeder.add(
            customer_id_ext=f"cap-{seeder.marker}-{index}",
            churn_probability=0.10 * (index + 1),
            monthly_charges=100.0,
        )
    monkeypatch.setenv("WORKLIST_CAPACITY", "3")
    get_settings.cache_clear()
    try:
        body = _worklist(predict_client, model_version=seeder.marker).json()
        assert body["limit"] == 3
        assert len(body["items"]) == 3
        explicit = _worklist(
            predict_client, model_version=seeder.marker, limit=5
        ).json()
        assert explicit["limit"] == 5
        assert len(explicit["items"]) == 5
    finally:
        get_settings.cache_clear()


def test_default_page_allows_capacity_above_max_page_size(
    predict_client: TestClient,
    seeder: PredictionSeeder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A capacity above ``MAX_PAGE_SIZE`` sizes the default page (the
    operator's configured queue) while an explicit ``limit`` still obeys the
    #40 bound — the asymmetric edge documented in the README."""
    for index in range(2):
        seeder.add(
            customer_id_ext=f"cap-big-{seeder.marker}-{index}",
            churn_probability=0.20,
            monthly_charges=100.0,
        )
    monkeypatch.setenv("WORKLIST_CAPACITY", "150")
    get_settings.cache_clear()
    try:
        body = _worklist(predict_client, model_version=seeder.marker).json()
        assert body["limit"] == 150
        assert len(body["items"]) == 2
        out_of_bounds = _worklist(
            predict_client, model_version=seeder.marker, limit=150
        )
        assert out_of_bounds.status_code == 422
        assert out_of_bounds.json()["error"]["code"] == "validation_error"
    finally:
        get_settings.cache_clear()


def test_out_of_bounds_params_fail_with_envelope(predict_client: TestClient) -> None:
    """Pagination bounds and the band domain are validated (D20/D21):
    ``limit=0``, ``limit=101``, a negative ``offset`` and an unknown band
    are 422s in the common envelope, never silent clamps."""
    for params in (
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"risk_band": "mid"},
    ):
        response = _worklist(predict_client, **params)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"


def test_total_spans_the_eligible_base_and_pages_walk_completely(
    predict_client: TestClient, seeder: PredictionSeeder
) -> None:
    """``total`` counts the whole eligible base, not the page, and the
    total order by (exposure, id) lets a limited walk never repeat or skip
    a row — deterministically across repeated scans."""
    seeded = [
        seeder.add(
            customer_id_ext=f"walk-{seeder.marker}-{index}",
            churn_probability=0.10 * (index % 5 + 1),
            monthly_charges=100.0 * (index + 1),
        )
        for index in range(7)
    ]

    def walk() -> tuple[list[str], list[float]]:
        ids: list[str] = []
        exposures: list[float] = []
        for offset in (0, 3, 6):
            body = _worklist(
                predict_client, model_version=seeder.marker, limit=3, offset=offset
            ).json()
            assert body["total"] == 7
            ids.extend(str(item["prediction_id"]) for item in body["items"])
            exposures.extend(item["monthly_exposure"] for item in body["items"])
        return ids, exposures

    first_ids, first_exposures = walk()
    second_ids, _ = walk()
    assert len(first_ids) == len(set(first_ids)) == 7
    assert set(first_ids) == {str(prediction) for prediction in seeded}
    assert first_ids == second_ids  # deterministic
    assert first_exposures == sorted(first_exposures, reverse=True)


def test_target_limits_mirror_the_predict_response(
    predict_client: TestClient,
) -> None:
    """The queue serves the SAME target limitations and scope note the
    prediction served (ADR-0009): exposure ranks a probability of a
    historical label against a recorded bill — never a live forecast."""
    key = f"wl-limit-{uuid.uuid4()}"
    predict_response = predict_client.post(
        "/api/v1/predict",
        json=SAMPLE_INPUT,
        headers={"Idempotency-Key": key},
    )
    assert predict_response.status_code == 201
    predicted = predict_response.json()
    body = _worklist(predict_client).json()
    assert body["target_limitations"] == predicted["target_limitations"]
    assert body["scope_note"] == predicted["scope_note"]


def test_worklist_requires_the_loaded_model(client: TestClient) -> None:
    """Without the lifespan-loaded model the queue cannot serve its target
    limitations: 503 in the envelope, like the predict route (ADR-0003)."""
    response = _worklist(client)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"


def test_worklist_capacity_rejects_non_positive_values() -> None:
    """``WORKLIST_CAPACITY`` keeps the ``ge=1`` floor: zero and negative
    values are settings errors, never a broken default page."""
    assert Settings().WORKLIST_CAPACITY == 20
    for invalid in (0, -5):
        with pytest.raises(ValidationError):
            Settings(WORKLIST_CAPACITY=invalid)
