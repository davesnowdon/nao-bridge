"""Retained assets: listing, WAV upload, metadata, content and deletion."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.requests import ClientDisconnect
from starlette.responses import Response

from ..core import Core
from ..errors import BridgeError
from ..wav import CONTENT_TYPE as WAV_CONTENT_TYPE
from .support import bounded_int, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/assets")
    async def list_assets(request: Request) -> dict[str, Any]:
        query(request, {"cursor", "limit"})
        core.recordings.http.check()
        limit = bounded_int(request, "limit", 50, 100, 1)
        values = sorted(
            (
                value
                for aid, value in core.recordings.assets.items()
                if aid not in core.recordings.http.deleting
            ),
            key=lambda value: (value["created_at"], value["id"]),
        )
        cursor = request.query_params.get("cursor")
        if cursor:
            positions = [index for index, value in enumerate(values) if value["id"] == cursor]
            if not positions:
                raise BridgeError("invalid_request", "Cursor is invalid or expired")
            values = values[positions[0] + 1 :]
        page = values[:limit]
        return {
            "items": copy.deepcopy(page),
            "next_cursor": page[-1]["id"] if len(values) > limit else None,
        }

    @app.post("/api/assets")
    async def upload_asset(request: Request) -> Response:
        query(request, set())
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != WAV_CONTENT_TYPE
        ):
            raise BridgeError("unsupported_media_type", "Content-Type must be audio/wav", 415)
        sid = session(request).public["id"]
        try:
            asset = await core.recordings.http.upload(
                sid, request.headers.get("idempotency-key"), request.stream()
            )
        except ClientDisconnect as exc:
            raise BridgeError("upload_incomplete", "Audio upload was interrupted", 400) from exc
        return created(asset, "assets", 201)

    @app.get("/api/assets/{asset_id}")
    async def get_asset(request: Request, asset_id: str) -> dict[str, Any]:
        query(request, set())
        return copy.deepcopy(core.recordings.http.get(asset_id))

    @app.get("/api/assets/{asset_id}/content")
    async def asset_content(request: Request, asset_id: str) -> Response:
        query(request, set())
        return await core.recordings.http.content(
            asset_id, request.headers.get("range"), request.headers.get("if-range")
        )

    @app.delete("/api/assets/{asset_id}")
    async def delete_asset(request: Request, asset_id: str) -> Response:
        query(request, set())
        await core.recordings.http.delete(asset_id)
        return Response(status_code=204)
