"""HTTP layer of the CSV import (issue #22, PR 3/3).

Thin route over the idempotent engine: the multipart envelope is
declared with ``Form``/``File``, the byte cap is a pre-read edge
middleware, and everything else (validation, dedupe, replay, conflicts)
lives in the service — these tests prove the WIRING the service suite cannot see:
status codes (201 fresh / 200 replay or dry run / 400 / 409 / 413 /
422), the OpenAPI multipart contract, the pre-read cap firing before any
body parse, and the access log carrying no payload.

Like the retention action suite, these tests COMMIT rows through the
real HTTP app, so the module runs against its OWN migrated database
(the ``migrated_db_url`` fixture below shadows the suite-wide one — the
PR #75 pattern). Every test owns a unique ``pf-api-<hex8>`` marker for
external ids and idempotency keys, and cleanup deletes its universe in
FK order. Synthetic CSVs reuse the service suite's row/file helpers; the
real Telco file stays out of the HTTP suite on purpose (the full-import
proof lives at the engine level and costs ~5 s per call).
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from starlette.types import Message, Receive, Scope, Send

from app.api.body_limit import (
    IMPORT_PATH,
    ImportBodyLimitExceeded,
    ImportBodyLimitMiddleware,
)
from app.core.config import get_settings
from app.core.logging import JsonFormatter
from app.models import ChurnPrediction, Customer, CustomerImport, CustomerService
from app.services.customer_import import _inflight_guard
from tests.conftest import (
    _alembic_config,
    _create_database,
    _drop_database,
    _require_postgres,
)
from tests.test_customer_import_service import _file, _row
from tests.test_request_context import _access_records

IMPORT_URL = "/api/v1/customers/import"
# One byte over the default IMPORT_MAX_BYTES cap (config.py).
MAX_BYTES_DEFAULT = 2_097_152


@pytest.fixture(scope="module")
def migrated_db_url() -> Iterator[str]:
    """A module-wide migrated database, created and dropped here.

    The import commits registry rows, customers and snapshots through
    the real HTTP app — the suite-wide database must stay untouched
    (same isolation as the engine suite).
    """
    _require_postgres()
    name, url = _create_database()
    command.upgrade(_alembic_config(url), "head")
    try:
        yield url
    finally:
        _drop_database(name)


class _Universe:
    """One test's private universe inside the module database.

    Everything the test creates carries the marker — external ids and
    idempotency keys — so cleanup deletes it in FK order without
    touching the other tests' rows.
    """

    def __init__(self, url: str) -> None:
        self._url = url
        self.marker = f"pf-api-{uuid.uuid4().hex[:8]}"
        self._serial = 0

    def key(self) -> str:
        self._serial += 1
        return f"{self.marker}-k{self._serial}"

    def ext(self) -> str:
        self._serial += 1
        return f"{self.marker}-c{self._serial:04d}"

    def cleanup(self) -> None:
        pattern = f"{self.marker}%"
        engine = create_engine(self._url)
        try:
            with Session(engine) as session:
                session.execute(
                    sa.delete(ChurnPrediction).where(
                        ChurnPrediction.customer_id.in_(
                            select(Customer.id).where(
                                Customer.customer_id_ext.like(pattern)
                            )
                        )
                    )
                )
                session.execute(
                    sa.delete(CustomerService).where(
                        CustomerService.customer_id.in_(
                            select(Customer.id).where(
                                Customer.customer_id_ext.like(pattern)
                            )
                        )
                    )
                )
                session.execute(
                    sa.delete(Customer).where(Customer.customer_id_ext.like(pattern))
                )
                session.execute(
                    sa.delete(CustomerImport).where(
                        CustomerImport.idempotency_key.like(pattern)
                    )
                )
                session.commit()
        finally:
            engine.dispose()


@pytest.fixture
def universe(migrated_db_url: str) -> Iterator[_Universe]:
    universe = _Universe(migrated_db_url)
    try:
        yield universe
    finally:
        universe.cleanup()


def _upload(
    client: TestClient,
    raw: bytes,
    key: str,
    *,
    dry_run: bool = False,
    author: str | None = None,
) -> httpx.Response:
    """One multipart POST of a CSV file with the declared form fields."""
    data: dict[str, str] = {"dry_run": str(dry_run).lower()}
    if author is not None:
        data["author"] = author
    resp: httpx.Response = client.post(
        IMPORT_URL,
        files={"file": ("customers.csv", raw, "text/csv")},
        data=data,
        headers={"Idempotency-Key": key},
    )
    return resp


def _count(url: str, statement: sa.Select[int]) -> int:
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            total: int | None = session.scalar(statement)
            assert total is not None  # a count always yields one row
    finally:
        engine.dispose()
    return total


def _customer_exts(url: str, marker: str) -> set[str]:
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            found: set[str] = set(
                session.scalars(
                    select(Customer.customer_id_ext).where(
                        Customer.customer_id_ext.like(f"{marker}%")
                    )
                ).all()
            )
    finally:
        engine.dispose()
    return found


def _snapshot_count(url: str, marker: str) -> int:
    return _count(
        url,
        select(func.count(CustomerService.id))
        .join(Customer, Customer.id == CustomerService.customer_id)
        .where(Customer.customer_id_ext.like(f"{marker}%")),
    )


def _registry_count(url: str, marker: str) -> int:
    return _count(
        url,
        select(func.count(CustomerImport.id)).where(
            CustomerImport.idempotency_key.like(f"{marker}%")
        ),
    )


def _error_code(response: httpx.Response) -> str:
    body = response.json()["error"]
    assert isinstance(body["code"], str)
    return str(body["code"])


@contextmanager
def _small_cap(monkeypatch: pytest.MonkeyPatch, value: int) -> Iterator[None]:
    """Patch ``IMPORT_MAX_BYTES`` via env with the settings cache cleared
    on both ends: the cap middleware re-reads ``get_settings`` per
    request, so the next request sees the patched value — and the next
    test sees the default again."""
    monkeypatch.setenv("IMPORT_MAX_BYTES", str(value))
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def test_openapi_documents_import_contract(predict_client: TestClient) -> None:
    """The OpenAPI contract (ADR-0007): the multipart body carries exactly
    the declared fields with ``dry_run`` required, the status family is
    {200 replay/dry run, 201 fresh, 400 malformed, 409 conflict, 413
    payload, 422 limits, 500} — and 429/503 stay OUT (no semaphore and no
    model on this path)."""
    spec = predict_client.get("/api/openapi.json").json()
    operation = spec["paths"]["/api/v1/customers/import"]["post"]
    documented = set(operation["responses"])
    assert {"200", "201", "400", "409", "413", "422", "500"} <= documented
    assert "429" not in documented  # no concurrency gate on the import
    assert "503" not in documented  # no model on the import path
    body = operation["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert body["$ref"].endswith("/Body_import_customers_api_v1_customers_import_post")
    schema = spec["components"]["schemas"][body["$ref"].split("/")[-1]]
    # Form-field drift: exactly the three declared fields, nothing extra.
    assert set(schema["properties"]) == {"file", "dry_run", "author"}
    file_schema = schema["properties"]["file"]
    assert file_schema["type"] == "string"
    assert file_schema["contentMediaType"] == "application/octet-stream"
    assert schema["properties"]["dry_run"]["type"] == "boolean"
    author_schema = schema["properties"]["author"]
    assert author_schema["type"] == "string"
    assert author_schema["maxLength"] == 100  # the HTTP author cap
    # dry_run required: a casual POST without the flag never writes.
    assert set(schema["required"]) == {"file", "dry_run"}


def test_dry_run_via_http_writes_nothing(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """A dry run through the route is 200 with a full report and zero
    writes — not even a registry row (issue #22, D18/D29): the counts of
    customers, snapshots and imports are the same before and after."""
    exts = [universe.ext() for _ in range(2)]
    raw = _file([_row(ext) for ext in exts])
    before = (
        len(_customer_exts(migrated_db_url, universe.marker)),
        _snapshot_count(migrated_db_url, universe.marker),
        _registry_count(migrated_db_url, universe.marker),
    )
    assert before == (0, 0, 0)
    resp = _upload(predict_client, raw, universe.key(), dry_run=True)
    assert resp.status_code == 200
    report = resp.json()
    assert report["dry_run"] is True
    assert report["import_id"] is None
    assert report["status"] is None
    assert report["counts"]["total"] == 2
    assert report["counts"]["inserted"] == 2
    after = (
        len(_customer_exts(migrated_db_url, universe.marker)),
        _snapshot_count(migrated_db_url, universe.marker),
        _registry_count(migrated_db_url, universe.marker),
    )
    assert after == before


def test_import_via_http_persists_and_reports(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """A fresh import through the route is 201 with the completed report
    and the rows on the bank (customers, snapshots, registry): the
    default author applies and the origin is ``demo_import``."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    resp = _upload(predict_client, raw, universe.key())
    assert resp.status_code == 201
    report = resp.json()
    assert report["dry_run"] is False
    assert report["status"] == "completed"
    assert report["import_id"] is not None
    assert report["origin"] == "demo_import"
    assert report["author"] == "csv-import"  # the absent author's default
    assert report["counts"]["total"] == 1
    assert report["counts"]["inserted"] == 1
    assert _customer_exts(migrated_db_url, universe.marker) == {ext}
    assert _snapshot_count(migrated_db_url, universe.marker) == 1
    assert _registry_count(migrated_db_url, universe.marker) == 1


def test_replay_answers_byte_identically_over_http(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """Same key, same file through the route: the retry replays the
    persisted report as 200 with the EXACT body of the 201 — no
    reprocessing, no duplicate rows (issue #22, D4/D30)."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key = universe.key()
    first = _upload(predict_client, raw, key)
    assert first.status_code == 201
    second = _upload(predict_client, raw, key)
    assert second.status_code == 200
    assert second.json() == first.json()  # byte-identical replay
    assert _registry_count(migrated_db_url, universe.marker) == 1
    assert _snapshot_count(migrated_db_url, universe.marker) == 1


def test_same_key_divergent_file_conflicts_over_http(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """The same key with a different file is 409 ``idempotency_conflict``
    through the route: the file IS the payload (issue #22, D4)."""
    ext = universe.ext()
    key = universe.key()
    first = _upload(predict_client, _file([_row(ext)]), key)
    assert first.status_code == 201
    divergent = _upload(predict_client, _file([_row(ext, MonthlyCharges="1.0")]), key)
    assert divergent.status_code == 409
    assert _error_code(divergent) == "idempotency_conflict"
    assert _registry_count(migrated_db_url, universe.marker) == 1


def test_same_key_in_flight_conflicts_over_http(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """With the key's in-flight slot held, the route answers 409
    ``concurrency_conflict`` — the deterministic wiring from the guard to
    the envelope (the 2-thread race itself is proven at the engine
    level). After the guard releases, the same call converges."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    key = universe.key()
    with _inflight_guard(key):
        resp = _upload(predict_client, raw, key)
        assert resp.status_code == 409
        assert _error_code(resp) == "concurrency_conflict"
        assert _registry_count(migrated_db_url, universe.marker) == 0
    converged = _upload(predict_client, raw, key)
    assert converged.status_code == 201
    assert _registry_count(migrated_db_url, universe.marker) == 1


def test_author_empty_value_behaves_as_absent(
    predict_client: TestClient, universe: _Universe
) -> None:
    """An empty-string form field behaves exactly like an absent one
    (measured FastAPI behavior, pinned here): the default author applies
    instead of failing validation."""
    ext = universe.ext()
    raw = _file([_row(ext)])
    resp = _upload(predict_client, raw, universe.key(), dry_run=True, author="")
    assert resp.status_code == 200
    assert resp.json()["author"] == "csv-import"


def test_author_trim_blank_and_caps(
    predict_client: TestClient, universe: _Universe
) -> None:
    """The author annotation (D29): trimmed before the length check, so a
    blank is 422 (strip removed → the value passes ``min_length`` and the
    engine raises its bare ``ValueError`` → 500), 101 chars is 422, 100
    chars passes, and surrounding spaces are trimmed in the report."""
    raw = _file([_row(universe.ext())])
    trimmed = _upload(
        predict_client,
        raw,
        universe.key(),
        dry_run=True,
        author="  alice  ",
    )
    assert trimmed.status_code == 200
    assert trimmed.json()["author"] == "alice"
    blank = _upload(predict_client, raw, universe.key(), dry_run=True, author="   ")
    assert blank.status_code == 422
    assert _error_code(blank) == "validation_error"
    overlong = _upload(
        predict_client, raw, universe.key(), dry_run=True, author="a" * 101
    )
    assert overlong.status_code == 422
    assert _error_code(overlong) == "validation_error"
    capped = _upload(
        predict_client, raw, universe.key(), dry_run=True, author="a" * 100
    )
    assert capped.status_code == 200
    assert capped.json()["author"] == "a" * 100


def test_idempotency_key_missing_or_blank_rejected(
    predict_client: TestClient, universe: _Universe
) -> None:
    """Missing or blank ``Idempotency-Key`` is 422 ``validation_error`` in
    the envelope (the shared annotation, issue #40), and the envelope's
    ``request_id`` matches the response header."""
    raw = _file([_row(universe.ext())])
    missing = predict_client.post(
        IMPORT_URL,
        files={"file": ("customers.csv", raw, "text/csv")},
        data={"dry_run": "true"},
    )
    blank = predict_client.post(
        IMPORT_URL,
        files={"file": ("customers.csv", raw, "text/csv")},
        data={"dry_run": "true"},
        headers={"Idempotency-Key": "   "},
    )
    for resp in (missing, blank):
        assert resp.status_code == 422
        assert _error_code(resp) == "validation_error"
        assert resp.json()["error"]["request_id"] == resp.headers["x-request-id"]


def test_dry_run_is_required(predict_client: TestClient, universe: _Universe) -> None:
    """A POST without the ``dry_run`` flag is 422 — the intent must be
    explicit, so a casual request never writes by accident (D29)."""
    resp = predict_client.post(
        IMPORT_URL,
        files={"file": ("customers.csv", _file([_row(universe.ext())]), "text/csv")},
        headers={"Idempotency-Key": universe.key()},
    )
    assert resp.status_code == 422
    assert _error_code(resp) == "validation_error"


def test_file_is_required(predict_client: TestClient, universe: _Universe) -> None:
    """A POST without the ``file`` part is 422 ``validation_error``."""
    resp = predict_client.post(
        IMPORT_URL,
        data={"dry_run": "true"},
        headers={"Idempotency-Key": universe.key()},
    )
    assert resp.status_code == 422
    assert _error_code(resp) == "validation_error"


def test_row_cap_refused_with_too_many_lines(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """One row over ``IMPORT_MAX_ROWS`` is 422 ``import_too_many_rows``
    through the route, and the refusal precedes any registry row."""
    exts = [f"{universe.marker}-c{i:05d}" for i in range(10_001)]
    resp = _upload(predict_client, _file([_row(ext) for ext in exts]), universe.key())
    assert resp.status_code == 422
    assert _error_code(resp) == "import_too_many_rows"
    assert _registry_count(migrated_db_url, universe.marker) == 0


@pytest.mark.parametrize(
    ("content", "label"),
    [
        (b"customerID,gender,UnknownCol\nc1,Female,x\n", "unknown column"),
        (b"", "empty file"),
        (b"\xff\xfe\x00bad", "undecodable bytes"),
    ],
)
def test_structurally_invalid_file_refused(
    predict_client: TestClient,
    universe: _Universe,
    migrated_db_url: str,
    content: bytes,
    label: str,
) -> None:
    """A structurally invalid file is 422 ``import_invalid_file`` — a
    refusal of the whole file, never a per-line report (D19)."""
    resp = _upload(predict_client, content, universe.key())
    assert resp.status_code == 422, label
    assert _error_code(resp) == "import_invalid_file"
    assert _registry_count(migrated_db_url, universe.marker) == 0


def test_oversized_file_refused_over_content_length(
    predict_client: TestClient, universe: _Universe, migrated_db_url: str
) -> None:
    """A file over ``IMPORT_MAX_BYTES`` is 413 ``payload_too_large``
    through the route: the cap fires before the body is validated, so the
    content never needs to be a valid CSV. The edge answer must also
    carry a REAL request id equal to the response header —
    ``RequestContext`` wraps ``ImportBodyLimitMiddleware`` (the reverse
    registration order would answer before any id exists: empty id, no
    header)."""
    oversized = b"x" * (MAX_BYTES_DEFAULT + 1)
    resp = _upload(predict_client, oversized, universe.key())
    assert resp.status_code == 413
    assert _error_code(resp) == "payload_too_large"
    error = resp.json()["error"]
    assert error["request_id"] == resp.headers["x-request-id"] != ""
    assert _registry_count(migrated_db_url, universe.marker) == 0


def test_edge_413_is_attributable_in_the_access_log(
    predict_client: TestClient, universe: _Universe, caplog: pytest.LogCaptureFixture
) -> None:
    """The edge-aborted 413 is attributable: layer 1 answers BEFORE the
    router runs, so FastAPI never stamps ``scope["route"]`` and the
    access log would label the line ``<unmatched>`` — the middleware
    stamps the import path (a fixed route with no path params, so the
    raw path IS its template; mutant: the stamp removed → the label
    reverts)."""
    oversized = b"x" * (MAX_BYTES_DEFAULT + 1)
    with caplog.at_level(logging.INFO):
        resp = _upload(predict_client, oversized, universe.key())
    assert resp.status_code == 413
    (record,) = _access_records(caplog)
    line = json.loads(JsonFormatter().format(record))
    assert line["route"] == IMPORT_PATH
    assert line["status"] == 413


def test_oversized_envelope_aborts_without_content_length(
    predict_client: TestClient,
    universe: _Universe,
    migrated_db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A chunked upload (no ``Content-Length``) over the cap is 413 — the
    streamed count aborts at the first chunk that exceeds it, BEFORE the
    form parse. The envelope carries a VALID small file plus oversized
    junk fields: without the pre-read cap this request would parse,
    import and WRITE rows (the engine cap never sees them — the file is
    small), so this test kills the cap-removal mutants end to end. The
    abort unwinds through the form parse, AFTER the router matched, so
    the access log line carries the real route label (layer 2 needs no
    stamp — pinning it guards the stamp invariant of layer 1)."""
    boundary = "pf-boundary-123"

    def envelope() -> Iterator[bytes]:
        fields = [("dry_run", "false")]
        fields.extend((f"junk_{i}", "y" * 500_000) for i in range(5))
        for name, value in fields:
            yield (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        yield (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file";'
            f' filename="customers.csv"\r\n'
            f"Content-Type: text/csv\r\n\r\n"
        ).encode()
        yield _file([_row(universe.ext())])
        yield b"\r\n"
        yield f"--{boundary}--\r\n".encode()

    with caplog.at_level(logging.INFO):
        resp = predict_client.post(
            IMPORT_URL,
            content=envelope(),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Idempotency-Key": universe.key(),
            },
        )
    assert resp.status_code == 413
    assert _error_code(resp) == "payload_too_large"
    assert _registry_count(migrated_db_url, universe.marker) == 0
    (record,) = _access_records(caplog)
    line = json.loads(JsonFormatter().format(record))
    assert line["route"] == IMPORT_PATH
    assert line["status"] == 413
    assert _snapshot_count(migrated_db_url, universe.marker) == 0


def test_import_max_bytes_wiring_env_override(
    predict_client: TestClient,
    universe: _Universe,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``IMPORT_MAX_BYTES`` is wired env → settings → middleware (lesson
    #49.2): a body comfortably under the DEFAULT cap becomes 413 under a
    small override, without touching any other setting."""
    body = b"x" * 3000  # far below the default 2 MiB cap
    with _small_cap(monkeypatch, 2048):
        resp = _upload(predict_client, body, universe.key())
    assert resp.status_code == 413
    assert _error_code(resp) == "payload_too_large"
    assert _registry_count(migrated_db_url, universe.marker) == 0


def test_body_limit_content_length_edges_without_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layer 1's edges decide with ZERO body reads: a parseable
    ``Content-Length`` over the default cap answers the 413 envelope at
    the edge, so does a CL over a SMALL override (the edge re-reads
    ``get_settings`` per request), and a CL exactly AT the cap reaches
    the app — the comparison is strictly greater, and the streamed count
    re-decides on the real bytes (mutants: the CL check removed → the
    middleware would hand the request to the app and the spies would
    move; the limit hardcoded → the small-cap scenario would pass
    through; ``>=`` instead of ``>`` → the exact-cap scenario would
    abort at the edge)."""
    app_calls: list[str] = []
    receive_calls: list[str] = []
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        app_calls.append("app")

    async def receive() -> Message:
        receive_calls.append("receive")
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    def scope_with(cl: bytes) -> Scope:
        return {
            "type": "http",
            "method": "POST",
            "path": IMPORT_PATH,
            "headers": [(b"content-length", cl)],
            "query_string": b"",
        }

    def response_starts() -> list[Message]:
        return [m for m in sent if m["type"] == "http.response.start"]

    over_default = scope_with(str(MAX_BYTES_DEFAULT + 1).encode())
    asyncio.run(ImportBodyLimitMiddleware(app)(over_default, receive, send))
    assert app_calls == []  # the route never ran
    assert receive_calls == []  # not a single body byte was read
    assert response_starts()[0]["status"] == 413
    assert json.loads(sent[1]["body"])["error"]["code"] == "payload_too_large"

    with _small_cap(monkeypatch, 8):
        starts_before = len(response_starts())
        over_small = scope_with(b"9")
        asyncio.run(ImportBodyLimitMiddleware(app)(over_small, receive, send))
        assert receive_calls == []  # the override is read, never hardcoded
        assert len(response_starts()) == starts_before + 1  # (b) answers alone
        assert response_starts()[-1]["status"] == 413
        after_small = len(response_starts())

        at_small = scope_with(b"8")
        asyncio.run(ImportBodyLimitMiddleware(app)(at_small, receive, send))
        assert app_calls == ["app"]  # exactly at the cap reaches the app
        assert len(response_starts()) == after_small  # answered nothing


def test_body_limit_stream_boundary_is_exact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layer 2's edge with an 8-byte cap: a body exactly AT the cap
    reaches the app in full (the comparison is strictly greater, never
    ``>=``), cap+1 aborts before the app sees a byte."""
    delivered: list[bytes] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunks.append(message.get("body", b"") or b"")
            if not message.get("more_body", False):
                break
        delivered.append(b"".join(chunks))

    async def send(message: Message) -> None:
        pytest.fail("the edge must never answer a capped-but-fitting body")

    def receive_for(body: bytes) -> Receive:
        async def receive() -> Message:
            return {"type": "http.request", "body": body, "more_body": False}

        return receive

    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": IMPORT_PATH,
        "headers": [],
        "query_string": b"",
    }
    with _small_cap(monkeypatch, 8):
        asyncio.run(ImportBodyLimitMiddleware(app)(scope, receive_for(b"x" * 8), send))
        assert delivered == [b"x" * 8]  # the exact-cap body goes through
        with pytest.raises(ImportBodyLimitExceeded):
            asyncio.run(
                ImportBodyLimitMiddleware(app)(scope, receive_for(b"x" * 9), send)
            )
        assert delivered == [b"x" * 8]  # the oversized body never arrived


def test_body_limit_ignores_unparsable_content_length() -> None:
    """A garbage or negative ``Content-Length`` is ignored — the request
    reaches the app and the streamed count decides, so a lying header
    never answers at the edge."""
    for content_length in (b"abc", b"-5"):
        delivered: list[bytes] = []
        sent: list[Message] = []

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            chunks: list[bytes] = []
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunks.append(message.get("body", b"") or b"")
                if not message.get("more_body", False):
                    break
            delivered.append(b"".join(chunks))

        async def receive() -> Message:
            return {"type": "http.request", "body": b"hello", "more_body": False}

        async def send(message: Message) -> None:
            sent.append(message)

        scope: Scope = {
            "type": "http",
            "method": "POST",
            "path": IMPORT_PATH,
            "headers": [(b"content-length", content_length)],
            "query_string": b"",
        }
        asyncio.run(ImportBodyLimitMiddleware(app)(scope, receive, send))
        assert delivered == [b"hello"]  # the stream decided: body intact
        assert sent == []  # nothing was answered at the edge


def test_malformed_multipart_envelope_is_bad_request(
    predict_client: TestClient, universe: _Universe
) -> None:
    """Garbage behind a ``multipart/form-data`` content type is 400
    ``bad_request`` in the envelope (the starlette parse error mapped by
    the global ``HTTPException`` handler) — a malformed request is never
    a file-validation answer."""
    resp = predict_client.post(
        IMPORT_URL,
        content=b"garbage",
        headers={
            "Content-Type": "multipart/form-data; boundary=xxx",
            "Idempotency-Key": universe.key(),
        },
    )
    assert resp.status_code == 400
    assert _error_code(resp) == "bad_request"
    assert resp.json()["error"]["request_id"] == resp.headers["x-request-id"]


def test_access_log_carries_no_import_payload(
    predict_client: TestClient, universe: _Universe, caplog: pytest.LogCaptureFixture
) -> None:
    """The access log line records request_id/method/route/status/latency
    and NEVER the payload: the CSV content, the idempotency key and the
    author are absent from the line (issue #40, mirrored from the
    request-context suite)."""
    ext = universe.ext()
    author = f"log-author-{uuid.uuid4().hex[:8]}"
    key = universe.key()
    raw = _file([_row(ext)])
    with caplog.at_level(logging.INFO):
        resp = _upload(predict_client, raw, key, author=author)
    assert resp.status_code == 201
    (record,) = _access_records(caplog)
    line = json.dumps(JsonFormatter().format(record))
    for secret in (ext, author, key):
        assert secret not in line
