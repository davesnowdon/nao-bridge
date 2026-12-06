"""Event types, subscriptions and the SSE stream."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response, StreamingResponse

from ..core import EVENT_TYPES, Core
from .support import body, created, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/events/types")
    async def event_types() -> dict[str, Any]:
        return {
            "items": [
                {
                    "type": name,
                    "schema": "/api/schemas.json#/$defs/" + schema,
                    "support": core.capabilities()["features"]["touch.changed"]
                    if name == "touch.changed"
                    else core.capabilities()["features"][name]
                    if name
                    in {
                        "speech.activity",
                        "motion.posture_changed",
                        "motion.fall_changed",
                        "behavior.changed",
                        "autonomy.changed",
                    }
                    else core.capabilities()["features"]["speech.listeners"]
                    if name in {"speech.recognized", "speech.listener_changed"}
                    else core.capabilities()["features"]["sensors.observers"]
                    if name == "sensor.observer_changed"
                    else core.capabilities()["features"]["vision.observers"]
                    if name in {"vision.observer_changed", "vision.detections"}
                    else core.capabilities()["features"]["vision.face_tracking"]
                    if name == "vision.tracker_changed"
                    else core.capabilities()["features"]["recordings"]
                    if name == "recording.changed"
                    else core.capabilities()["features"]["assets"]
                    if name == "asset.created"
                    else {"status": "available", "reason": None},
                }
                for name, schema in EVENT_TYPES.items()
            ],
            "next_cursor": None,
        }

    @app.post("/api/events/subscriptions")
    async def create_subscription(request: Request) -> Response:
        value = await body(request, "SubscriptionCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /events/subscriptions",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.create_subscription(item, value),
        )
        return created(result, "events/subscriptions", 201)

    @app.get("/api/events/subscriptions/{subscription_id}")
    async def get_subscription(request: Request, subscription_id: str) -> dict[str, Any]:
        return copy.deepcopy(
            core.subscription(subscription_id, request.headers.get("x-session-id")).public
        )

    @app.delete("/api/events/subscriptions/{subscription_id}")
    async def delete_subscription(request: Request, subscription_id: str) -> Response:
        sub = core.subscription(subscription_id, request.headers.get("x-session-id"))
        sub.close()
        del core.subscriptions[subscription_id]
        return Response(status_code=204)

    @app.get("/api/events/subscriptions/{subscription_id}/stream")
    async def stream(request: Request, subscription_id: str) -> Response:
        sub = core.subscription(subscription_id, request.headers.get("x-session-id"))
        buffer, initial = core.attach(sub, request.headers.get("last-event-id"))
        request.scope["nao_stream_cleanup"] = lambda: core.detach(sub, buffer)
        return StreamingResponse(
            core.stream(sub, buffer, initial),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
