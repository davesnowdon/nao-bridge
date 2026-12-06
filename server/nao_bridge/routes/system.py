"""Liveness, the published contract and the bundled Swagger UI."""

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from ..contract import OPENAPI, SCHEMAS
from ..core import Core

DOC_ASSETS = Path(__file__).parent.parent / "static" / "swagger-ui"


def register(app: FastAPI, core: Core) -> None:
    @app.get("/health/live")
    async def live() -> dict[str, Any]:
        return {"status": "ok", "robot_connected": core.connection == "connected"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        connected = core.connection == "connected"
        return JSONResponse(
            {"status": "ok" if connected else "degraded", "robot_connected": connected},
            status_code=200 if connected else 503,
        )

    @app.get("/api/openapi.json")
    async def openapi() -> dict[str, Any]:
        return OPENAPI

    @app.get("/api/schemas.json")
    async def schemas() -> dict[str, Any]:
        return SCHEMAS

    @app.get("/")
    async def index() -> RedirectResponse:
        return RedirectResponse("/docs")

    @app.get("/docs/swagger-ui-bundle.js")
    async def docs_script() -> FileResponse:
        return FileResponse(DOC_ASSETS / "swagger-ui-bundle.js", media_type="text/javascript")

    @app.get("/docs/swagger-ui.css")
    async def docs_style() -> FileResponse:
        return FileResponse(DOC_ASSETS / "swagger-ui.css", media_type="text/css")

    @app.get("/docs", response_class=HTMLResponse)
    async def docs() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/api/openapi.json",
            title="NAO Bridge API",
            swagger_js_url="/docs/swagger-ui-bundle.js",
            swagger_css_url="/docs/swagger-ui.css",
            swagger_favicon_url="data:,",
            swagger_ui_parameters={
                "validatorUrl": None,
                "displayRequestDuration": True,
            },
        )
