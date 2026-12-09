"""POST /api/v1/predict contract (issue #9).

HTTP-level behavior against the real published model and a throwaway
database: response shape, strict validation, historical labeling of demo
scores (ADR-0009), and the persisted audit row.
"""

import json
import uuid
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.main import app
from app.models import ChurnPrediction, Customer
from app.schemas.manifest import ModelManifest
from tests.conftest import SAMPLE_INPUT, PredictionSeeder, statement_capture


def _key() -> str:
    return f"test-{uuid.uuid4()}"


def _predict(
    client: TestClient, payload: dict[str, object], key: str
) -> httpx.Response:
    resp: httpx.Response = client.post(
        "/api/v1/predict", json=payload, headers={"Idempotency-Key": key}
    )
    return resp


def _manifest(published_models_dir: Path) -> ModelManifest:
    return ModelManifest.model_validate(
        json.loads(
            (published_models_dir / "v1" / "model_meta.json").read_text(
                encoding="utf-8"
            )
        )
    )


def _row_by_key(url: str, key: str) -> ChurnPrediction | None:
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            return session.scalar(
                select(ChurnPrediction).where(ChurnPrediction.idempotency_key == key)
            )
    finally:
        engine.dispose()


def test_valid_sandbox_prediction_returns_score_and_factors(
    predict_client: TestClient, published_models_dir: Path, migrated_db_url: str
) -> None:
    manifest = _manifest(published_models_dir)
    key = _key()
    resp = _predict(predict_client, dict(SAMPLE_INPUT), key)
    assert resp.status_code == 201
    body = resp.json()
    assert body["model_version"] == "v1"
    assert 0.0 <= body["churn_probability"] <= 1.0
    assert body["decision_threshold"] == manifest.model.threshold.value
    assert body["risk_level"] in ("high", "low")
    assert "historical" in body["target_limitations"].lower()
    assert "historical" in body["scope_note"].lower()
    assert body["feature_as_of"] is None  # Telco has no as-of data (ADR-0009)
    explanation = body["explanation"]
    assert explanation["method"] == manifest.explanation.method
    assert explanation["unit"] == manifest.explanation.unit
    assert explanation["model_version"] == "v1"
    assert explanation["top_k"] == manifest.explanation.top_k_default
    assert len(explanation["factors"]) == explanation["top_k"]
    for factor in explanation["factors"]:
        assert set(factor) == {"feature", "value", "contribution"}
        assert isinstance(factor["contribution"], float)
    assert "not causes" in explanation["interpretation_note"]

    row = _row_by_key(migrated_db_url, key)
    assert row is not None
    assert row.data_origin == "prospective"
    assert row.feature_as_of is None
    assert row.feature_snapshot == SAMPLE_INPUT
    assert row.factors["method"] == explanation["method"]
    assert row.model_version == "v1"
    assert row.customer_id is None
    assert row.is_current is False  # sandbox never joins the projection


