import asyncio
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def keyboard(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "clients" / "python"))
    keys = ("K_UP", "K_DOWN", "K_LEFT", "K_RIGHT", "K_a", "K_d")
    monkeypatch.setitem(
        sys.modules, "pygame", SimpleNamespace(**dict(zip(keys, range(6), strict=True)))
    )
    return SimpleNamespace(**runpy.run_path(str(ROOT / "examples/keyboard/drive.py")))


@pytest.mark.parametrize("release", [True, False])
async def test_step_retries_native_busy_only_while_key_is_down(keyboard, release):
    stop = asyncio.Event()

    def released_or_busy():
        if release:
            stop.set()
        raise keyboard.BridgeError(
            "resource_busy", "Busy", 409, {"reason": "native_locomotion_active"}
        )

    attempts = 0

    async def move(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            released_or_busy()
        return SimpleNamespace(status="succeeded")

    nao = SimpleNamespace(motion=SimpleNamespace(move=move))
    outcome = await keyboard.step(nao, 0, stop)
    assert (outcome, attempts) == (("cancelled", 1) if release else ("succeeded", 2))


async def test_step_does_not_retry_resource_ownership_conflicts(keyboard):
    error = keyboard.BridgeError("resource_busy", "Resource owned", 409)
    move = AsyncMock(side_effect=error)
    nao = SimpleNamespace(motion=SimpleNamespace(move=move))
    with pytest.raises(keyboard.BridgeError):
        await keyboard.step(nao, 0, asyncio.Event())
    move.assert_awaited_once()
