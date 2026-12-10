#!/usr/bin/env bash
# Single regeneration command for the OpenAPI contract artifacts (ADR-0007):
# dumps the live FastAPI schema to frontend/openapi.json and regenerates the
# TypeScript types from it. Run this in the SAME PR as any API contract
# change — the CI gates compare both artifacts byte-for-byte.
#
# Requires the backend venv on PATH (for the FastAPI dump) and
# frontend/node_modules installed (for openapi-typescript).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

CODEGEN_BIN="frontend/node_modules/.bin/openapi-typescript"
if [ ! -x "$CODEGEN_BIN" ]; then
  echo "error: openapi-typescript not installed — run npm ci in frontend/" >&2
  exit 1
fi

# Dump the live app schema (deterministic: no database or env needed).
# json.dump intentionally omits the trailing newline; the CI dump gate
# compares against an export produced by this exact code, so both sides
# stay byte-identical.
python -c "import json,sys; sys.path.insert(0,'backend'); from app.main import app; json.dump(app.openapi(), open('frontend/openapi.json','w'), indent=2)"

(cd frontend && ./node_modules/.bin/openapi-typescript openapi.json -o src/types/api-schema.ts)

# Rewrite the one recursive annotation the codegen emits uncompilable
# (TS2502) — rationale in scripts/postprocess_api_types.py.
python3 scripts/postprocess_api_types.py frontend/src/types/api-schema.ts

echo "Regenerated: frontend/openapi.json + frontend/src/types/api-schema.ts"
