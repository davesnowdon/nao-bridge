"""Sequence schema, validation and runs."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from ..sequences import plan_sequence, sequence_schema
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/sequences/schema")
    async def get_sequence_schema(request: Request) -> dict[str, Any]:
        query(request, set())
        return sequence_schema()

    @app.post("/api/sequences/validate")
    async def validate_sequence(request: Request) -> dict[str, Any]:
        query(request, set())
        return (await plan_sequence(core, await body(request, None))).wire()

    @app.post("/api/sequences/runs")
    async def run_sequence(request: Request) -> Response:
        query(request, set())
        document = await body(request, None)
        owner = session(request)
        sid, route = owner.public["id"], "POST /sequences/runs"
        key = request.headers.get("idempotency-key")
        if previous := core.replay_before_preflight(sid, route, key, document):
            return created(previous, "operations", 202)
        plan = await plan_sequence(core, document)
        result = await core.idempotent(
            sid,
            route,
            key,
            document,
            lambda: core.sequences.submit(owner, plan),
        )
        return created(result, "operations", 202)
