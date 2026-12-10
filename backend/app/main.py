"""FastAPI application factory and /api/v1 router registration."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.dependencies import _singleton_postgres_repo
from backend.app.logging_config import configure_backend_logging
from backend.app.middleware.rate_limit import (
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
)
from backend.app.middleware.request_id import RequestIDMiddleware
from backend.app.routers import auth, analytics, datasets, health, jobs, projects, quality, warehouse


def create_app(
    settings_override: BackendSettings | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create and configure the PipeCraft 2.0 FastAPI application."""
    settings = settings_override or get_backend_settings()
    configure_backend_logging(settings)
    app_logger = logging.getLogger(__name__)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Validate PostgreSQL connectivity & schema readiness on startup (read-only; never auto-creates tables).
        # If PostgreSQL is temporarily unavailable or unmigrated, start in degraded mode so
        # /health/live returns 200 and /health/ready returns 503 until DB/schema recovers.
        if settings.platform_persistence == "postgres":
            try:
                _singleton_postgres_repo().verify_schema_ready()
            except Exception as exc:
                app_logger.warning(
                    "PostgreSQL startup readiness check failed (%s); "
                    "starting in degraded mode until database and migrations 03-05 are ready.",
                    type(exc).__name__,
                )
        yield

    app = FastAPI(
        title="PipeCraft 2.0 API",
        version="2.0.0",
        description="Cloud-Based Retail Data Ingestion & ETL Platform API",
        lifespan=lifespan,
    )

    # Middleware execution order (last added = outermost):
    # Client -> CORSMiddleware -> RequestIDMiddleware -> RateLimitMiddleware -> Router
    # This ensures 429 and error responses receive both X-Request-ID and CORS headers.
    if settings.rate_limit_enabled:
        app.add_middleware(
            RateLimitMiddleware,
            settings=settings,
            limiter=rate_limiter,
        )

    app.add_middleware(RequestIDMiddleware, settings=settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", settings.request_id_header],
        expose_headers=[settings.request_id_header],
    )

    @app.exception_handler(Exception)
    async def safe_unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
        # RequestIDMiddleware logs the sanitized exception; ensure 500 still carries X-Request-ID
        req_id = getattr(request.state, "request_id", None)
        headers = {settings.request_id_header: req_id} if req_id else None
        return JSONResponse(
            status_code=500,
            content={"detail": "An unexpected internal error occurred."},
            headers=headers,
        )

    api_prefix = "/api/v1"
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(projects.router, prefix=api_prefix)
    app.include_router(datasets.router, prefix=api_prefix)
    app.include_router(jobs.router, prefix=api_prefix)
    app.include_router(warehouse.router, prefix=api_prefix)
    app.include_router(quality.router, prefix=api_prefix)
    app.include_router(analytics.router, prefix=api_prefix)

    return app


app = create_app()
