"""Check cancellation of an operator-selected installed behaviour on NAO."""

import argparse
import sys
import time

from nao_bridge_client import BridgeError, Nao, OperationCancelled


def check(url: str, name: str) -> None:
    with Nao(url, name="behavior-stop-check") as nao:
        robot = nao.robot.info()
        support = nao.behaviors.list(limit=1).support
        if support.status != "available":
            raise RuntimeError(f"Behaviour runs unavailable: {support.reason}")
        answer = input(
            f"Ready to run and interrupt {name!r} on {robot.name or robot.robot_id}? [y/N] "
        )
        if answer.strip().lower() not in {"y", "yes"}:
            raise RuntimeError("Check stopped before dispatch")
        op = nao.behaviors.run(name, wait=False)
        print("Operation", op.id, flush=True)
        deadline = time.monotonic() + 10
        while name not in (nao.behaviors.list(limit=1).running or []):
            op.refresh()
            if op.status in {"succeeded", "failed", "cancelled", "unknown"}:
                op.wait()
                raise RuntimeError("Behaviour ended before cancellation could be tested")
            if time.monotonic() >= deadline:
                op.cancel(wait=False)
                raise RuntimeError("Running state was not observed. Requested cancellation.")
            time.sleep(0.1)
        input("Press Enter while you can observe the behaviour running. ")
        try:
            op.cancel(timeout=10)
        except OperationCancelled as error:
            result = error.operation.result or {}
            if not result.get("stop_confirmed") or result.get("name") != name:
                raise RuntimeError("Cancellation did not confirm the named native stop") from error
        else:
            raise RuntimeError("Behaviour finished before cancellation")
        if input(
            "Did the behaviour and its physical effects stop early? [y/N] "
        ).strip().lower() not in {"y", "yes"}:
            raise RuntimeError("Physical stop was not confirmed")
    print("Behaviour cancellation check passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="An installed behaviour with a visible, interruptible action")
    parser.add_argument("--bridge", default="http://127.0.0.1:3000")
    args = parser.parse_args()
    try:
        check(args.bridge, args.name)
    except (BridgeError, RuntimeError, TimeoutError, EOFError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(130)
