import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response

from .backend import Backend, FakeBackend
from .config import Settings
from .core import Core
from .errors import BridgeError
from .events import StreamWriteTimeout
from .routes import register_routes

LOG = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, backend: Backend | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.validate()
    if backend is None:
        if settings.backend == "fake":
            backend = FakeBackend()
        else:
            from .ipc import AgentBackend

            backend = AgentBackend(settings)
    core = Core(settings, backend)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await core.start()
        try:
            yield
        finally:
            await core.close()

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.core = core
    app.state.settings = settings

    def error_response(request: Request, exc: BridgeError) -> JSONResponse:
        headers = {"X-Request-ID": request.state.request_id}
        if exc.status == 429:
            headers["Retry-After"] = "1"
        return JSONResponse(
            {"error": exc.payload(), "request_id": request.state.request_id},
            status_code=exc.status,
            headers=headers,
        )

    @app.middleware("http")
    async def boundary(request: Request, call_next: Any) -> Response:
        request.state.request_id = uuid.uuid4().hex
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request.state.request_id
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        except BridgeError as exc:
            return error_response(request, exc)
        except Exception:
            LOG.exception("Unhandled request failure id=%s", request.state.request_id)
            return error_response(
                request, BridgeError("internal_error", "Unexpected bridge failure", 500)
            )

    @app.exception_handler(BridgeError)
    async def bridge_error(request: Request, exc: BridgeError) -> Response:
        return error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        return error_response(
            request, BridgeError("invalid_request", "Invalid route or query parameters")
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        return error_response(
            request,
            BridgeError(
                "not_found" if exc.status_code == 404 else "invalid_request",
                "Route not found" if exc.status_code == 404 else "Method not allowed",
                exc.status_code,
            ),
        )

    register_routes(app, core)

    app.add_middleware(StreamWriteTimeout, timeout=settings.sse_write_timeout_seconds)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        allow_private_network=True,
        expose_headers=[
            "Location",
            "X-Request-ID",
            "Retry-After",
            "ETag",
            "Accept-Ranges",
            "Content-Range",
            "Content-Length",
            "Content-Disposition",
        ],
    )
    return app
