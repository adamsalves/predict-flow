#!/usr/bin/env bash
# Gate: the committed frontend/src/types/api-schema.ts must match a fresh
# openapi-typescript run over frontend/openapi.json byte-for-byte. Fails when
# the dump changed without regenerating the generated types.
#
# If openapi-typescript is not installed the check skips LOUDLY (exit 0):
# the backend-only CI job has no npm tree; the frontend job runs npm ci and
# therefore checks for real.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

CODEGEN_BIN="frontend/node_modules/.bin/openapi-typescript"
if [ ! -x "$CODEGEN_BIN" ]; then
  echo "[skip] openapi-typescript not installed — npm ci in frontend/" >&2
  exit 0
fi

if [ ! -f frontend/openapi.json ] || [ ! -f frontend/src/types/api-schema.ts ]; then
  echo "error: generated artifacts missing — run scripts/update_openapi_types.sh" >&2
  exit 1
fi

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

(cd frontend && ./node_modules/.bin/openapi-typescript openapi.json -o "$TMP")

# The committed file is the post-processed output (scripts/update_openapi_types.sh);
# apply the same deterministic rewrite before comparing byte-for-byte.
python3 scripts/postprocess_api_types.py "$TMP"

if ! cmp -s "$TMP" frontend/src/types/api-schema.ts; then
  echo "error: frontend/src/types/api-schema.ts is stale — run scripts/update_openapi_types.sh" >&2
  exit 1
fi
echo "generated types up to date."
