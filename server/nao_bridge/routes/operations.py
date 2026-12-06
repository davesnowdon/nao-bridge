"""Operation read-back, listing and cancellation."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..contract import SCHEMAS
from ..core import Core
from ..errors import BridgeError
from .support import body, bounded_int, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/operations/{operation_id}")
    async def get_operation(request: Request, operation_id: str) -> dict[str, Any]:
        return copy.deepcopy(
            core.operation(
                operation_id,
                request.headers.get("x-session-id"),
            ).public
        )

    @app.get("/api/operations")
    async def list_operations(request: Request) -> dict[str, Any]:
        query(request, {"status", "parent_id", "cursor", "limit"})
        sid = request.headers.get("x-session-id")
        session(request, False)
        status = request.query_params.get("status")
        if status and status not in SCHEMAS["$defs"]["Operation"]["properties"]["status"]["enum"]:
            raise BridgeError("invalid_request", "Unknown operation status")
        limit = bounded_int(request, "limit", 50, 100, 1)
        parent = request.query_params.get("parent_id")
        if parent:
            core.operation(parent, sid)
        values = [
            op.public
            for op in core.operations.values()
            if op.public["session_id"] == sid
            and (not status or op.public["status"] == status)
            and (not parent or op.public.get("parent_id") == parent)
        ]
        cursor = request.query_params.get("cursor")
        if cursor:
            positions = [i for i, value in enumerate(values) if value["id"] == cursor]
            if not positions:
                raise BridgeError("invalid_request", "Cursor is invalid or expired")
            values = values[positions[0] + 1 :]
        page = values[:limit]
        return {
            "items": copy.deepcopy(page),
            "next_cursor": page[-1]["id"] if len(values) > limit else None,
        }

    @app.post("/api/operations/{operation_id}/cancel")
    async def cancel(request: Request, operation_id: str) -> Response:
        await body(request, "EmptyRequest")
        item = session(request)
        op = core.operation(operation_id, item.public["id"])
        return created(await core.cancel(op), "operations", 202)
