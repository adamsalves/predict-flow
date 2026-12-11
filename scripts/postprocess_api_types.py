#!/usr/bin/env python3
"""Deterministic post-processor for the openapi-typescript output (ADR-0007).

openapi-typescript 7.13.0 renders FastAPI's recursive ``JsonValue`` schema
(pydantic's ``dict[str, JsonValue]`` audit payloads in
``backend/app/schemas/retention_action.py``) as a self-referencing property
annotation resolved through an indexed access (the exact literal lives in
``GENERATED_ANNOTATION`` below):
TypeScript rejects a self-reference through an indexed access with TS2502
("'JsonValue' is referenced directly or indirectly in its own type
annotation"): indexed accesses are resolved eagerly, unlike recursion
declared through interfaces, which the compiler defers. This script rewrites
that single property into a module-level declaration using interface
indirection — the canonical TypeScript shape for a recursive JSON value:

    type OpenapiJsonValue =
        | components["schemas"]["JsonScalar"]
        | OpenapiJsonValueArray
        | OpenapiJsonValueObject;
    interface OpenapiJsonValueArray extends Array<OpenapiJsonValue> {}
    interface OpenapiJsonValueObject {
        [key: string]: OpenapiJsonValue;
    }

    ...
    JsonValue: OpenapiJsonValue;

The rewrite is byte-deterministic and fail-closed: it expects the exact
annotation above; if the codegen output ever changes shape (an upstream fix,
a new codegen version or a schema change), it exits 1 with a clear message
instead of letting uncompilable output slip through silently. It is run by
``scripts/update_openapi_types.sh`` and ``scripts/check_openapi_codegen.sh``
— never by hand. The committed ``frontend/openapi.json`` dump is NOT touched:
it stays byte-identical to the FastAPI export that ``GET /api/openapi.json``
serves.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The exact annotation openapi-typescript 7.13.0 emits for the recursive
# JsonValue schema, kept literal so a codegen change cannot slip through.
GENERATED_ANNOTATION = (
    '        JsonValue: components["schemas"]["JsonScalar"] |'
    ' components["schemas"]["JsonValue"][] | {\n'
    '            [key: string]: components["schemas"]["JsonValue"];\n'
    "        };\n"
)
REPLACED_ANNOTATION = "        JsonValue: OpenapiJsonValue;\n"

# Marker of an already post-processed file (idempotency for the check gate).
MARKER = "// Post-processed from the openapi-typescript output (ADR-0007)"

# Module-level declaration the property points at; the interfaces defer the
# recursion that the indexed access could not.
DECLARATIONS = (
    MARKER + "\n"
    "// The recursive JsonValue schema (pydantic's dict[str, JsonValue] audit\n"
    "// payloads) self-references through an indexed access, which TypeScript\n"
    "// rejects with TS2502; interfaces defer the recursion. Upstream\n"
    "// openapi-typescript 7.13.0 does not emit this shape yet.\n"
    "type OpenapiJsonValue =\n"
    '    | components["schemas"]["JsonScalar"]\n'
    "    | OpenapiJsonValueArray\n"
    "    | OpenapiJsonValueObject;\n"
    "interface OpenapiJsonValueArray extends Array<OpenapiJsonValue> {}\n"
    "interface OpenapiJsonValueObject {\n"
    "    [key: string]: OpenapiJsonValue;\n"
    "}\n"
    "\n"
)

# First top-level declaration in the generated file; the declarations are
# inserted right before it, after the auto-generated header comment.
FIRST_DECLARATION = "export interface paths {"


def main(argv: list[str]) -> int:
    """Post-process the given generated file in place."""
    if len(argv) != 2:
        sys.stderr.write("usage: postprocess_api_types.py <generated-file>\n")
        return 2
    path = Path(argv[1])
    text = path.read_text(encoding="utf-8")

    if MARKER in text and REPLACED_ANNOTATION in text:
        # Already post-processed (the check gate re-runs this on fresh
        # output; the committed file may also be fed in directly).
        return 0

    if GENERATED_ANNOTATION not in text:
        sys.stderr.write(
            "error: unexpected openapi-typescript output — the recursive"
            " JsonValue annotation was not found; update"
            " scripts/postprocess_api_types.py to match the new output\n"
        )
        return 1
    if FIRST_DECLARATION not in text:
        sys.stderr.write(
            "error: unexpected openapi-typescript output — no"
            f" '{FIRST_DECLARATION}' anchor found; update"
            " scripts/postprocess_api_types.py\n"
        )
        return 1

    text = text.replace(GENERATED_ANNOTATION, REPLACED_ANNOTATION, 1)
    text = text.replace(FIRST_DECLARATION, DECLARATIONS + FIRST_DECLARATION, 1)
    path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
