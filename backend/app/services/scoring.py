"""Single scoring path shared by every consumer (issue #18, D8; ADR-0016).

The API endpoint and the batch workers score with exactly one sequence —
``LoadedModel.predict_proba`` then ``explain_local`` then the risk band
against the manifest threshold — so two call sites can never drift on
what a "high" risk means (ADR-0016: serving decisions come from the
manifest, never re-derived per consumer). Inference and SHAP run with no
database session open; the caller owns the concurrency limit (the API
keeps its semaphore, batch scoring is bounded by chunking).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas.explanation import LocalExplanation
from app.services.explain import RawFeatures, explain_local
from app.services.model_loader import LoadedModel


@dataclass(frozen=True)
class ScoredCustomer:
    """The scoring outcome of one contract-shaped input row."""

    probability: float
    threshold: float
    risk_band: str
    explanation: LocalExplanation


def score_customer(loaded: LoadedModel, features: RawFeatures) -> ScoredCustomer:
    """Score one row with the active model: probability, band and explanation.

    The risk band is derived from the *manifest's* decision threshold —
    never a second constant — so a model swap moves the band with the
    threshold it was validated against (ADR-0016).
    """
    probability = loaded.predict_proba(features)
    explanation = explain_local(
        loaded.scorer, features, model_version=loaded.model_version
    )
    threshold = loaded.manifest.model.threshold.value
    risk_band = "high" if probability >= threshold else "low"
    return ScoredCustomer(
        probability=probability,
        threshold=threshold,
        risk_band=risk_band,
        explanation=explanation,
    )
