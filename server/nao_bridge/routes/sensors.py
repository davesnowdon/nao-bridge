"""Sensor catalogue and managed sensor observers."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/sensors")
    async def sensors(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.sensors()

    @app.post("/api/sensors/observers")
    async def create_sensor_observer(request: Request) -> Response:
        query(request, set())
        value = await body(request, "SensorObserverCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /sensors/observers",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.sensor_observers.create(owner, value),
        )
        return created(result, "sensors/observers", 201)

    @app.get("/api/sensors/observers/{observer_id}")
    async def get_sensor_observer(request: Request, observer_id: str) -> dict[str, Any]:
        query(request, set())
        return copy.deepcopy(
            core.sensor_observers.get(observer_id, session(request, False).public["id"]).public
        )

    @app.post("/api/sensors/observers/{observer_id}/stop")
    async def stop_sensor_observer(request: Request, observer_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        item = core.sensor_observers.get(observer_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /sensors/observers/" + observer_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.sensor_observers.stop(item),
        )
        return created(result, "sensors/observers", 202)
