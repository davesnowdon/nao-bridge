"""Request helpers shared by the route modules."""

from typing import Any

from fastapi import Request
from starlette.responses import JSONResponse

from ..config import Settings
from ..contract import parse_json, validate
from ..core import Core, Session
from ..errors import BridgeError


async def body(request: Request, name: str | None) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise BridgeError("invalid_request", "Content-Type must be application/json")
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > settings.max_request_bytes:
            raise BridgeError("payload_too_large", "Request body exceeds advertised limit", 413)
        raw.extend(part)
    value = parse_json(bytes(raw))
    if name is not None:
        validate(name, value)
    return value


def query(request: Request, allowed: set[str]) -> None:
    if set(request.query_params) - allowed:
        raise BridgeError("invalid_request", "Unknown query parameter")
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise BridgeError("invalid_request", "Duplicate query parameter")


def bounded_int(request: Request, name: str, default: int, maximum: int, minimum: int = 0) -> int:
    value = request.query_params.get(name, str(default))
    if not value.isascii() or not value.isdigit():
        raise BridgeError("invalid_request", "Expected integer " + name)
    parsed = int(value)
    if not minimum <= parsed <= maximum:
        raise BridgeError("invalid_request", "Out of range: " + name)
    return parsed


def session(request: Request, active: bool = True) -> Session:
    core: Core = request.app.state.core
    return core.session(request.headers.get("x-session-id"), active)


def created(value: dict[str, Any], path: str, status: int) -> JSONResponse:
    return JSONResponse(
        value, status_code=status, headers={"Location": f"/api/{path}/{value['id']}"}
    )
