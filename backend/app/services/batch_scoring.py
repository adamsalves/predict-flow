"""Batch scoring engine (issue #18, D9–D12; ADR-0014/ADR-0016).

One deterministic batch id per (origin, model version, batch key): a
re-run with the same payload resolves to the same row and resumes or
replays instead of duplicating history. The engine reuses exactly the
services the API uses — ``score_customer`` gates scoring, and
``record_prediction`` persists — with zero reimplementation, and keeps
expensive work outside transactions (ADR-0012/0014): a whole chunk is
scored with no session open, then persisted item by item in short
transactions. Item failures are ledger facts (``failed`` + reason), so
one bad row never kills the batch; a run with failures ends ``failed``
and activates nothing.

The candidate universe is frozen at creation (``batch_items`` ledger,
``ON CONFLICT DO NOTHING``) and bound to the row through the canonical
payload digest: a resumed run whose universe diverges conflicts instead
of scoring a payload the batch never declared (ADR-0014).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db.constraints import violated_constraint
from app.models import (
    Batch,
    BatchItem,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    ChurnPrediction,
    DataOrigin,
    JsonValue,
)
from app.schemas.explanation import factors_schema_digest
from app.schemas.features import FEATURE_SCHEMA_VERSION, feature_schema_digest
from app.services.errors import BatchConflictError, ConcurrencyConflictError
from app.services.predictions import find_by_idempotency_key, record_prediction
from app.services.scoring import ScoredCustomer, score_customer

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.model_loader import LoadedModel

# Fixed UUID namespace so the same (origin, model, key) always produces
# the same batch id (D9) — the scoring twin of the backfill's namespace.
# Public so operators and tests can recompute the deterministic id.
SCORING_NAMESPACE = uuid.UUID("7e2b4d9a-1c6f-4a3e-9b8d-2f5c6e7a4b13")

# Partial unique indexes that arbitrate the races (ADR-0014): the driver
# reports the violated name and the service translates it.
_IDEMPOTENCY_INDEX = "uq_churn_predictions_idempotency_key"
_CURRENT_PREDICTION_INDEX = "uq_churn_predictions_current"
_ITEM_UNIQUE = "uq_batch_items_batch_customer"

# Versioned canonical form (same language as outcomes.py): changing the
# hash shape — fields, encoding, normalization — requires bumping this
# version, otherwise retries in flight across the change would
# spuriously conflict.
BATCH_DIGEST_VERSION = 1

# A failure reason is an operator-facing ledger fact, not a log dump:
# long enough for the driver's message, short enough to stay readable.
_REASON_LIMIT = 500


@dataclass(frozen=True)
class BatchCandidate:
    """One customer to score, injected by the caller (issue #18, D9).

    ``customer_id`` is the registered identity (the caller owns
    registration) and ``features`` the JSONB-safe contract mapping — the
    19 feature values as plain scalars, exactly what the backfill's
    ``_json_scalar`` produces for a Telco row. Completeness is validated
    where it belongs: a missing feature fails inside
    ``LoadedModel.predict_proba`` and lands in the ledger as a failed
    item, not as a rejected batch.
    """

    customer_id: uuid.UUID
    customer_id_ext: str
    features: Mapping[str, JsonValue]


@dataclass(frozen=True)
class BatchReport:
    """What one engine invocation left behind (issue #18, D9).

    The counts describe the *batch* after the run — the ledger's state,
    not this run's increments — so a resumed run reports the whole
    universe it completed. ``activated`` counts scored items whose
    prediction currently holds the ``is_current`` marker: after a
    completing run that is every scored item; after a replay it is
    honestly lower when a later batch superseded rows.
    """

    batch_id: uuid.UUID
    status: BatchStatus
    total: int
    processed: int
    failed: list[tuple[str, str]]
    activated: int
    duration: timedelta


def batch_payload_digest(
    *,
    origin: DataOrigin,
    model_version: str,
    customer_ids: Sequence[str],
) -> str:
    """SHA-256 of the canonical batch payload (issue #18, D10).

    Canonicalization is deterministic (sorted keys, compact separators)
    and versioned; the customer set is sorted external identities, so
    candidate order never moves the digest and an equivalent universe
    hashes identically while any semantic difference — a grown, shrunk
    or re-versioned payload — does not (ADR-0014).
    """
    payload = {
        "customer_ids": sorted(customer_ids),
        "hash_version": BATCH_DIGEST_VERSION,
        "model_version": model_version,
        "origin": origin.value,
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _reject_duplicates(ordered: Sequence[BatchCandidate]) -> None:
    """A candidate universe is a set: one row per customer (issue #18).

    A duplicate would make the frozen ledger ambiguous — the same
    customer scored twice inside one batch id — so the caller's mapping
    is rejected loudly instead of silently collapsed.
    """
    seen_ids: set[uuid.UUID] = set()
    seen_exts: set[str] = set()
    for candidate in ordered:
        if candidate.customer_id in seen_ids or candidate.customer_id_ext in seen_exts:
            raise ValueError(
                f"duplicate customer in batch candidates: {candidate.customer_id_ext!r}"
            )
        seen_ids.add(candidate.customer_id)
        seen_exts.add(candidate.customer_id_ext)


def batch_id_from_key(
    origin: DataOrigin, model_version: str, batch_key: str
) -> uuid.UUID:
    """The deterministic id of a scoring batch (issue #18, D9/D17).

    The name joins origin, model version and the caller's key — the
    complete identity of the payload — under a namespace that never
    collides with the backfill's. Public so operators, tests and the
    CLI's dry-run (D17) recompute the exact identity the engine records
    without duplicating the namespace.
    """
    return uuid.uuid5(
        SCORING_NAMESPACE,
        f"predict-flow:scoring:{origin.value}:{model_version}:{batch_key}",
    )


def _chunks(
    items: Sequence[BatchCandidate], size: int
) -> Iterator[Sequence[BatchCandidate]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _short_reason(exc: Exception) -> str:
    """The exception message as the ledger's failure reason (D11)."""
    reason = str(exc).strip()[:_REASON_LIMIT]
    return reason or exc.__class__.__name__


def _freeze_items(
    session: Session, batch_id: uuid.UUID, ordered: Sequence[BatchCandidate]
) -> None:
    """Freeze the candidate universe as ``pending`` ledger rows (D10).

    ``ON CONFLICT DO NOTHING`` keeps a re-entry idempotent: a resumed
    run re-freezes over the ledger that already exists and injects
    nothing — the universe recorded at creation is the only universe.
    """
    rows = [
        {
            "batch_id": batch_id,
            "customer_id": candidate.customer_id,
            "customer_id_ext": candidate.customer_id_ext,
            "status": BatchItemStatus.PENDING,
        }
        for candidate in ordered
    ]
    if not rows:
        return
    session.execute(
        pg_insert(BatchItem)
        .values(rows)
        .on_conflict_do_nothing(constraint=_ITEM_UNIQUE)
    )


def _retry_candidates(
    session_factory: Callable[[], Session],
    batch_id: uuid.UUID,
    ordered: Sequence[BatchCandidate],
) -> list[BatchCandidate]:
    """Resume scope (D11): only ``pending`` and ``failed`` items retry.

    ``scored`` items keep their committed prediction rows — re-scoring
    them would duplicate history behind the same idempotency key.
    """
    with session_factory() as session:
        retryable = set(
            session.scalars(
                select(BatchItem.customer_id_ext).where(
                    BatchItem.batch_id == batch_id,
                    BatchItem.status.in_(
                        [BatchItemStatus.PENDING, BatchItemStatus.FAILED]
                    ),
                )
            ).all()
        )
    return [c for c in ordered if c.customer_id_ext in retryable]


def _persist_scored_item(
    session_factory: Callable[[], Session],
    *,
    batch_id: uuid.UUID,
    candidate: BatchCandidate,
    scored: ScoredCustomer,
    loaded: LoadedModel,
    origin: DataOrigin,
    digest: str,
    score_at: datetime,
    outcome_window_start: datetime | None,
    outcome_window_end: datetime | None,
) -> None:
    """Record the prediction, then mark the ledger item scored (D11).

    Two short transactions: the prediction commits inside
    ``record_prediction``, the item marking commits on its own — a crash
    between them leaves a committed prediction with a ``pending`` item,
    which the next run self-heals through the idempotency key (D3). The
    item key binds to the batch payload digest: the item exists only
    inside the payload that declared it.
    """
    key = f"batch:{batch_id}:{candidate.customer_id}"
    try:
        with session_factory() as session:
            row = record_prediction(
                session,
                customer_id=candidate.customer_id,
                batch_id=batch_id,
                model_version=loaded.model_version,
                churn_probability=scored.probability,
                decision_threshold=scored.threshold,
                risk_band=scored.risk_band,
                factors=scored.explanation.model_dump(mode="json"),
                feature_snapshot=dict(candidate.features),
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                feature_schema_digest=feature_schema_digest(),
                factors_schema_digest=factors_schema_digest(),
                data_origin=origin,
                score_at=score_at,
                outcome_window_start=outcome_window_start,
                outcome_window_end=outcome_window_end,
                idempotency_key=key,
                request_payload_sha256=digest,
                activate=False,
            )
            prediction_id: uuid.UUID = row.id
    except IntegrityError as exc:
        if violated_constraint(exc) != _IDEMPOTENCY_INDEX:
            raise
        # D3 self-heal: the prediction of a previous crashed attempt is
        # already committed — adopt it instead of duplicating history.
        with session_factory() as session:
            winner = find_by_idempotency_key(session, key)
        if winner is None:  # pragma: no cover - committed row must exist
            raise
        prediction_id = winner.id
    with session_factory() as session:
        item = session.scalar(
            select(BatchItem).where(
                BatchItem.batch_id == batch_id,
                BatchItem.customer_id == candidate.customer_id,
            )
        )
        if item is None:  # pragma: no cover - the ledger freezes every candidate
            raise ValueError(f"batch item for {candidate.customer_id_ext} is missing")
        item.status = BatchItemStatus.SCORED
        item.churn_prediction_id = prediction_id
        item.failure_reason = None
        session.commit()


def _persist_failed_item(
    session_factory: Callable[[], Session],
    *,
    batch_id: uuid.UUID,
    candidate: BatchCandidate,
    reason: str,
) -> None:
    """Mark one item failed with its reason — its own transaction (D11)."""
    with session_factory() as session:
        item = session.scalar(
            select(BatchItem).where(
                BatchItem.batch_id == batch_id,
                BatchItem.customer_id == candidate.customer_id,
            )
        )
        if item is None:  # pragma: no cover - the ledger freezes every candidate
            raise ValueError(f"batch item for {candidate.customer_id_ext} is missing")
        item.status = BatchItemStatus.FAILED
        item.churn_prediction_id = None
        item.failure_reason = reason
        session.commit()


def _score_chunk(
    session_factory: Callable[[], Session],
    *,
    batch_id: uuid.UUID,
    loaded: LoadedModel,
    origin: DataOrigin,
    digest: str,
    chunk: Sequence[BatchCandidate],
) -> None:
    """Score one whole chunk outside any transaction, then persist (D11).

    Scoring failures become ledger facts — the item is marked ``failed``
    with the exception's message and the run continues; persistence
    failures other than the healed idempotency race propagate, because a
    broken write path must stop the run loudly instead of fabricating
    per-item failures. Prospective rows carry the simulated outcome
    window stamped by the server — never accepted from a caller — with
    start and end derived from the same per-item ``score_at`` the row
    records (issue #10; #53).
    """
    scored: list[
        tuple[
            BatchCandidate,
            ScoredCustomer,
            datetime,
            datetime | None,
            datetime | None,
        ]
    ] = []
    failures: list[tuple[BatchCandidate, str]] = []
    for candidate in chunk:
        try:
            result = score_customer(loaded, candidate.features)
        except Exception as exc:  # noqa: BLE001 - resilience is the point
            failures.append((candidate, _short_reason(exc)))
            continue
        # Per-item scoring moment, hoisted before the window is derived:
        # start and end come from the same ``score_at`` the row records.
        item_score_at = datetime.now(UTC)
        window_start: datetime | None = None
        window_end: datetime | None = None
        if origin == DataOrigin.PROSPECTIVE:
            window_start = item_score_at
            window_end = item_score_at + timedelta(
                days=get_settings().OUTCOME_WINDOW_DAYS
            )
        scored.append((candidate, result, item_score_at, window_start, window_end))
    for candidate, result, item_score_at, window_start, window_end in scored:
        _persist_scored_item(
            session_factory,
            batch_id=batch_id,
            candidate=candidate,
            scored=result,
            loaded=loaded,
            origin=origin,
            digest=digest,
            score_at=item_score_at,
            outcome_window_start=window_start,
            outcome_window_end=window_end,
        )
    for candidate, reason in failures:
        _persist_failed_item(
            session_factory, batch_id=batch_id, candidate=candidate, reason=reason
        )


def _activate(session: Session, origin: DataOrigin, items: Sequence[BatchItem]) -> None:
    """Set-based activation in exactly one transaction (D11).

    Two UPDATEs: retire every current prediction of the batch's
    customers for this origin (except the rows this same transaction is
    about to activate), then promote the batch's rows. The customer
    filter keeps the blast radius at the batch's own customers; a
    concurrent activation for the same (customer, origin) loses at
    commit on the partial unique index — the database, not application
    locking, is the final arbiter (ADR-0014).
    """
    customer_ids = [item.customer_id for item in items]
    prediction_ids = [
        prediction_id
        for item in items
        if (prediction_id := item.churn_prediction_id) is not None
    ]
    if not customer_ids or not prediction_ids:
        return
    session.execute(
        update(ChurnPrediction)
        .where(
            ChurnPrediction.customer_id.in_(customer_ids),
            ChurnPrediction.data_origin == origin,
            # Bare current column, not ``is_(True)``: the partial unique
            # index ``uq_churn_predictions_current`` is provable from the
            # bare column only (same reasoning as the unitary demotion in
            # predictions.record_prediction, issue #71).
            ChurnPrediction.is_current,
            ChurnPrediction.id.not_in(prediction_ids),
        )
        .values(is_current=False)
    )
    session.execute(
        update(ChurnPrediction)
        .where(ChurnPrediction.id.in_(prediction_ids))
        .values(is_current=True)
    )


def _finalize(
    session_factory: Callable[[], Session], *, batch_id: uuid.UUID, origin: DataOrigin
) -> None:
    """Close the run: activate on zero failures, fail otherwise (D11).

    The counts are written from the ledger — the honest aggregation, not
    loop increments — so a retried item counts once. With failures the
    batch ends ``failed`` and nothing is activated: a partial result is
    never promoted to the current projection.
    """
    with session_factory() as session:
        items = session.scalars(
            select(BatchItem).where(BatchItem.batch_id == batch_id)
        ).all()
        scored = [item for item in items if item.status is BatchItemStatus.SCORED]
        failed = [item for item in items if item.status is BatchItemStatus.FAILED]
        batch = session.get(Batch, batch_id)
        # RESTRICT keeps the row alive while the predictions just
        # committed reference it — the run cannot complete without its
        # registry row.
        assert batch is not None
        try:
            if not failed:
                _activate(session, origin, scored)
                batch.status = BatchStatus.COMPLETED
                batch.finished_at = datetime.now(UTC)
            else:
                batch.status = BatchStatus.FAILED
            batch.processed_items = len(scored)
            batch.failed_items = len(failed)
            session.commit()
        except IntegrityError as exc:
            if violated_constraint(exc) == _CURRENT_PREDICTION_INDEX:
                session.rollback()
                raise ConcurrencyConflictError(
                    f"batch {batch_id} lost the activation race for"
                    " a customer it scores; retry the same batch key"
                ) from exc
            raise


def _report(session: Session, batch: Batch, duration: timedelta) -> BatchReport:
    """Derive the report from the recorded state — no writes (D11).

    ``duration`` is the invoking call's wall time: the batch's own
    timeline lives in ``started_at``/``finished_at`` on the row.
    """
    items = session.scalars(
        select(BatchItem).where(BatchItem.batch_id == batch.id)
    ).all()
    scored = [item for item in items if item.status is BatchItemStatus.SCORED]
    failed_items = [item for item in items if item.status is BatchItemStatus.FAILED]
    failures: list[tuple[str, str]] = []
    for item in failed_items:
        assert item.failure_reason is not None  # failure_parity CHECK
        failures.append((item.customer_id_ext, item.failure_reason))
    prediction_ids = [
        prediction_id
        for item in scored
        if (prediction_id := item.churn_prediction_id) is not None
    ]
    activated = session.scalar(
        select(func.count(ChurnPrediction.id)).where(
            ChurnPrediction.id.in_(prediction_ids),
            # Bare current column for rule uniformity with the demotions
            # (issue #71): measured plans are identical here either way —
            # no partial index is a candidate for this id-led read.
            ChurnPrediction.is_current,
        )
    )
    return BatchReport(
        batch_id=batch.id,
        status=batch.status,
        total=batch.total_items,
        processed=len(scored),
        failed=failures,
        activated=activated or 0,
        duration=duration,
    )


def run_scoring_batch(
    session_factory: Callable[[], Session],
    loaded: LoadedModel,
    candidates: Iterable[BatchCandidate],
    *,
    origin: DataOrigin,
    batch_key: str,
    chunk_size: int | None = None,
) -> BatchReport:
    """Score a candidate universe as one resumable batch (issue #18).

    Creation freezes the universe and its digest; a re-run with the same
    payload resumes the ledger (retrying ``pending`` and ``failed``
    items) or, once ``completed``, replays the recorded state without
    writing. A divergent payload conflicts instead of scoring something
    the batch never declared (ADR-0014). Chunks are scored in
    ``customer_id_ext`` order outside transactions and persisted item by
    item; a run without failures activates the batch's predictions in
    one set-based transaction, a run with failures ends ``failed`` and
    activates nothing.
    """
    started_at = datetime.now(UTC)
    effective_chunk = (
        chunk_size if chunk_size is not None else get_settings().BATCH_CHUNK_SIZE
    )
    if effective_chunk < 1:
        raise ValueError("chunk_size must be at least 1")
    ordered = sorted(candidates, key=lambda c: c.customer_id_ext)
    _reject_duplicates(ordered)
    digest = batch_payload_digest(
        origin=origin,
        model_version=loaded.model_version,
        customer_ids=[c.customer_id_ext for c in ordered],
    )
    batch_id = batch_id_from_key(origin, loaded.model_version, batch_key)

    with session_factory() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            # Born ``pending`` before any prediction exists (issue #18):
            # a crash between creation and scoring leaves an honest
            # pending row with a frozen universe, never a fake state.
            session.add(
                Batch(
                    id=batch_id,
                    kind=BatchKind.SCORING,
                    model_version=loaded.model_version,
                    data_origin=origin,
                    status=BatchStatus.PENDING,
                    total_items=len(ordered),
                    payload_digest=digest,
                    started_at=started_at,
                )
            )
            # The FK needs the registry row before the ledger rows.
            session.flush()
        else:
            if batch.payload_digest != digest:
                raise BatchConflictError(
                    f"batch {batch_id} was recorded with a different payload;"
                    " the candidate universe is frozen at creation —"
                    " a changed universe needs a new batch key"
                )
            if batch.status is BatchStatus.COMPLETED:
                # Replay (D11): report from the recorded state, zero writes.
                return _report(session, batch, datetime.now(UTC) - started_at)
        _freeze_items(session, batch_id, ordered)
        session.commit()

    with session_factory() as session:
        batch = session.get(Batch, batch_id)
        assert batch is not None
        batch.status = BatchStatus.SCORING
        session.commit()

    retry = _retry_candidates(session_factory, batch_id, ordered)
    for chunk in _chunks(retry, effective_chunk):
        _score_chunk(
            session_factory,
            batch_id=batch_id,
            loaded=loaded,
            origin=origin,
            digest=digest,
            chunk=chunk,
        )
    _finalize(session_factory, batch_id=batch_id, origin=origin)

    with session_factory() as session:
        batch = session.get(Batch, batch_id)
        assert batch is not None
        return _report(session, batch, datetime.now(UTC) - started_at)
