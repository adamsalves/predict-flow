"""CLI entrypoint for the scoring batch (issue #18, D15–D17; ADR-0016).

Runs on the host venv, outside the Uvicorn process, against the database
named by ``DATABASE_URL``: the same model gates, universe query and
persistence services the API uses — zero reimplementation. The candidate
universe comes from the ``customer_services`` ``feature_snapshot``
convention (D13/D14); the engine stays source-agnostic.

Exit codes (D16):
  0 — batch completed with zero failures, or a no-op replay;
  2 — usage/domain: argparse usage, model load failure, ``DomainError``
      (includes the resume digest conflict and the activation race);
  3 — the batch ended ``failed`` (per-item failures; the report lists
      them and the same command resumes);
  4 — interrupted by a database error (``DBAPIError``; the write path is
      the usual source): a scoring run in progress keeps its batch row
      in ``scoring`` — re-running the SAME command is safe in every case
      (fix the offending snapshot to resume; correcting attributes never
      changes the payload digest, which covers only origin + model
      version + id set);
  1 — unexpected failure: the traceback is left raw for diagnosis.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import BatchStatus, DataOrigin
from app.services.batch_scoring import (
    BatchCandidate,
    BatchReport,
    batch_id_from_key,
    batch_payload_digest,
    run_scoring_batch,
)
from app.services.batch_universe import fetch_batch_candidates
from app.services.errors import DomainError
from app.services.model_loader import ModelLoadError, load_active_model

_EXIT_OK = 0
_EXIT_USAGE = 2
_EXIT_FAILED_ITEMS = 3
_EXIT_INTERRUPTED = 4


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.batch",
        description=(
            "Score the feature_snapshot universe of one origin as a"
            " resumable batch (issue #18). Runs outside the serving"
            " process (ADR-0016); the same batch key resumes or replays"
            " instead of duplicating history."
        ),
    )
    parser.add_argument(
        "--batch-key",
        required=True,
        help=(
            "identity of the batch: the same key resumes the recorded"
            " ledger or replays it; a changed universe needs a new key"
        ),
    )
    parser.add_argument(
        "--origin",
        choices=tuple(member.value for member in DataOrigin),
        default=DataOrigin.PROSPECTIVE.value,
        help="origin of the universe and of every scored row (default: prospective)",
    )
    parser.add_argument(
        "--model-version",
        default=get_settings().MODEL_VERSION,
        help="model version to activate (default: settings.MODEL_VERSION)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "load the model and print the batch identity (id, digest,"
            " universe counts) without persisting anything"
        ),
    )
    return parser.parse_args(argv)


def _fetch_candidates(origin: DataOrigin) -> list[BatchCandidate]:
    """Collect the universe in one read-only session (D14)."""
    with SessionLocal() as session:
        return fetch_batch_candidates(session, origin)


def _identity(
    *, origin: DataOrigin, model_version: str, candidates: list[BatchCandidate]
) -> str:
    """The canonical payload digest the engine records (D17)."""
    return batch_payload_digest(
        origin=origin,
        model_version=model_version,
        customer_ids=[candidate.customer_id_ext for candidate in candidates],
    )


def _print_dry_run(
    *,
    origin: DataOrigin,
    batch_key: str,
    loaded_model_version: str,
    candidates: list[BatchCandidate],
) -> None:
    """Dry-run identity report (D17): no persistence, honest counts."""
    batch_id = batch_id_from_key(origin, loaded_model_version, batch_key)
    digest = _identity(
        origin=origin, model_version=loaded_model_version, candidates=candidates
    )
    print(
        f"dry-run: batch_id={batch_id} origin={origin.value}"
        f" model={loaded_model_version} digest={digest}"
    )
    print(
        f"universe: {len(candidates)} candidates"
        f" (chunk size {get_settings().BATCH_CHUNK_SIZE})"
    )
    print("nothing was persisted (--dry-run)")


def _print_report(
    report: BatchReport,
    *,
    origin: DataOrigin,
    model_version: str,
    digest: str,
) -> None:
    """Operator report in the backfill's mold: identity, counts, failures."""
    print(
        f"batch {report.status.value}: batch_id={report.batch_id}"
        f" origin={origin.value} model={model_version} digest={digest}"
    )
    print(
        f"items: {report.processed}/{report.total} scored,"
        f" {len(report.failed)} failed, {report.activated} activated"
    )
    for ext, reason in report.failed:
        print(f"  failed customer={ext} reason={reason}")
    print(f"duration: {report.duration.total_seconds():.1f}s")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = get_settings()
        loaded = load_active_model(
            model_path=Path(settings.MODEL_PATH),
            model_version=args.model_version,
            registry_path=(
                Path(settings.MODEL_REGISTRY_PATH)
                if settings.MODEL_REGISTRY_PATH
                else None
            ),
        )
        origin = DataOrigin(args.origin)
        candidates = _fetch_candidates(origin)
        digest = _identity(
            origin=origin, model_version=loaded.model_version, candidates=candidates
        )
        if args.dry_run:
            _print_dry_run(
                origin=origin,
                batch_key=args.batch_key,
                loaded_model_version=loaded.model_version,
                candidates=candidates,
            )
            return _EXIT_OK
        report = run_scoring_batch(
            SessionLocal,
            loaded,
            candidates,
            origin=origin,
            batch_key=args.batch_key,
        )
    except (DomainError, ModelLoadError, ValueError) as exc:
        print(f"batch aborted: {str(exc)}", file=sys.stderr)
        return _EXIT_USAGE
    except DBAPIError as exc:
        # A ``DBAPIError`` can surface from the universe fetch, the batch
        # freeze or the write path mid-run — the message must not assert
        # a state it cannot know: a mid-run failure does leave the batch
        # row in ``scoring`` (finalize never ran) and the ledger
        # self-heals on the next identical run, but a fetch failure has
        # no batch row at all. Re-running the SAME command is safe in
        # every case, so the message leads with that instead of dumping
        # a traceback (D16; triage of PR #64).
        detail = str(exc).strip().splitlines()
        print(
            f"batch interrupted by a database error"
            f" ({exc.__class__.__name__}):"
            f" {detail[0] if detail else exc.__class__.__name__}."
            " Re-running the SAME command is safe in every case: a scoring"
            " run in progress keeps its batch row in 'scoring' — fix the"
            " offending feature snapshot and re-run to resume (correcting"
            " snapshot attributes does not change the payload digest); a"
            " completed batch replays without writes.",
            file=sys.stderr,
        )
        return _EXIT_INTERRUPTED
    _print_report(
        report, origin=origin, model_version=loaded.model_version, digest=digest
    )
    if report.status is BatchStatus.FAILED:
        return _EXIT_FAILED_ITEMS
    return _EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