def test_customer_prediction_is_current_and_registers_identity(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    key = _key()
    external_id = f"cust-{_key()}"
    resp = _predict(
        predict_client, {**SAMPLE_INPUT, "customer_id_ext": external_id}, key
    )
    assert resp.status_code == 201
    row = _row_by_key(migrated_db_url, key)
    assert row is not None
    assert row.is_current is True
    engine = create_engine(migrated_db_url)
    try:
        with Session(engine) as session:
            customer = session.scalar(
                select(Customer).where(Customer.customer_id_ext == external_id)
            )
    finally:
        engine.dispose()
    assert customer is not None
    assert row.customer_id == customer.id


def test_prospective_prediction_persists_simulated_outcome_window(
    predict_client: TestClient, migrated_db_url: str
) -> None:
    """Prospective rows carry the server-stamped window (issue #10).

    The window is what the database maturity CHECK measures a prospective
    "did not churn" against (ADR-0005); it must never be client-supplied.
    """
    key = _key()
    resp = _predict(predict_client, dict(SAMPLE_INPUT), key)
    assert resp.status_code == 201
    row = _row_by_key(migrated_db_url, key)
    assert row is not None
    assert row.outcome_window_start == row.score_at
    assert row.outcome_window_end is not None
    assert row.outcome_window_end - row.score_at == timedelta(days=90)


def test_outcome_window_days_honors_env_override(
    predict_client: TestClient,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OUTCOME_WINDOW_DAYS", "7")
    get_settings.cache_clear()
    key = _key()
    resp = _predict(predict_client, dict(SAMPLE_INPUT), key)
    assert resp.status_code == 201
    row = _row_by_key(migrated_db_url, key)
    assert row is not None
    assert row.outcome_window_end is not None
    assert row.outcome_window_end - row.score_at == timedelta(days=7)


def test_outcome_window_days_rejects_non_positive_values() -> None:
    for invalid in (0, -30):
        with pytest.raises(ValidationError):
            Settings(OUTCOME_WINDOW_DAYS=invalid)


def test_missing_feature_is_422(predict_client: TestClient) -> None:
    payload = dict(SAMPLE_INPUT)
    payload.pop("tenure")
    resp = _predict(predict_client, payload, _key())
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
    assert "input" not in resp.text  # sanitized envelope (#40)


def test_wrong_type_is_422_not_coerced(predict_client: TestClient) -> None:
    resp = _predict(predict_client, {**SAMPLE_INPUT, "tenure": "12"}, _key())
    assert resp.status_code == 422
    assert "tenure" in resp.text


def test_unknown_feature_is_422(predict_client: TestClient) -> None:
    resp = _predict(predict_client, {**SAMPLE_INPUT, "churn": 1}, _key())
    assert resp.status_code == 422


def test_missing_idempotency_key_is_422(predict_client: TestClient) -> None:
    resp = predict_client.post("/api/v1/predict", json=dict(SAMPLE_INPUT))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


def test_blank_idempotency_key_is_422(predict_client: TestClient) -> None:
    resp = _predict(predict_client, dict(SAMPLE_INPUT), "   ")
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "field,value",
    [("MonthlyCharges", "89.5"), ("tenure", True), ("TotalCharges", None)],
)
def test_non_numeric_float_contract_is_422(
    predict_client: TestClient, field: str, value: object
) -> None:
    resp = _predict(predict_client, {**SAMPLE_INPUT, field: value}, _key())
    assert resp.status_code == 422


@pytest.mark.parametrize("field", ["MonthlyCharges", "TotalCharges"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_number_is_422_not_500(
    predict_client: TestClient, field: str, bad: float
) -> None:
    """json.loads accepts NaN/Infinity literals; the contract rejects them
    at 422 instead of letting a non-finite score die at the DB CHECK (500)."""
    payload = json.dumps({**SAMPLE_INPUT, field: bad})
    resp = predict_client.post(
        "/api/v1/predict",
        content=payload,
        headers={"Content-Type": "application/json", "Idempotency-Key": _key()},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


def test_predict_503_when_model_not_loaded(predict_client: TestClient) -> None:
    app.state.loaded_model = None
    resp = _predict(predict_client, dict(SAMPLE_INPUT), _key())
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "service_unavailable"


def test_predict_503_when_gate_not_initialized(predict_client: TestClient) -> None:
    """A missing concurrency gate refuses the call before any inference,
    in the common envelope like the model 503 above (issue #71): stable
    code, the gate-specific message and the request id that correlates the
    server-side log line. The lifespan repopulates the state, so no
    restore is needed (same pattern as the model 503)."""
    app.state.predict_semaphore = None
    resp = _predict(predict_client, dict(SAMPLE_INPUT), _key())
    assert resp.status_code == 503
    body = resp.json()["error"]
    assert body["code"] == "service_unavailable"
    assert body["message"] == "predict gate not initialized"
    assert body["request_id"] == resp.headers["x-request-id"]


def test_openapi_documents_predict_contract(
    predict_client: TestClient,
) -> None:
    spec = predict_client.get("/api/openapi.json").json()
    operation = spec["paths"]["/api/v1/predict"]["post"]
    documented = set(operation["responses"])
    assert {"200", "201", "409", "422", "429", "500", "503"} <= documented
    ok = operation["responses"]["201"]["content"]["application/json"]["schema"]
    assert ok["$ref"].endswith("/PredictResponse")
    error = operation["responses"]["409"]["content"]["application/json"]["schema"]
    assert error["$ref"].endswith("/ErrorResponse")
    assert "PredictResponse" in spec["components"]["schemas"]


def test_app_state_is_populated_during_lifespan(predict_client: TestClient) -> None:
    assert app.state.loaded_model is not None
    assert app.state.predict_semaphore is not None


def test_predict_demotion_compiles_the_bare_column(
    predict_client: TestClient,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeder: PredictionSeeder,
) -> None:
    """The demotion UPDATE keeps the bare ``is_current`` column (issue #71):
    it is the predicate the partial unique index
    ``uq_churn_predictions_current`` — the arbiter of the activation race
    (ADR-0014) — proves, so the write path of every predict must never
    compile ``IS true``. A customer with an existing current prediction
    (seeded outside the window) is predicted again: the recorded row is
    demoted before the new insert. The wiring of the customers instrument
    (test_customers_api): the statements are captured on the engine
    ``SessionLocal`` was repointed to."""
    ext = f"cust-{seeder.marker}"
    seeder.add(customer_id_ext=ext, activate=True)
    engine = create_engine(migrated_db_url)
    try:
        monkeypatch.setattr(
            "app.db.session.SessionLocal",
            sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
        )
        with statement_capture(engine) as capture:
            resp = _predict(
                predict_client, {**SAMPLE_INPUT, "customer_id_ext": ext}, _key()
            )
        assert resp.status_code == 201
        updates = [
            s for s in capture.statements if s.startswith("UPDATE churn_predictions")
        ]
        assert len(updates) == 1
        assert "SET is_current=" in updates[0]
        assert "AND churn_predictions.is_current" in updates[0]
        assert "IS true" not in capture.joined()
        assert "IS false" not in capture.joined()
    finally:
        # The predict-created row references the seeder's customer: remove
        # it before the seeder's own cleanup runs (FK order).
        with Session(engine) as session:
            session.execute(
                delete(ChurnPrediction).where(
                    ChurnPrediction.id == resp.json()["prediction_id"]
                )
            )
            session.commit()
        engine.dispose()
