"""Hold one idle qi session, then report what the client sees when the broker dies.

  python idle_and_loss.py tcp://127.0.0.1:9614 300

After the idle period it checks that a call and a signal still work, prints
WAITING_FOR_BROKER_LOSS and waits up to ten minutes for the operator to stop the
broker. It makes no motion or speech call, so it is safe against a robot, where
"stopping the broker" means unplugging the network cable.
"""

from __future__ import annotations

import sys
import threading
import time

import qi

LOSS_WAIT_SECONDS = 600


def main() -> int:
    url, idle = sys.argv[1], float(sys.argv[2])
    session = qi.Session()
    session.connect(url, _async=True).value(5000)
    memory = session.service("ALMemory", _async=True).value(2000)
    seen: list = []
    subscriber = memory.subscriber("QiProbe/Idle", _async=True).value(2000)
    subscriber.signal.connect(seen.append)
    dropped = threading.Event()
    session.disconnected.connect(lambda *_: dropped.set())

    time.sleep(idle)
    dropped_while_idle = dropped.is_set()
    try:
        memory.raiseEvent("QiProbe/Idle", 1, _async=True).value(2000)
        time.sleep(0.5)
        version = memory.version(_async=True).value(2000)
    except RuntimeError as error:
        version = f"call failed: {error}"
    print(
        f"{url} after {idle:.0f} s idle: connected={session.isConnected()} "
        f"version={version} signal_delivered={seen == [1]} "
        f"disconnected_fired={dropped_while_idle}",
        flush=True,
    )
    if dropped_while_idle or seen != [1] or not session.isConnected():
        return 1

    print("WAITING_FOR_BROKER_LOSS", flush=True)
    if not dropped.wait(LOSS_WAIT_SECONDS):
        print(f"{url} broker loss: no disconnected signal in {LOSS_WAIT_SECONDS} s", flush=True)
        return 1
    time.sleep(0.5)
    try:
        memory.version(_async=True).value(1000)
        after = "a call still answered"
    except Exception as error:  # noqa: BLE001 - a probe reports everything
        after = f"a call raised {type(error).__name__}: {str(error)[:100]}"
    print(
        f"{url} broker loss: disconnected signal fired, "
        f"isConnected={session.isConnected()}, {after}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
