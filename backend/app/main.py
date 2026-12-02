"""Application factory: ``uvicorn app.main:create_app --factory``."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.spa import mount_spa
from app.api.v1.router import api_router
from app.config import Settings, load_settings
from app.dependencies import build_container
from app.errors import AppError
from app.llm.client import LlmClient
from app.logging_setup import request_id_var, setup_logging
from app.schemas.errors import ErrorBody, ErrorResponse

logger = logging.getLogger(__name__)

_HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}


def _error_response(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(status_code=status, content=body.model_dump())


def configure_logging(settings: Settings, component: str = "backend") -> None:
    """Console plus a rotated ``<component>.log`` in the configured log directory."""
    setup_logging(
        settings.log_level,
        Path(settings.log_directory) / f"{component}.log",
        settings.log_max_bytes,
        settings.log_max_backup_files,
    )


def create_app(
    settings: Settings | None = None,
    llm: LlmClient | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    if settings is None:
        settings = load_settings()
        configure_logging(settings)
    container = build_container(settings, llm, clock)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "syssage backend starting",
            extra={"environment": settings.environment, "model": settings.ollama_model},
        )
        try:
            yield
        finally:
            await container.aclose()

    app = FastAPI(title="SysSage", version="0.1.0", lifespan=lifespan)
    app.state.container = container

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request_id_var.set(request.headers.get("x-request-id") or os.urandom(4).hex())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id_var.get()
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", []) if part != "body")
        detail = f"{where}: {first.get('msg', 'invalid value')}" if where else "invalid request"
        return _error_response(422, "validation_error", f"Invalid request ({detail}).")

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "internal_error")
        return _error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return _error_response(500, "internal_error", "Something went wrong on the server.")

    app.include_router(api_router)
    if settings.serve_frontend_dir:
        mount_spa(app, settings.serve_frontend_dir)
    return app
