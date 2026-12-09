"""HTTP layer of the customer read API: the listing (issue #24).

Thin routes over the fixed-shape queries of ``app.services.customer_queries``:
the listing searches by case-insensitive prefix with a literal-wildcard
rule. Rows are seeded through the real services via the shared
``seeder`` fixture, and a customer without predictions is registered
through the real service as well.

This module commits rows it never deletes, so — like the action HTTP
suite — it runs against its OWN migrated database: the
``migrated_db_url`` fixture below shadows the suite-wide one. The 360
view tests (sections, actions, the OpenAPI sentinel and the N+1
instrument) complete this module in the next commit of the branch.
"""

import uuid
from collections.abc import Iterator

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import DataOrigin
from app.services.customers import register_customer
from tests.conftest import (
    PredictionSeeder,
    _alembic_config,
    _create_database,
    _drop_database,
    _require_postgres,
)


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
