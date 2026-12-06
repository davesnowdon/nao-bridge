"""Robot identity, capabilities, shared state, diagnostics and the robot-wide stop."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, bounded_int, created, query, session


def register(app: FastAPI, core: Core) -> None:
    settings = core.settings

    @app.get("/api/robot")
    async def robot() -> dict[str, Any]:
        return core.robot()

    @app.get("/api/robot/capabilities")
    async def capabilities() -> dict[str, Any]:
        return core.capabilities()

    @app.get("/api/state")
    async def state(request: Request) -> dict[str, Any]:
        query(request, {"include", "max_age_ms", "wait_for_fresh_ms"})
        groups = request.query_params.get("include", "sensors").split(",")
        max_age = bounded_int(request, "max_age_ms", 250, 60000)
        wait_ms = bounded_int(request, "wait_for_fresh_ms", 0, settings.max_state_wait_ms)
        return await core.fresh_state(groups, max_age, wait_ms)

    @app.get("/api/robot/diagnostics")
    async def diagnostics(request: Request) -> dict[str, Any]:
        return await core.diagnostics()

    @app.post("/api/robot/stop")
    async def stop(request: Request) -> Response:
        value = await body(request, "StopRequest")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /robot/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.priority_stop(item),
            recovery=True,
        )
        return created(result, "operations", 202)
