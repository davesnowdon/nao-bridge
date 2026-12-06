"""Installed behaviour discovery and runs."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from ..errors import BridgeError
from .support import body, bounded_int, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/behaviors")
    async def behavior_catalog(request: Request) -> dict[str, Any]:
        query(request, {"cursor", "limit"})
        cursor = request.query_params.get("cursor")
        if cursor is not None and (not cursor.strip() or len(cursor.encode("utf-8")) > 256):
            raise BridgeError("invalid_request", "Invalid behavior cursor")
        return await core.behavior_page(cursor, bounded_int(request, "limit", 12, 12, 1))

    @app.post("/api/behaviors/runs")
    async def behavior_run(request: Request) -> Response:
        query(request, set())
        value = await body(request, "BehaviorRunCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /behaviors/runs",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.behavior_run(owner, value),
        )
        return created(result, "operations", 202)
