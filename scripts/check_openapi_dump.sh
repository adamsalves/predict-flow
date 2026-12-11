#!/usr/bin/env bash
# Gate: the committed frontend/openapi.json must match a fresh export of the
# live FastAPI schema byte-for-byte. Fails when an API change was merged or
# written without regenerating the dump in the same commit.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ ! -f frontend/openapi.json ]; then
  echo "error: frontend/openapi.json missing — run scripts/update_openapi_types.sh" >&2
  exit 1
fi

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

# Same export code as scripts/update_openapi_types.sh (and as CI): both
# sides omit the trailing newline, so the comparison is byte-identical.
# The temp path travels as argv (quoted) instead of string interpolation.
python -c "import json,sys; sys.path.insert(0,'backend'); from app.main import app; json.dump(app.openapi(), open(sys.argv[1],'w'), indent=2)" "$TMP"

if ! cmp -s "$TMP" frontend/openapi.json; then
  echo "error: frontend/openapi.json is stale — run scripts/update_openapi_types.sh" >&2
  exit 1
fi
echo "openapi dump up to date."
