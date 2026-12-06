"""HTTP routes, one module per domain. Each registers its handlers on the app."""

from fastapi import FastAPI

from ..core import Core
from . import (
    assets,
    autonomy,
    behaviors,
    events,
    lights,
    motion,
    operations,
    recordings,
    robot,
    sensors,
    sequences,
    sessions,
    speech,
    system,
    vision,
)

MODULES = (
    system,
    robot,
    sessions,
    operations,
    speech,
    vision,
    assets,
    recordings,
    sensors,
    motion,
    behaviors,
    lights,
    autonomy,
    sequences,
    events,
)


def register_routes(app: FastAPI, core: Core) -> None:
    for module in MODULES:
        module.register(app, core)
