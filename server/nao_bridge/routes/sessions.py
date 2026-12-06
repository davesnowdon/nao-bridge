"""Session leases: create, read, renew, close and revoke."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from ..errors import BridgeError
from .support import body, created, session


def register(app: FastAPI, core: Core) -> None:
    @app.post("/api/sessions")
    async def create_session(request: Request) -> Response:
        value = await body(request, "SessionCreate")
        result = await core.idempotent(
            core.instance,
            "POST /sessions",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.create_session(value),
        )
        return created(result, "sessions", 201)

    @app.get("/api/sessions/{session_id}")
    async def get_session(request: Request, session_id: str) -> dict[str, Any]:
        item = session(request, False)
        if item.public["id"] != session_id:
            raise BridgeError("forbidden", "Session header does not match route", 403)
        return copy.deepcopy(item.public)

    @app.patch("/api/sessions/{session_id}")
    async def renew_session(request: Request, session_id: str) -> dict[str, Any]:
        await body(request, "SessionRenew")
        item = session(request)
        if item.public["id"] != session_id:
            raise BridgeError("forbidden", "Session header does not match route", 403)
        return core.renew(item)

    @app.post("/api/sessions/{session_id}/close")
    async def close_session(request: Request, session_id: str) -> Response:
        value = await body(request, "EmptyRequest")
        item = session(request, False)
        if item.public["id"] != session_id:
            raise BridgeError("forbidden", "Session header does not match route", 403)
        result = await core.idempotent(
            session_id,
            "POST /sessions/" + session_id + "/close",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.close_session(item),
            recovery=True,
        )
        return created(result, "operations", 202)

    @app.post("/api/sessions/{session_id}/revoke")
    async def revoke_session(request: Request, session_id: str) -> Response:
        value = await body(request, "SessionRevoke")
        item = core.sessions.get(session_id)
        if not item:
            raise BridgeError("not_found", "Unknown session", 404)
        result = await core.idempotent(
            session_id,
            "POST /sessions/" + session_id + "/revoke",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.close_session(item, value),
            recovery=True,
        )
        return created(result, "operations", 202)
