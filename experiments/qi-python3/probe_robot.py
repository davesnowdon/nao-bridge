"""Supervised check of the Python 3 qi binding against a physical NAO.

It never commands a joint, stiffness, posture or behaviour. It always reads
state and takes one camera frame; speech and microphone capture run only when
asked for. It does not switch Autonomous Life off, so the robot may still move
by itself in response to touch or sound, as it would without this script.

  python probe_robot.py tcp://ROBOT:9559
  python probe_robot.py tcp://ROBOT:9559 --speak --touch \
      --microphone --listen tcp://THIS_COMPUTER_IP:0

Run it from a Python 3.12 environment holding only `qi==3.1.5`, with an operator
beside the robot. Stop the bridge container first so that two clients do not
share the speaker and microphone.

If a step fails part way, a camera or audio subscription named QiProbeCam or
qi_probe_mic_* may be left on the robot. ALVideoDevice.getSubscribers lists
them, and restarting NAOqi clears them.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
import traceback

import qi

RESULTS: list[tuple[str, str, str]] = []
BATTERY = "Device/SubDeviceList/Battery/Charge/Sensor/Value"
SAMPLE_RATE = 16000
FRONT_CHANNEL = 3


def step(name: str, enabled: bool = True):
    def wrap(function):
        if not enabled:
            RESULTS.append((name, "SKIP", "not requested"))
        else:
            try:
                RESULTS.append((name, "PASS", str(function() or "")))
            except AssertionError as error:
                RESULTS.append((name, "FAIL", f"assertion: {error}"))
            except Exception as error:  # noqa: BLE001 - a probe reports everything
                last = traceback.format_exc().strip().splitlines()[-1]
                RESULTS.append((name, "FAIL", f"{type(error).__name__}: {last[:300]}"))
        label, status, detail = RESULTS[-1]
        print(f"{label:<32} {status:<5} {detail}", flush=True)
        return function

    return wrap


def settle(future, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and future.isRunning():
        time.sleep(0.02)
    return not future.isRunning()


def state(future) -> str:
    if future.isRunning():
        return "running"
    if future.isCanceled():
        return "canceled"
    return f"error: {future.error()[:120]}" if future.hasError() else "value"


def silence(safety, future) -> None:
    """Leave no speech playing, whatever happened in the step, Ctrl-C included."""
    if not future.isRunning():
        return
    future.cancel()
    try:
        safety.service("ALTextToSpeech", _async=True).value(2000).stopAll(_async=True).value(3000)
    except Exception as error:  # noqa: BLE001 - report and carry on
        print(f"    cleanup: stopAll failed: {error}", flush=True)


class Microphone:
    """The client-hosted service that ALAudioDevice calls with each audio block."""

    def __init__(self) -> None:
        self.blocks: list[tuple[int, int, int, str]] = []

    def processRemote(self, channels, frames, stamp, raw):  # noqa: N802 - NAOqi's name
        self.blocks.append((channels, frames, len(raw), type(raw).__name__))

    processSoundRemote = processRemote  # noqa: N815


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("url", help="for example tcp://192.168.1.20:9559")
    parser.add_argument(
        "--speak", action="store_true", help="say one short phrase, then cancel a long one"
    )
    parser.add_argument(
        "--touch", action="store_true", help="wait 20 s for the operator to touch the head"
    )
    parser.add_argument("--microphone", action="store_true", help="capture two seconds of audio")
    parser.add_argument(
        "--listen",
        default="",
        help="address the robot can reach this computer on, for --microphone",
    )
    parser.add_argument(
        "--idle", type=float, default=0.0, help="seconds to stay idle before the last call"
    )
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="the target is a desktop broker, which has no battery key",
    )
    args = parser.parse_args()
    if args.microphone and not args.listen:
        parser.error("--microphone needs --listen tcp://THIS_COMPUTER_IP:0")

    print(
        f"client qi {qi.__version__}, python {sys.version.split()[0]}, target {args.url}",
        flush=True,
    )
    session, safety = qi.Session(), qi.Session()
    try:
        return run(args, session, safety)
    finally:
        for item in (session, safety):
            if item.isConnected():
                item.close()


def run(args: argparse.Namespace, session, safety) -> int:
    services: dict = {}

    @step("connect two sessions")
    def _():
        started = time.monotonic()
        session.connect(args.url, _async=True).value(5000)
        safety.connect(args.url, _async=True).value(5000)
        services["memory"] = session.service("ALMemory", _async=True).value(2000)
        return f"{(time.monotonic() - started) * 1000:.0f} ms"

    if "memory" not in services:
        return 1
    memory = services["memory"]

    @step("versions and services")
    def _():
        names = sorted(item["name"] for item in session.services(_async=True).value(2000))
        system = "ALSystem" in names and session.service("ALSystem").systemVersion()
        return (
            f"ALMemory.version={memory.version()}, ALSystem={system or 'absent'}, "
            f"{len(names)} services"
        )

    @step("read joints, postures, battery")
    def _():
        motion = session.service("ALMotion", _async=True).value(2000)
        names = motion.getBodyNames("Body", _async=True).value(1000)
        angles = motion.getAngles("Body", True, _async=True).value(1000)
        postures = session.service("ALRobotPosture").getPostureList(_async=True).value(1000)
        if args.desktop:
            battery = "not read on a desktop broker"
        else:
            battery = f"{memory.getData(BATTERY, _async=True).value(1000):.2f}"
        assert len(names) == len(angles)
        return f"{len(names)} joints, {len(postures)} postures, battery {battery}"

    @step("error from robot is raised")
    def _():
        try:
            memory.getData("QiProbe/NoSuchKey", _async=True).value(1000)
        except RuntimeError as error:
            # A timeout or a lost connection is also a RuntimeError; only the
            # robot's own complaint about the key counts.
            assert "QiProbe/NoSuchKey" in str(error), f"unexpected error: {error}"
            return str(error).strip().splitlines()[-1][:80]
        raise AssertionError("no error raised")

    @step("camera frame")
    def _():
        video = session.service("ALVideoDevice", _async=True).value(2000)
        handle = video.subscribeCamera("QiProbeCam", 0, 1, 11, 5, _async=True).value(3000)
        try:
            frame = video.getImageRemote(handle, _async=True).value(5000)
            assert frame is not None, "getImageRemote returned None"
            width, height, layers, data = frame[0], frame[1], frame[2], frame[6]
            assert len(data) == width * height * layers, (
                f"{len(data)} bytes for {width}x{height}x{layers}"
            )
            varied = len(set(bytes(data[:: max(1, len(data) // 500)])))
            return (
                f"{width}x{height}x{layers}, {len(data)} bytes as {type(data).__name__}, "
                f"{varied} distinct sample values"
            )
        finally:
            video.unsubscribe(handle, _async=True).value(3000)

    @step("touch signal from robot", args.touch)
    def _():
        seen: list = []
        arrived = threading.Event()
        subscriber = memory.subscriber("TouchChanged", _async=True).value(2000)
        link = subscriber.signal.connect(lambda value: (seen.append(value), arrived.set()))
        print("    >>> touch the robot's head within 20 seconds", flush=True)
        try:
            assert arrived.wait(20), "no TouchChanged event in 20 s"
        finally:
            subscriber.signal.disconnect(link)
        return f"first event {seen[0]!r}"[:200]

    @step("speech completes", args.speak)
    def _():
        speech = session.service("ALTextToSpeech", _async=True).value(2000)
        started = time.monotonic()
        future = speech.say("Probe one. Café.", _async=True)
        try:
            assert settle(future, 15) and state(future) == "value", state(future)
        finally:
            silence(safety, future)
        return f"future value after {time.monotonic() - started:.1f} s (operator: was it audible?)"

    @step("speech cancel and stopAll", args.speak)
    def _():
        speech = session.service("ALTextToSpeech", _async=True).value(2000)
        stopper = safety.service("ALTextToSpeech", _async=True).value(2000)
        future = speech.say(
            "This long sentence should be cut short well before it reaches its end. " * 3,
            _async=True,
        )
        try:
            time.sleep(1.5)
            midway = state(future)
            started = time.monotonic()
            future.cancel()
            cancelled_alone = settle(future, 1.0)
            after_cancel = state(future)
            stop = stopper.stopAll(_async=True)
            settle(future, 5)
            settle(stop, 5)
        finally:
            silence(safety, future)
        detail = (
            f"{midway} at 1.5 s; after cancel() alone for 1 s: {after_cancel} "
            f"(ended={cancelled_alone}); "
            f"after stopAll: say {state(future)}, stopAll {state(stop)}, "
            f"{(time.monotonic() - started) * 1000:.0f} ms (operator: did speech stop early?)"
        )
        assert midway == "running", f"speech had already ended before the cancel: {detail}"
        assert state(future) != "running", f"speech future still running: {detail}"
        return detail

    @step("microphone callback from robot", args.microphone)
    def _():
        # A session of its own, so the listening socket closes with this step.
        hosting = qi.Session()
        receiver = Microphone()
        name = f"qi_probe_mic_{int(time.time())}"
        audio = service_id = None
        try:
            hosting.connect(args.url, _async=True).value(5000)
            hosting.listen(args.listen, _async=True).value(3000)
            audio = hosting.service("ALAudioDevice", _async=True).value(2000)
            service_id = hosting.registerService(name, receiver, _async=True).value(3000)
            audio.setClientPreferences(name, SAMPLE_RATE, FRONT_CHANNEL, 0, _async=True).value(3000)
            audio.subscribe(name, _async=True).value(5000)
            time.sleep(2.0)
        finally:
            # Always ask the robot to stop calling before the service goes away,
            # including when subscribe timed out here but succeeded there.
            for label, call in (
                ("unsubscribe", lambda: audio.unsubscribe(name, _async=True).value(5000)),
                (
                    "unregister",
                    lambda: hosting.unregisterService(service_id, _async=True).value(3000),
                ),
            ):
                if audio is None or (label == "unregister" and service_id is None):
                    continue
                try:
                    call()
                except Exception as error:  # noqa: BLE001 - keep cleaning up
                    print(f"    cleanup: {label} failed: {error}", flush=True)
            if hosting.isConnected():
                hosting.close()
        assert receiver.blocks, "the robot never called processRemote"
        frames = sum(block[1] for block in receiver.blocks)
        return f"{len(receiver.blocks)} blocks, {frames} frames in 2 s, first {receiver.blocks[0]}"

    @step("idle then call", args.idle > 0)
    def _():
        time.sleep(args.idle)
        assert session.isConnected(), "session dropped while idle"
        version = memory.version(_async=True).value(2000)
        return f"still connected after {args.idle:.0f} s, version {version}"

    @step("close and reconnect")
    def _():
        session.close()
        safety.close()
        fresh = qi.Session()
        try:
            fresh.connect(args.url, _async=True).value(5000)
            version = fresh.service("ALMemory", _async=True).value(2000).version()
        finally:
            if fresh.isConnected():
                fresh.close()
        return f"new session read version {version}"

    return 1 if any(status == "FAIL" for _, status, _ in RESULTS) else 0


if __name__ == "__main__":
    raise SystemExit(main())
