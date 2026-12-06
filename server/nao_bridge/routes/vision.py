"""Cameras, still captures, previews, vision observers and face tracking."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response, StreamingResponse

from ..camera_previews import BOUNDARY
from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/vision/cameras")
    async def cameras(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.vision.cameras()

    @app.post("/api/vision/captures")
    async def capture_image(request: Request) -> Response:
        query(request, set())
        value = await body(request, "CameraCaptureCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/captures",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.vision.capture(owner, value),
        )
        return created(result, "operations", 202)

    @app.post("/api/vision/previews")
    async def create_preview(request: Request) -> Response:
        query(request, set())
        value = await body(request, "CameraPreviewCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/previews",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.camera_previews.create(owner, value),
        )
        return created(result, "vision/previews", 201)

    @app.get("/api/vision/previews/{preview_id}")
    async def get_preview(request: Request, preview_id: str) -> dict[str, Any]:
        query(request, set())
        item = core.camera_previews.get(preview_id, session(request, False).public["id"])
        return copy.deepcopy(item.public)

    @app.get("/api/vision/previews/{preview_id}/content")
    async def preview_content(request: Request, preview_id: str) -> Response:
        query(request, set())
        item = core.camera_previews.get(preview_id, session(request).public["id"])
        token = core.camera_previews.attach(item)
        request.scope["nao_stream_cleanup"] = lambda: core.camera_previews.detach(item, token)
        return StreamingResponse(
            core.camera_previews.stream(item, token),
            media_type="multipart/x-mixed-replace; boundary=" + BOUNDARY,
            headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/vision/previews/{preview_id}/stop")
    async def stop_preview(request: Request, preview_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        item = core.camera_previews.get(preview_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/previews/" + preview_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.camera_previews.stop(item),
        )
        return created(result, "vision/previews", 202)

    @app.post("/api/vision/observers")
    async def create_vision_observer(request: Request) -> Response:
        query(request, set())
        value = await body(request, "VisionObserverCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/observers",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.vision_observers.create(owner, value),
        )
        return created(result, "vision/observers", 201)

    @app.get("/api/vision/observers/{observer_id}")
    async def get_vision_observer(request: Request, observer_id: str) -> dict[str, Any]:
        query(request, set())
        return copy.deepcopy(
            core.vision_observers.get(observer_id, session(request, False).public["id"]).public
        )

    @app.post("/api/vision/observers/{observer_id}/stop")
    async def stop_vision_observer(request: Request, observer_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        item = core.vision_observers.get(observer_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/observers/" + observer_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.vision_observers.stop(item),
        )
        return created(result, "vision/observers", 202)

    @app.post("/api/vision/trackers")
    async def create_tracker(request: Request) -> Response:
        query(request, set())
        value = await body(request, "VisionTrackerCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/trackers",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.start_face_tracker(owner),
        )
        return created(result, "vision/trackers", 201)

    @app.get("/api/vision/trackers/{tracker_id}")
    async def get_tracker(request: Request, tracker_id: str) -> dict[str, Any]:
        query(request, set())
        return core.tracker_view(core.tracker(tracker_id, session(request, False).public["id"]))

    @app.post("/api/vision/trackers/{tracker_id}/stop")
    async def stop_tracker(request: Request, tracker_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        op = core.tracker(tracker_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /vision/trackers/" + tracker_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.stop_face_tracker(op),
        )
        return created(result, "vision/trackers", 202)
