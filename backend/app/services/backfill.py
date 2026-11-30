"""Telco backfill orchestration (issue #10, D4/D5/D6; ADR-0016).

Batch scoring runs outside the serving process (ADR-0016): the CLI owns
dataset acquisition and wiring, this module owns orchestration. It
reuses exactly the services the API uses — ``load_active_model`` gates,
``LoadedModel.predict_proba``, ``explain_local``, ``register_customer``,
``record_prediction``, ``record_outcome`` — with zero reimplementation.

Origins are explicit and never prospective: a backfill populates the
local demo journey with clearly labeled history (``historical_test`` or
``demo_backfill``), which the default listing and KPI queries exclude
(D7, PR 4). The outcome origin is derived from the prediction's origin
(D6) and the Telco label becomes an audited historical value that can
never be promoted to a prospective outcome (ADR-0005/0006).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from sqlalchemy import select

from app.models import (
    Batch,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    DataOrigin,
    JsonValue,
)
from app.schemas.explanation import factors_schema_digest
from app.schemas.features import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    feature_schema_digest,
)
from app.services.customers import register_customer
from app.services.errors import BackfillAlreadyRunError
from app.services.explain import explain_local
from app.services.predictions import record_outcome, record_prediction
from training.features import ID_COLUMN, TARGET
from training.splits import split_dataset

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.model_loader import LoadedModel

# Outcome authorship of every backfill row (D6): the CLI is the recorded
# author — there is no authenticated user behind a batch (auth is #17).
BACKFILL_AUTHOR = "backfill-cli"

# Fixed UUID namespace so the same inputs always produce the same batch
# id (D5): the name joins origin, dataset digest, split digest, model
# version and seed — the complete identity of the batch. Public so
# operators and tests can recompute the deterministic batch id.
BACKFILL_NAMESPACE = uuid.UUID("5f1e0c9a-7c4b-4a2e-9d3b-1f6a8e2c4d70")


@dataclass(frozen=True)
class BackfillDataset:
    """The dataset the caller acquired, with its integrity digest.

    The CLI passes the canonical Telco frame and its pinned SHA-256;
    tests inject a synthetic contract-shaped frame, so the service never
    touches the network (ADR-0016: acquisition is the caller's job).
    """

    frame: pd.DataFrame
    sha256: str


@dataclass(frozen=True)
class BackfillResult:
    """What one backfill run scored (or would score, on a dry run)."""

    batch_id: uuid.UUID
    origin: DataOrigin
    model_version: str
    seed: int
    source_split_sha256: str
    scored: int
    with_churn: int
    dry_run: bool


def _json_scalar(value: object) -> JsonValue:
    """One feature value as JSON-serializable JSONB content.

    NumPy scalars unwrap to their Python counterparts; a non-finite float
    (the blank ``TotalCharges`` cells of the Telco) stays missing — the
    pipeline's imputer consumed the same missingness while scoring, and
    the JSONB CHECK would reject a NaN payload.
    """
    unwrapped: object = value.item() if isinstance(value, np.generic) else value
    if isinstance(unwrapped, float) and not math.isfinite(unwrapped):
        return None
    if unwrapped is None or isinstance(unwrapped, (str, int, float)):
        return unwrapped
    return str(unwrapped)


def _scored_frame(
    dataset: BackfillDataset, loaded: LoadedModel
) -> tuple[pd.DataFrame, str]:
    """The frozen test split to score plus its provenance digest (D5)."""
    result = split_dataset(dataset.frame, loaded.manifest.seed)
    return result.test.sort_values(ID_COLUMN), result.test_meta.ids_sha256


def run_backfill(
    session_factory: Callable[[], Session],
    loaded: LoadedModel,
    dataset: BackfillDataset,
    *,
    origin: DataOrigin,
    split: str = "test",
    limit: int | None = None,
    dry_run: bool = False,
) -> BackfillResult:
    """Score the labeled historical rows and persist them with provenance.

    ``historical_test`` scores only the frozen test split of the dataset
    under the active model's seed — training/validation customers are
    never reused as independent evaluation evidence (ADR-0009);
    ``demo_backfill`` scores the whole dataset as a demonstration. A
    re-run with the same inputs resolves to the same deterministic
    ``batch_id`` and aborts instead of duplicating history (ADR-0014).
    A dry run returns what *would* be scored and persists nothing. A real
    run also registers the batch in ``batches`` (issue #18): born
    ``pending`` before the first prediction, ``completed`` only after
    every row committed — a crashed run never reports a fake completion.
    """
    if origin is DataOrigin.PROSPECTIVE:
        raise ValueError("backfill origins are demo_backfill/historical_test only")
    if split != "test":
        raise ValueError("only the frozen test split is supported (--split test)")
    frame, source_split_sha256 = (
        _scored_frame(dataset, loaded)
        if origin is DataOrigin.HISTORICAL_TEST
        else (dataset.frame.sort_values(ID_COLUMN), dataset.sha256)
    )
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        frame = frame.head(limit)
    batch_id = uuid.uuid5(
        BACKFILL_NAMESPACE,
        f"predict-flow:backfill:{origin.value}:{dataset.sha256}:"
        f"{source_split_sha256}:{loaded.model_version}:{loaded.manifest.seed}",
    )
    with_churn = int(frame[TARGET].eq("Yes").sum())
    if dry_run:
        # Inspection never aborts: a dry run reports what *would* be
        # scored even when the batch is already recorded — only a real
        # run hits the duplicate guard (ADR-0014).
        return BackfillResult(
            batch_id=batch_id,
            origin=origin,
            model_version=loaded.model_version,
            seed=loaded.manifest.seed,
            source_split_sha256=source_split_sha256,
            scored=len(frame),
            with_churn=with_churn,
            dry_run=True,
        )
    with session_factory() as session:
        already = session.scalar(
            select(ChurnPrediction.id).where(ChurnPrediction.batch_id == batch_id)
        )
        if already is not None:
            raise BackfillAlreadyRunError(
                f"backfill batch {batch_id} is already recorded"
                f" ({origin.value}, model {loaded.model_version});"
                " re-running the same batch would duplicate history"
            )
    score_at = datetime.now(UTC)
    # The batch row is the registry the FK demands (issue #18): born
    # ``pending`` before any prediction exists and only ``completed`` after
    # the whole run committed — a crash mid-run leaves the row pending
    # with zero processed items, never a fake completion. A row from a
    # crashed zero-score run is reused, not re-created (deterministic id).
    with session_factory() as session:
        if session.get(Batch, batch_id) is None:
            session.add(
                Batch(
                    id=batch_id,
                    kind=BatchKind.BACKFILL,
                    model_version=loaded.model_version,
                    data_origin=origin,
                    status=BatchStatus.PENDING,
                    total_items=len(frame),
                    payload_digest=source_split_sha256,
                    started_at=score_at,
                )
            )
            session.commit()
    threshold = loaded.manifest.model.threshold.value
    scored = 0
    for customer_id_ext, row in frame.iterrows():
        ext = str(row[ID_COLUMN])
        features = {name: _json_scalar(row[name]) for name in FEATURE_NAMES}
        probability = loaded.predict_proba(features)
        explanation = explain_local(
            loaded.scorer, features, model_version=loaded.model_version
        )
        with session_factory() as session:
            customer = register_customer(session, ext)
            prediction = record_prediction(
                session,
                customer_id=customer.id,
                batch_id=batch_id,
                model_version=loaded.model_version,
                churn_probability=probability,
                decision_threshold=threshold,
                risk_band="high" if probability >= threshold else "low",
                factors=explanation.model_dump(mode="json"),
                feature_snapshot=features,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                feature_schema_digest=feature_schema_digest(),
                factors_schema_digest=factors_schema_digest(),
                data_origin=origin,
                score_at=score_at,
                source_split_sha256=source_split_sha256,
            )
            record_outcome(
                session,
                prediction.id,
                expected_version=0,
                actual_churn=row[TARGET] == "Yes",
                origin=origin,
                recorded_by=BACKFILL_AUTHOR,
            )
        scored += 1
    with session_factory() as session:
        batch = session.get(Batch, batch_id)
        # RESTRICT keeps the row alive while the predictions just committed
        # reference it — the run cannot complete without its registry row.
        assert batch is not None
        batch.status = BatchStatus.COMPLETED
        # Backfill has no per-item failure mode (any row error aborts the
        # run), so a completed batch scored everything it reports: the
        # counts are equal and a stale total from a reused crashed row
        # (zero predictions, different limit) is repaired here.
        batch.total_items = scored
        batch.processed_items = scored
        batch.finished_at = datetime.now(UTC)
        session.commit()
    return BackfillResult(
        batch_id=batch_id,
        origin=origin,
        model_version=loaded.model_version,
        seed=loaded.manifest.seed,
        source_split_sha256=source_split_sha256,
        scored=scored,
        with_churn=with_churn,
        dry_run=False,
    )
