"""Autonomy settings, profiles and profile runs."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.post("/api/autonomy/transitions")
    async def configure_autonomy(request: Request) -> Response:
        value = await body(request, "AutonomyTransitionCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /autonomy/transitions",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.configure_autonomy(item, value),
        )
        return created(result, "operations", 202)

    @app.get("/api/autonomy/profiles")
    async def autonomy_profiles(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.autonomy_profiles()

    @app.post("/api/autonomy/profile_runs")
    async def run_autonomy_profile(request: Request) -> Response:
        query(request, set())
        value = await body(request, "AutonomyProfileRunCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /autonomy/profile_runs",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.apply_autonomy_profile(owner, value),
        )
        return created(result, "operations", 202)
