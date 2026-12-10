#!/usr/bin/env bash
# The single deterministic pre-push gate for predict-flow, run from the
# repo root. Stops at the first failure:
#
#   ruff check . -> ruff format --check . -> mypy ->
#   dependency parity -> artifact ignores -> openapi dump/codegen ->
#   pytest -q --cov
#
# Local subset of the CI pipeline: everything that runs without a
# Postgres service, the network, or the GitHub event context. CI-only
# gates this script does not run: actionlint (Docker image), pip-audit
# (full installed env), alembic check (service Postgres), the
# commit-title lint (GitHub event context) and the oasdiff breaking
# change gate (network + the main branch).
#
# Requires the dev environment on PATH (`.venv/bin/activate` or
# `.venv/bin` prepended below). pytest needs a Postgres available via
# DATABASE_URL; without it the DB-backed tests skip (README, "Testes"):
#
#   DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
#     bash scripts/check_gates.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Prefer the project venv when it exists so the gate matches CI tool versions.
if [ -x ".venv/bin/python" ]; then
  PATH="$REPO_ROOT/.venv/bin:$PATH"
fi

ruff check .
ruff format --check .
mypy
python scripts/check_dependency_parity.py
bash scripts/check_artifact_ignores.sh

# OpenAPI contract gates (ADR-0007): the committed dump and the generated
# types must match fresh exports byte-for-byte. The dump check uses the
# venv python resolved above; the codegen check skips loudly when
# openapi-typescript is not installed (the frontend block below runs
# npm ci for real when the branch touches frontend/).
bash scripts/check_openapi_dump.sh
bash scripts/check_openapi_codegen.sh

# Frontend gates run when the branch changes frontend/ or when the dependency
# tree is already installed: unrelated backend-only pushes skip the npm cost,
# a touched frontend is always gated. Mirrors the CI `frontend` job order
# (lint -> build -> unit tests with the coverage gate from angular.json).
if [ -n "$(git diff --name-only main...HEAD -- frontend/)" ] || [ -d frontend/node_modules ]; then
  if [ ! -d frontend/node_modules ]; then
    (cd frontend && npm ci)
  fi
  (cd frontend && npm run lint && npm run build && npm test -- --watch=false)
else
  echo "Frontend gates skipped: branch does not touch frontend/ and node_modules is absent."
fi

pytest -q --cov --cov-report=term
