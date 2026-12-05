"""Drive a standing NAO with leased velocity control using the public Python SDK."""

import argparse
import asyncio
import sys
from contextlib import suppress

import pygame
from nao_bridge_client import AsyncNao, BridgeError

VELOCITIES = {
    pygame.K_UP: {"x": 0.04},
    pygame.K_DOWN: {"x": -0.04},
    pygame.K_LEFT: {"yaw": 0.2},
    pygame.K_RIGHT: {"yaw": -0.2},
    pygame.K_a: {"y": 0.03},
    pygame.K_d: {"y": -0.03},
}


async def drive_while_held(nao: AsyncNao, key: int, stop: asyncio.Event) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.75
    while not stop.is_set():
        started = False
        try:
            async with nao.motion.velocity(**VELOCITIES[key], ttl=0.75) as control:
                started = True
                while not control.closed and not stop.is_set():
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), 0.05)
            return "Stopped"
        except BridgeError as error:
            # Only retry a rejected start while the first idle sample is on its way.
            if (
                started
                or error.status != 409
                or error.code != "resource_busy"
                or error.details.get("reason") != "native_locomotion_active"
            ):
                raise
            remaining = deadline - loop.time()
            if remaining <= 0:
                return "Locomotion busy. Release and press again."
            try:
                await asyncio.wait_for(stop.wait(), min(0.05, remaining))
            except TimeoutError:
                if loop.time() >= deadline:
                    return "Locomotion busy. Release and press again."
    return "Stopped"


async def drive(nao: AsyncNao) -> None:
    feature = (await nao.robot.capabilities()).features.get("motion.velocity")
    if feature is None or feature.status != "available":
        raise RuntimeError("Velocity control is unavailable on this bridge.")
    if not await nao.motion.is_standing():
        raise RuntimeError("Prepare NAO in a standing posture before driving.")
    screen = pygame.display.set_mode((630, 180))
    pygame.display.set_caption("NAO Bridge keyboard drive")
    font = pygame.font.Font(None, 28)
    pygame.key.set_repeat()
    held = None
    active = None
    stop = asyncio.Event()
    focused = True
    closing = False
    message = "Ready"
    try:
        while not closing:
            for event in pygame.event.get():
                if event.type == pygame.WINDOWFOCUSGAINED:
                    focused = True
                elif event.type == pygame.WINDOWFOCUSLOST:
                    focused = False
                    held = None
                    stop.set()
                elif event.type == pygame.QUIT or (
                    event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE
                ):
                    closing = True
                    held = None
                    stop.set()
                elif (event.type == pygame.KEYUP and event.key == held) or (
                    event.type == pygame.KEYDOWN and event.key == pygame.K_SPACE
                ):
                    held = None
                    stop.set()
                elif (
                    event.type == pygame.KEYDOWN
                    and event.key in VELOCITIES
                    and focused
                    and held is None
                    and (active is None or stop.is_set())
                ):
                    held = event.key
            if active is not None and active.done():
                message = active.result()
                active = None
                if not stop.is_set():
                    held = None
            if held is not None and active is None and not closing:
                stop = asyncio.Event()
                active = asyncio.create_task(drive_while_held(nao, held, stop))
                message = f"Driving ({pygame.key.name(held)})"
            screen.fill("#17212b")
            for i, line in enumerate(
                (
                    "Hold Up / Down to walk or Left / Right to turn.",
                    "Hold A / D to step sideways.",
                    "Release or Space to stop. Esc to quit.",
                    "Stopping..." if active and stop.is_set() else message,
                )
            ):
                screen.blit(font.render(line, True, "#f5f5f5"), (16, 14 + i * 39))
            pygame.display.flip()
            await asyncio.sleep(0.02)
    finally:
        if active is not None:
            stop.set()
            await active


async def run(bridge: str) -> None:
    async with AsyncNao(bridge, name="keyboard-drive") as nao:
        pygame.display.init()
        pygame.font.init()
        try:
            await drive(nao)
        finally:
            pygame.quit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", default="http://127.0.0.1:3000")
    try:
        asyncio.run(run(parser.parse_args().bridge))
    except (BridgeError, TimeoutError, RuntimeError, pygame.error) as error:
        sys.exit(f"Drive ended: {error}")
    except KeyboardInterrupt:
        sys.exit(130)
