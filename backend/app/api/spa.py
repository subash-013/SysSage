"""Optional static SPA serving with history-API fallback (never shadows /api)."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response

from app.schemas.errors import ErrorBody, ErrorResponse

logger = logging.getLogger(__name__)


def mount_spa(app: FastAPI, directory: str) -> None:
    root = Path(directory).resolve()
    index = root / "index.html"
    if not index.is_file():
        logger.warning(
            "SERVE_FRONTEND_DIR has no index.html; not serving the SPA", extra={"dir": directory}
        )
        return

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            body = ErrorResponse(error=ErrorBody(code="not_found", message="Unknown API route."))
            return JSONResponse(status_code=404, content=body.model_dump())
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)
