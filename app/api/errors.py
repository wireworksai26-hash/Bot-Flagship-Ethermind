from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import AppError, RateLimited

log = logging.getLogger("api")

_HTTP_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed", 411: "length_required", 413: "payload_too_large"}


def _body(code: str, message: str, details=None) -> dict:
    body = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return {"error": body}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        headers = {}
        if isinstance(exc, RateLimited) and isinstance(exc.details, dict):
            headers["Retry-After"] = str(exc.details.get("retry_after", 1))
        if exc.status >= 500:
            log.error("AppError %s path=%s", exc.code, request.url.path, exc_info=exc)
        return JSONResponse(exc.as_dict(), status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        details = [
            {"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")), "message": e["msg"]}
            for e in exc.errors()
        ]
        return JSONResponse(_body("validation_error", "Data yang dikirim belum valid.", details), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        return JSONResponse(_body(code, str(exc.detail) if exc.status_code < 500 else "Kesalahan server."), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        rid = getattr(request.state, "request_id", "-")
        log.exception("Kesalahan tak terduga request_id=%s path=%s", rid, request.url.path)
        return JSONResponse(
            _body("internal_error", "Terjadi kesalahan di sistem kami. Coba lagi sebentar lagi.", {"request_id": rid}),
            status_code=500,
        )
