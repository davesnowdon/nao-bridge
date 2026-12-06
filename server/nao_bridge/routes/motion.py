"""Joint and posture catalogues, finite motion, setpoints, walking, gestures and motion stop."""

from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/motion/joints")
    async def joints(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.joint_catalog()

    @app.get("/api/motion/postures")
    async def postures(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.posture_catalog()

    @app.post("/api/motion/joint_moves")
    async def move_joints(request: Request) -> Response:
        value = await body(request, "JointMoveCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /motion/joint_moves",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.move_joints(item, value),
        )
        return created(result, "operations", 202)

    async def submit_motion_action(
        request: Request, kind: str, schema: str, route: str
    ) -> Response:
        value = await body(request, schema)
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /motion/" + route,
            request.headers.get("idempotency-key"),
            value,
            lambda: core.motion_action(item, kind, value),
        )
        return created(result, "operations", 202)

    @app.put("/api/motion/joint_setpoints")
    async def joint_setpoint(request: Request) -> Response:
        query(request, set())
        value = await body(request, "JointSetpoint")
        result = core.joint_controls.submit(session(request), value)
        return created(result, "operations", 202)

    @app.put("/api/motion/velocity")
    async def velocity_setpoint(request: Request) -> Response:
        query(request, set())
        value = await body(request, "VelocitySetpoint")
        result = core.velocity_controls.submit(session(request), value)
        return created(result, "operations", 202)

    @app.post("/api/motion/wake")
    async def wake(request: Request) -> Response:
        return await submit_motion_action(request, "wake", "MotionTransitionCreate", "wake")

    @app.post("/api/motion/rest")
    async def rest(request: Request) -> Response:
        return await submit_motion_action(request, "rest", "MotionTransitionCreate", "rest")

    @app.post("/api/motion/stiffness_changes")
    async def stiffness(request: Request) -> Response:
        return await submit_motion_action(
            request, "stiffness", "StiffnessCreate", "stiffness_changes"
        )

    @app.post("/api/motion/posture_changes")
    async def posture(request: Request) -> Response:
        return await submit_motion_action(request, "posture", "PostureCreate", "posture_changes")

    @app.post("/api/motion/moves")
    async def walk(request: Request) -> Response:
        query(request, set())
        return await submit_motion_action(request, "walk", "MoveCreate", "moves")

    @app.get("/api/motion/gestures")
    async def gestures(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.gestures()

    @app.post("/api/motion/gesture_runs")
    async def gesture(request: Request) -> Response:
        query(request, set())
        value = await body(request, "GestureRunCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /motion/gesture_runs",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.gesture(owner, value),
        )
        return created(result, "operations", 202)

    @app.post("/api/motion/trajectory_runs")
    async def trajectory(request: Request) -> Response:
        value = await body(request, "TrajectoryRunCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /motion/trajectory_runs",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.trajectory(item, value),
        )
        return created(result, "operations", 202)

    @app.post("/api/motion/stop")
    async def stop_motion(request: Request) -> Response:
        query(request, set())
        value = await body(request, "MotionStopRequest")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /motion/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.priority_stop(item, scope=value.get("scope", "locomotion")),
            recovery=True,
        )
        return created(result, "operations", 202)
