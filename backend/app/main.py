"""FastAPI application factory and /api/v1 router registration."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.config import get_backend_settings
from backend.app.routers import auth, datasets, health, projects


def create_app() -> FastAPI:
    """Create and configure the PipeCraft 2.0 FastAPI application."""
    settings = get_backend_settings()

    app = FastAPI(
        title="PipeCraft 2.0 API",
        version="2.0.0",
        description="Cloud-Based Retail Data Ingestion & ETL Platform API",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(Exception)
    async def safe_unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
        # Never expose internal stack traces or credentials to clients
        return JSONResponse(
            status_code=500,
            content={"detail": "An unexpected internal error occurred."},
        )

    api_prefix = "/api/v1"
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(projects.router, prefix=api_prefix)
    app.include_router(datasets.router, prefix=api_prefix)

    return app


app = create_app()
