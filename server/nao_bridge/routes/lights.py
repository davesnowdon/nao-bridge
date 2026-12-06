"""Light group discovery and transitions."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/lights")
    async def light_groups(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.light_catalog()

    @app.post("/api/lights/transitions")
    async def light_transition(request: Request) -> Response:
        query(request, set())
        value = await body(request, "LightTransitionCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /lights/transitions",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.light_transition(owner, value),
        )
        return created(result, "operations", 202)
