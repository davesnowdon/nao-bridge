"""Bounded sample, camera and microphone recordings."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.post("/api/recordings")
    async def create_recording(request: Request) -> Response:
        query(request, set())
        value = await body(request, "RecordingCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /recordings",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.recordings.create(owner, value),
        )
        return created(result, "recordings", 201)

    @app.get("/api/recordings/{recording_id}")
    async def get_recording(request: Request, recording_id: str) -> dict[str, Any]:
        query(request, set())
        return copy.deepcopy(
            core.recordings.get(recording_id, session(request, False).public["id"]).public
        )

    @app.post("/api/recordings/{recording_id}/stop")
    async def stop_recording(request: Request, recording_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        item = core.recordings.get(recording_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /recordings/" + recording_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.recordings.stop(item),
        )
        return created(result, "recordings", 202)
