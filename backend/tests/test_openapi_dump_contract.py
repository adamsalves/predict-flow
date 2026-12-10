"""The committed OpenAPI dump mirrors the serving contracts (ADR-0007).

``frontend/openapi.json`` is the single contract consumers generate their
TypeScript types from (PR 1 of issue #11). These tests fail on any drift
between that dump and the Python contracts it is exported from: the API
version constant, the serving feature contract, the error envelope and the
pagination/response shapes. They read the committed dump and the app
modules only — no database, no environment.

Freshness of the dump against the live app is a separate gate
(``scripts/check_openapi_dump.sh``); a stale dump fails there, a dump that
no longer matches the documented contracts fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.main import API_VERSION
from app.schemas.features import FEATURES

# Issue #11, measured at codegen time: every 422 response body of the API is
# the common error envelope (the custom validation handler in
# app/api/errors.py never emits FastAPI's ValidationError model). Bump this
# number deliberately, with a regenerated dump, when 422 responses change.
_EXPECTED_422_REFS = 15

_DTYPE_TO_JSON_TYPE: dict[str, str] = {
    "str": "string",
    "int": "integer",
    "float": "number",
}

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DUMP = json.loads(
    (_REPO_ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8")
)
_SCHEMAS = _DUMP["components"]["schemas"]


def test_dump_info_version_matches_api_version() -> None:
    """The exported ``info.version`` is the module constant, not a default.

    Asserted against BOTH sources: the committed dump (constant must stay in
    sync with it) and a fresh in-memory export (the FastAPI constructor must
    actually wire the constant). Mutants killed: dropping
    ``version=API_VERSION`` from the FastAPI() constructor reverts the fresh
    export to the framework default ("0.1.0") and fails the second assertion;
    changing the constant without regenerating the dump fails the first.
    """
    assert _DUMP["info"]["version"] == API_VERSION
    from app.main import app

    assert app.openapi()["info"]["version"] == API_VERSION


def test_predict_request_properties_match_feature_contract() -> None:
    """PredictRequest exposes exactly the serving contract, in its order.

    Mutant killed (N3): reordering the dumped features changes the property
    order and the order assertion below fails — order is contract here, the
    digest in the model manifest is order-sensitive (ADR-0013).
    """
    request = _SCHEMAS["PredictRequest"]
    properties = request["properties"]
    expected_order = [spec.name for spec in FEATURES] + ["customer_id_ext"]
    assert list(properties) == expected_order
    # Optional external id only: the 19 contract features are required, the
    # sandbox id is not (mutant: a feature dropped from "required" fails).
    assert set(request["required"]) == {spec.name for spec in FEATURES}
    assert request["additionalProperties"] is False
    for spec in FEATURES:
        assert properties[spec.name]["type"] == _DTYPE_TO_JSON_TYPE[spec.dtype], (
            f"{spec.name}: dumped type {properties[spec.name]['type']!r}"
            f" does not match dtype {spec.dtype!r}"
        )


def test_error_envelope_is_the_only_validation_error() -> None:
    """422 responses carry the common envelope; ValidationError stays gone.

    Mutants killed: (a) re-adding FastAPI's ValidationError model to the
    components fails the absence assertion; (b) replacing one 422 body with
    another model fails both the ref assertion and the measured count.
    """
    assert "ErrorResponse" in _SCHEMAS
    assert "ErrorBody" in _SCHEMAS
    assert set(_SCHEMAS["ErrorBody"]["required"]) == {"code", "message", "request_id"}
    assert "ValidationError" not in _SCHEMAS

    count = 0
    for operations in _DUMP["paths"].values():
        for operation in operations.values():
            if not isinstance(operation, dict):
                continue
            for code, response in operation.get("responses", {}).items():
                if code != "422":
                    continue
                schema = response["content"]["application/json"]["schema"]
                assert schema == {"$ref": "#/components/schemas/ErrorResponse"}
                count += 1
    assert count == _EXPECTED_422_REFS


def test_pagination_and_risk_band_shapes() -> None:
    """Page envelopes are uniform; risk_band stays string-or-null, not enum.

    Mutants killed: (a) a page envelope losing one required field fails the
    set assertion; (b) ``risk_band`` narrowed to the ``high|low`` enum union
    (the query-filter Literal leaking into the response model) fails the
    anyOf assertion; (c) dropping ``target_limitations`` from
    WorklistResponse fails its required assertion.
    """
    for name in (
        "Page_CustomerSummary_",
        "Page_PredictionSummary_",
        "Page_RetentionActionSummary_",
    ):
        assert set(_SCHEMAS[name]["required"]) == {"items", "total", "limit", "offset"}
    assert "target_limitations" in _SCHEMAS["WorklistResponse"]["required"]
    risk_band = _SCHEMAS["PredictionSummary"]["properties"]["risk_band"]
    assert set(risk_band) == {"anyOf", "title", "description"} or set(risk_band) == {
        "anyOf",
        "title",
    }
    assert risk_band["anyOf"] == [{"type": "string"}, {"type": "null"}]
