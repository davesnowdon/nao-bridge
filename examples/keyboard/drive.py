"""Drive a standing NAO with bounded moves using the public Python SDK."""

import argparse
import asyncio
import math
import sys

import pygame
from nao_bridge_client import AsyncNao, BridgeError, OperationCancelled

MOVES = {
    pygame.K_UP: {"x": 0.10},
    pygame.K_DOWN: {"x": -0.10},
    pygame.K_LEFT: {"yaw": math.radians(10)},
    pygame.K_RIGHT: {"yaw": math.radians(-10)},
    pygame.K_a: {"y": 0.05},
    pygame.K_d: {"y": -0.05},
}


async def step(nao: AsyncNao, key: int, stop: asyncio.Event) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.75
    while not stop.is_set():
        try:
            op = await nao.motion.move(**MOVES[key], wait=False)
            break
        except BridgeError as error:
            if (
                error.status != 409
                or error.code != "resource_busy"
                or error.details.get("reason") != "native_locomotion_active"
            ):
                raise
            remaining = deadline - loop.time()
            if remaining <= 0:
                return "busy"
            try:
                await asyncio.wait_for(stop.wait(), min(0.05, remaining))
            except TimeoutError:
                if loop.time() >= deadline:
                    return "busy"
    else:
        return "cancelled"
    # A release can arrive before the server returns the operation ID.
    while op.status in {"accepted", "running", "cancelling"}:
        try:
            await asyncio.wait_for(stop.wait(), 0.15)
        except TimeoutError:
            await op.refresh()
            continue
        try:
            await op.cancel(timeout=10)
        except OperationCancelled:
            return "cancelled"
        break
    if op.status == "cancelled":
        return op.status
    if op.status != "succeeded":
        raise RuntimeError(f"Move {op.id} ended with {op.status}: {op.data.error}")
    return op.status


async def drive(nao: AsyncNao) -> None:
    feature = (await nao.robot.capabilities()).features.get("motion.moves")
    if feature is None or feature.status != "available":
        raise RuntimeError("Finite walking is unavailable on this bridge.")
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
                    and event.key in MOVES
                    and focused
                    and held is None
                    and (active is None or stop.is_set())
                ):
                    held = event.key
            if active is not None and active.done():
                outcome = active.result()
                active = None
                if outcome in {"cancelled", "busy"} and not stop.is_set():
                    held = None
                message = f"Last step {outcome}"
            if held is not None and active is None and not closing:
                stop = asyncio.Event()
                active = asyncio.create_task(step(nao, held, stop))
                message = f"Driving ({pygame.key.name(held)})"
            screen.fill("#17212b")
            for i, line in enumerate(
                (
                    "Hold Up / Down to walk or Left / Right to turn.",
                    "Hold A / D to step sideways.",
                    "Release or Space to stop. Esc to quit.",
                    "Stopping current step..." if active and stop.is_set() else message,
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
