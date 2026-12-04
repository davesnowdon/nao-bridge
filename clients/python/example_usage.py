"""Read discovery and state, wait for speech readiness and say one greeting."""

import argparse
import time

from nao_bridge_client import Nao


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url", nargs="?", default="http://127.0.0.1:3000")
    args = parser.parse_args()
    with Nao(args.url) as nao:
        print(nao.robot.info().model_dump())
        print(nao.robot.state(wait_for_fresh_ms=1000).model_dump())
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if nao.speech.options().support.status == "available":
                break
            time.sleep(1)
        else:
            raise TimeoutError("Speech did not become available within 60 seconds")

        print(nao.speech.say("Hello from NAO Bridge", timeout=10).data.model_dump())


if __name__ == "__main__":
    main()
