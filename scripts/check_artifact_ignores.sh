#!/usr/bin/env bash
# Guard checks ensuring local ML artifacts and datasets can never be committed
# to git nor baked into the runtime image (ADR-0017).
#
# Three layers are verified:
#   1. .gitignore covers a representative set of artifact/dataset paths
#      (git check-ignore works on paths that do not exist yet);
#   2. backend/.dockerignore excludes the artifact base directories and
#      binary artifact extensions from the Docker build context;
#   3. the frontend's regenerable outputs (dist, node_modules, .angular)
#      are not tracked by git (huge, regenerable, never source of truth).
#
# Exits 0 when all layers hold, 1 listing the gaps otherwise.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Representative artifact/dataset paths that must stay out of version control.
GITIGNORED_PATHS=(
  "models/v1/model.joblib"
  "ml-artifacts/v1/model.joblib"
  "ml-artifacts/publication_registry.json"
  "backend/models/v1/model.joblib"
  "backend/models/v1/model_meta.json"
  "data/raw/train.csv"
  "datasets/telco.csv"
  "backend/artifacts/run/model.joblib"
)

not_ignored=()
for path in "${GITIGNORED_PATHS[@]}"; do
  if ! git check-ignore -q "$path"; then
    not_ignored+=("$path")
  fi
done

# Base directories and binary extensions that must stay out of the image.
DOCKERIGNORE="backend/.dockerignore"
DOCKERIGNORE_ENTRIES=(
  "models/"
  "data/"
  "datasets/"
  "*.joblib"
  "*.parquet"
)

missing_entries=()
for entry in "${DOCKERIGNORE_ENTRIES[@]}"; do
  if ! grep -qxF "$entry" "$DOCKERIGNORE"; then
    missing_entries+=("$entry")
  fi
done

# Frontend regenerable outputs (issue #12): never tracked, and the ignore
# rules must hold even before the directories exist.
FRONTEND_TRACKED_PATHS=(
  "frontend/dist"
  "frontend/node_modules"
  "frontend/.angular"
)
FRONTEND_IGNORED_PATHS=(
  "frontend/dist/predict-flow-ui/index.html"
  "frontend/node_modules/.package-lock.json"
  "frontend/.angular/cache"
)

frontend_tracked=()
for path in "${FRONTEND_TRACKED_PATHS[@]}"; do
  # ls-files on a directory lists every tracked file inside it.
  while IFS= read -r tracked; do
    frontend_tracked+=("$tracked")
  done < <(git ls-files "$path")
done

frontend_not_ignored=()
for path in "${FRONTEND_IGNORED_PATHS[@]}"; do
  if ! git check-ignore -q "$path"; then
    frontend_not_ignored+=("$path")
  fi
done

if ((${#frontend_tracked[@]} > 0 || ${#frontend_not_ignored[@]} > 0)); then
  if ((${#frontend_tracked[@]} > 0)); then
    printf 'Frontend build/dependency paths tracked by git (must stay regenerable only):\n' >&2
    printf '  %s\n' "${frontend_tracked[@]}" >&2
  fi
  if ((${#frontend_not_ignored[@]} > 0)); then
    printf 'Frontend output paths not covered by .gitignore:\n' >&2
    printf '  %s\n' "${frontend_not_ignored[@]}" >&2
  fi
  exit 1
fi

if ((${#not_ignored[@]} > 0 || ${#missing_entries[@]} > 0)); then
  if ((${#not_ignored[@]} > 0)); then
    printf 'Not ignored by .gitignore:\n' >&2
    printf '  %s\n' "${not_ignored[@]}" >&2
  fi
  if ((${#missing_entries[@]} > 0)); then
    printf 'Missing from %s:\n' "$DOCKERIGNORE" >&2
    printf '  %s\n' "${missing_entries[@]}" >&2
  fi
  exit 1
fi

echo "Artifact protection OK: git and Docker ignore all artifact/dataset paths, and frontend build outputs stay out of git."
