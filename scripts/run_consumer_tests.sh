#!/usr/bin/env bash
# Consumer tests of the journey (issue #11, PR 2, ADR-0019): run the
# frontend/consumer-tests vitest suite against a REAL uvicorn backed by
# Postgres and a published model. The script owns the server lifecycle —
# it boots uvicorn, waits for /health/live, runs the tsc type gate of the
# suite and then vitest, and kills the server by PID on exit (never
# pkill/fuser).
#
# Local usage (demo Postgres at 5433, model from the repo):
#   DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
#     MODEL_PATH="$PWD/models" MODEL_VERSION=v1 \
#     bash scripts/run_consumer_tests.sh
#
# CI: the `backend` job runs this after the smoke loader step; the smoke
# train already published the ci-smoke model under /tmp/pf-models.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Prefer the project venv so the local run matches the gates' interpreter.
if [ -x ".venv/bin/python" ]; then
  PATH="$ROOT/.venv/bin:$PATH"
fi

# Preflight: fail fast with a clear message instead of a half-booted server.
for var in DATABASE_URL MODEL_PATH MODEL_VERSION; do
  if [ -z "${!var:-}" ]; then
    echo "error: $var is required (see the header of scripts/run_consumer_tests.sh)" >&2
    exit 1
  fi
done

CONSUMER_API_PORT="${CONSUMER_API_PORT:-8001}"
export CONSUMER_API_BASE="http://127.0.0.1:${CONSUMER_API_PORT}"

# Bootstrap deps only when the vitest binary is missing (CI runs npm ci
# itself, so the bootstrap is a local-convenience path).
if [ ! -x frontend/node_modules/.bin/vitest ]; then
  npm ci --prefix frontend
fi

(cd backend && exec python -m uvicorn app.main:app --host 127.0.0.1 --port "$CONSUMER_API_PORT") &
PID=$!
# The trap WAITS for the server to die before the script exits: a graceful
# uvicorn shutdown outlives the kill for a moment, and the next run's
# /health/live probe would be answered by the dying server (measured:
# ECONNREFUSED flakes in back-to-back runs) while its own server is still
# booting. Waiting makes the port exclusive per run.
trap 'kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true' EXIT

# Wait for the live probe; curl must bypass any host proxy (loopback
# traffic gets corrupted through it — measured in issue #11's plan) and
# is bounded per attempt (--max-time): a silent port occupant must not
# hang the probe past the deadline.
deadline=$(( $(date +%s) + 60 ))
until curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:${CONSUMER_API_PORT}/api/v1/health/live" > /dev/null 2>&1; do
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "error: uvicorn exited before answering /api/v1/health/live on :${CONSUMER_API_PORT} — check the backend logs above (port conflict?)" >&2
    exit 1
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "error: uvicorn did not answer /api/v1/health/live on :${CONSUMER_API_PORT} within 60s — check DATABASE_URL/MODEL_PATH/MODEL_VERSION and the backend logs above" >&2
    exit 1
  fi
  sleep 1
done

# The type gate runs first: a contract divergence is a compile error, a
# runtime divergence only then reaches the specs.
(cd frontend && node_modules/.bin/tsc -p consumer-tests/tsconfig.json --noEmit)
(cd frontend && node_modules/.bin/vitest run --config consumer-tests/vitest.config.ts)
