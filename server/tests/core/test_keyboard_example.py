import asyncio
import runpy
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def keyboard(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "clients" / "python"))
    names = (
        "K_UP",
        "K_DOWN",
        "K_LEFT",
        "K_RIGHT",
        "K_a",
        "K_d",
        "K_SPACE",
        "K_ESCAPE",
        "KEYDOWN",
        "KEYUP",
        "QUIT",
        "WINDOWFOCUSGAINED",
        "WINDOWFOCUSLOST",
    )
    pygame = Mock(**{name: i for i, name in enumerate(names)})
    monkeypatch.setitem(sys.modules, "pygame", pygame)
    return SimpleNamespace(**runpy.run_path(str(ROOT / "examples/keyboard/drive.py")))


@pytest.mark.parametrize("release", [True, False])
async def test_retries_native_busy_only_while_key_is_down(keyboard, release):
    stop = asyncio.Event()
    attempts = 0

    @asynccontextmanager
    async def velocity(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if release:
                stop.set()
            raise keyboard.BridgeError(
                "resource_busy", "Busy", 409, {"reason": "native_locomotion_active"}
            )
        stop.set()
        yield SimpleNamespace(closed=False)

    nao = SimpleNamespace(motion=SimpleNamespace(velocity=velocity))
    assert await keyboard.drive_while_held(nao, keyboard.pygame.K_UP, stop) == "Stopped"
    assert attempts == (1 if release else 2)


async def test_does_not_retry_resource_ownership_conflicts(keyboard):
    error = keyboard.BridgeError("resource_busy", "Resource owned", 409)
    velocity = Mock(side_effect=error)
    nao = SimpleNamespace(motion=SimpleNamespace(velocity=velocity))
    with pytest.raises(keyboard.BridgeError):
        await keyboard.drive_while_held(nao, keyboard.pygame.K_UP, asyncio.Event())
    velocity.assert_called_once()


@pytest.mark.parametrize("stop_event", ["release", "space", "blur", "quit"])
async def test_one_keydown_renews_one_velocity_until_stop(keyboard, socket_rig, stop_event):
    pg = keyboard.pygame
    async with socket_rig() as (url, core, backend), keyboard.AsyncNao(url) as nao:
        events = [SimpleNamespace(type=pg.KEYDOWN, key=pg.K_UP)]

        def poll():
            pending = list(events)
            events.clear()
            return pending

        pg.event.get.side_effect = poll
        driving = asyncio.create_task(keyboard.drive(nao))
        try:
            async with asyncio.timeout(5):
                while len(backend.calls) < 5:
                    if driving.done():
                        await driving
                        pytest.fail("Keyboard drive closed during hold")
                    await asyncio.sleep(0.02)
                assert {call["action"] for call in backend.calls} == {"velocity_setpoint"}
                assert len({call["id"] for call in backend.calls}) == 1
                assert backend.calls[-1]["payload"]["sequence"] >= 4
                assert backend.motion_state["locomotion_active"]
                events.append(
                    {
                        "release": SimpleNamespace(type=pg.KEYUP, key=pg.K_UP),
                        "space": SimpleNamespace(type=pg.KEYDOWN, key=pg.K_SPACE),
                        "blur": SimpleNamespace(type=pg.WINDOWFOCUSLOST),
                        "quit": SimpleNamespace(type=pg.QUIT),
                    }[stop_event]
                )
                while backend.motion_state["locomotion_active"] or core.resources:
                    await asyncio.sleep(0.02)
                operation = core.operations[backend.calls[0]["id"]].public
                assert (
                    operation["status"] == "cancelled" and operation["result"]["stop"]["confirmed"]
                )
        finally:
            events.append(SimpleNamespace(type=pg.QUIT))
            await asyncio.wait_for(driving, 4)
