#!/usr/bin/env bash
# Guard: "strict": true must stay in frontend/tsconfig.json. The generated
# API types (frontend/src/types/api-schema.ts, ADR-0007) expose `string | null`
# fields whose null-safety only exists under the strict flags; with strict
# removed every other gate (lint, build, tests) stays green while the typing
# guarantee disappears silently (found by review mutation).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if ! grep -F -q '"strict": true' frontend/tsconfig.json; then
  echo "error: frontend/tsconfig.json lost \"strict\": true — TypeScript null-safety (and the value of the generated types) would be off; restore it (AGENTS.md honest typing, ADR-0007)" >&2
  exit 1
fi
echo "TypeScript strict enabled in frontend/tsconfig.json."
