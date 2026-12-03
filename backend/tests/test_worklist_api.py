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

import httpx
from fastapi.testclient import TestClient

from app.models import DataOrigin
from tests.conftest import PredictionSeeder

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
    return client.get("/api/v1/worklist", params=params)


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
    assert _page_ids(_worklist(predict_client, model_version=seeder.marker)) == [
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
    ids = _page_ids(_worklist(predict_client, model_version=seeder.marker))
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
    ids = _page_ids(_worklist(predict_client, model_version=seeder.marker))
    assert ids == [str(other), str(current)]  # 20.0 then 5.0; 360.0 gone
    assert str(superseded) not in ids
    assert body["total"] == 2
