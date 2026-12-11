import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.body_limit import (
    ImportBodyLimitMiddleware,
    register_body_limit,
)
from app.api.errors import register_error_handlers
from app.api.middleware import RequestContextMiddleware
from app.api.v1.actions import router as actions_router
from app.api.v1.customers import router as customers_router
from app.api.v1.health import router as health_router
from app.api.v1.model import router as model_router
from app.api.v1.predictions import router as predictions_router
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.services.model_loader import load_active_model

setup_logging()
settings = get_settings()

# Single source of the OpenAPI ``info.version`` (ADR-0007): the dump is
# regenerated in the same PR as any contract change, and a deliberate bump
# of this constant is the escape hatch that lets a breaking API change pass
# the oasdiff CI gate. Import this constant instead of hardcoding versions.
API_VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Load the active model exactly once per process (issue #8).

    Every gate failure (missing artifact, divergent digest, incompatible
    contract or environment) raises here and aborts startup — the API
    never serves traffic without a verified model (ADR-0003, ADR-0017).
    Settings are re-read inside the lifespan so tests can repoint the
    models volume via environment variables.
    """
    current = get_settings()
    app.state.loaded_model = load_active_model(
        model_path=Path(current.MODEL_PATH),
        model_version=current.MODEL_VERSION,
        registry_path=(
            Path(current.MODEL_REGISTRY_PATH) if current.MODEL_REGISTRY_PATH else None
        ),
    )
    # Inference concurrency ceiling (issue #9, ADR-0012): excess requests
    # fail fast with 429 instead of queueing in the threadpool.
    app.state.predict_semaphore = threading.BoundedSemaphore(
        current.PREDICT_MAX_CONCURRENCY
    )
    yield
    app.state.loaded_model = None
    app.state.predict_semaphore = None


app = FastAPI(
    title="predict-flow",
    version=API_VERSION,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
# The import body cap runs INSIDE the request-context middleware, so an
# aborted upload still gets its request id and an access log line — and
# OUTSIDE the exception middleware it cannot reach, which is why its
# Content-Length layer answers the envelope itself (app.api.body_limit).
app.add_middleware(ImportBodyLimitMiddleware)
# Added last, runs first: every response — including CORS rejections and
# error envelopes — carries the request id and an access log line.
app.add_middleware(RequestContextMiddleware)
register_error_handlers(app)
# The cap sentinel raised while the multipart parser is still reading
# maps to the import cap's own envelope contract (same code the engine
# raises for direct callers).
register_body_limit(app)
app.include_router(health_router, prefix="/api/v1")
app.include_router(model_router, prefix="/api/v1")
app.include_router(predictions_router, prefix="/api/v1")
app.include_router(actions_router, prefix="/api/v1")
app.include_router(customers_router, prefix="/api/v1")
