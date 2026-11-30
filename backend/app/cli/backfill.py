"""CLI entrypoint for the Telco backfill (issue #10, D4; ADR-0016).

Runs on the host venv, outside the Uvicorn process, against the database
named by ``DATABASE_URL``: the same dataset acquisition, model gates and
persistence services the API uses, with the origin labeling that keeps
backfill rows out of the default listing (D7).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import DataOrigin
from app.services.backfill import BACKFILL_AUTHOR, BackfillDataset, run_backfill
from app.services.errors import DomainError
from app.services.model_loader import ModelLoadError, load_active_model
from training.dataset import DATASET_SHA256, load_dataset


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.backfill",
        description=(
            "Score the Telco dataset as clearly labeled historical"
            " predictions (issue #10). Runs outside the serving process"
            " (ADR-0016); origins are demo_backfill/historical_test only."
        ),
    )
    parser.add_argument(
        "--origin",
        choices=(DataOrigin.HISTORICAL_TEST.value, DataOrigin.DEMO_BACKFILL.value),
        default=DataOrigin.HISTORICAL_TEST.value,
        help="origin recorded on every scored row (default: historical_test)",
    )
    parser.add_argument(
        "--split",
        default="test",
        help="dataset split scored for historical_test (only 'test' is supported)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="score only the first N rows in customerID order",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be scored and persist nothing",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = get_settings()
        loaded = load_active_model(
            model_path=Path(settings.MODEL_PATH),
            model_version=settings.MODEL_VERSION,
            registry_path=(
                Path(settings.MODEL_REGISTRY_PATH)
                if settings.MODEL_REGISTRY_PATH
                else None
            ),
        )
        dataset = BackfillDataset(frame=load_dataset(), sha256=DATASET_SHA256)
        origin = DataOrigin(args.origin)
        result = run_backfill(
            SessionLocal,
            loaded,
            dataset,
            origin=origin,
            split=args.split,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    except (DomainError, ModelLoadError, ValueError) as exc:
        print(f"backfill aborted: {str(exc)}", file=sys.stderr)
        return 2
    mode = "dry-run" if result.dry_run else "recorded"
    print(
        f"backfill {mode}: origin={result.origin.value}"
        f" model={result.model_version} seed={result.seed}"
        f" dataset_sha256={dataset.sha256}"
        f" source_split_sha256={result.source_split_sha256}"
        f" batch_id={result.batch_id}"
    )
    print(
        f"rows {mode}: {result.scored} scored, {result.with_churn} with_churn=true"
        f" (outcome author: {BACKFILL_AUTHOR})"
    )
    if result.dry_run:
        print("nothing was persisted (--dry-run)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
