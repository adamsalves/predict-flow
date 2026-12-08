"""Pre-read body cap for the CSV import upload (issue #22, D28).

FastAPI parses the multipart body BEFORE resolving dependencies (the
request handler awaits ``request.form()`` before
``solve_dependencies``), so a ``Depends`` cap would always see an
already-consumed stream — the pre-read guarantee can only be enforced
outside the route, at the ASGI edge. This module owns that edge for the
import path, with the two layers the approved design specifies:

1. **Content-Length**: a parseable length over ``IMPORT_MAX_BYTES``
   answers the 413 envelope without reading a single body byte. Garbage
   and negative headers are ignored — the streamed count decides.
2. **Streamed count**: the receive wrapper counts every body chunk as
   it arrives and aborts at the first one that takes the total over the
   cap, so chunked uploads (no Content-Length) and lying headers cannot
   be spooled.

The cap also bounds the multipart parser's own appetite: file parts
spool to disk with no parser-side size limit and field parts retain up
to ``max_fields × max_part_size`` (1000 × 1 MiB) in memory, so the
pre-read cap is the bound that keeps an oversized upload from costing
disk and memory before any validation runs. The engine keeps its own
byte cap for direct callers — defense in depth, never the only guard.
"""

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import current_request_id, error_response
from app.core.config import get_settings
from app.services.errors import ImportPayloadTooLargeError

# The registered import route path: ``main.py`` mounts the routers at
# ``/api/v1`` and the route declares ``/customers/import``, so the edge
# guard assembles the same full path. It cannot import the route module
# (the route has no reason to know the edge exists); the HTTP tests post
# to exactly this path and assert the cap's answers, so a route move that
# leaves the guard behind fails the suite loudly instead of silently
# unguarding it.
IMPORT_PATH = "/api/v1/customers/import"


class ImportBodyLimitExceeded(HTTPException):
    """The streamed body passed the import byte cap (D28).

    Raised by the middleware's receive wrapper while the multipart
    parser is still reading: FastAPI's request handler re-raises
    ``HTTPException``s unchanged, so the exception travels to the
    exception middleware, where this class's own registered handler
    (matched before the generic ``StarletteHTTPException`` one on the
    class MRO) answers the import cap's envelope.
    """

    def __init__(self, limit: int) -> None:
        super().__init__(
            status_code=413,
            detail=f"the upload exceeds the {limit}-byte import cap",
        )


def register_body_limit(app: FastAPI) -> None:
    """Wire the cap sentinel's envelope handler (called once by main)."""

    @app.exception_handler(ImportBodyLimitExceeded)
    async def import_body_limit_handler(
        request: Request, exc: ImportBodyLimitExceeded
    ) -> JSONResponse:
        """Map the cap sentinel to the envelope the engine's own cap
        raises: same status, same code, client-safe message — one
        contract for every 413 of the import, whichever layer enforced
        it."""
        error = ImportPayloadTooLargeError(str(exc.detail))
        return error_response(
            status_code=error.status_code,
            code=error.code,
            message=str(error),
            request_id=current_request_id(request),
        )


class ImportBodyLimitMiddleware:
    """Abort an oversized import upload before the multipart parse.

    Guards only the import path: every other route passes through
    untouched (their contracts keep their own limits — the predict
    payload is a small JSON body, never this cap's business).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") != IMPORT_PATH:
            await self.app(scope, receive, send)
            return
        limit = get_settings().IMPORT_MAX_BYTES
        content_length = _content_length(scope)
        if content_length is not None and content_length > limit:
            # Layer 1: nothing was read — answer the envelope at the edge.
            await self._too_large(scope, receive, send)
            return
        total = 0

        async def limited_receive() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b"") or b"")
                if total > limit:
                    # Layer 2: the abort unwinds through FastAPI's form
                    # parse (HTTPExceptions are re-raised unchanged) to
                    # the registered handler — the endpoint never runs.
                    raise ImportBodyLimitExceeded(limit)
            return message

        await self.app(scope, limited_receive, send)

    async def _too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The edge answers BEFORE the router runs, so FastAPI never stamps
        # ``scope["route"]`` and the access log would label this line
        # ``<unmatched>``. The import route is fixed and has no path
        # parameters, so the raw path IS its low-cardinality template;
        # stamping the path keeps the line attributable (the access log
        # masks from the raw path — a future path param would need the
        # real route object instead).
        scope["route"] = IMPORT_PATH
        limit = get_settings().IMPORT_MAX_BYTES
        error = ImportPayloadTooLargeError(
            f"the upload exceeds the {limit}-byte import cap"
        )
        response = error_response(
            status_code=error.status_code,
            code=error.code,
            message=str(error),
            request_id=current_request_id(Request(scope)),
        )
        await response(scope, receive, send)


def _content_length(scope: Scope) -> int | None:
    """The parsed ``Content-Length``, or ``None`` when absent or
    unparsable (the streamed count decides); a negative value parses and
    simply never exceeds the cap."""
    headers = scope.get("headers")
    if not isinstance(headers, list):
        return None
    for name, value in headers:
        if name == b"content-length" and isinstance(value, bytes):
            try:
                return int(value.decode("latin-1"))
            except ValueError:
                return None
    return None
