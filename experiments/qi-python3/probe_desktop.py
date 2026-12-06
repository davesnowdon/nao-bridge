# -*- coding: utf-8 -*-
"""Exercise the qi calls the NAO Bridge agent relies on against a desktop broker.

DESKTOP ONLY. It turns the simulated head 1.5 rad and starts a one-metre walk, so
it refuses any address that is not loopback. Use probe_robot.py for a real robot.

Runs unchanged under Python 2 (qi 1.6.7) and Python 3 (qi 3.1.5), so it keeps
Python 2 syntax and must not be reformatted for Python 3 only: the u"" prefixes
matter under Python 2.

  python probe_desktop.py tcp://127.0.0.1:PORT [listen-url] [idle-seconds]
"""
from __future__ import print_function

import json
import sys
import threading
import time
import traceback

import qi

try:
    from urllib.parse import urlsplit
except ImportError:  # Python 2
    from urlparse import urlsplit

URL = sys.argv[1]
LISTEN = sys.argv[2] if len(sys.argv) > 2 else "tcp://127.0.0.1:0"
BATTERY = "Device/SubDeviceList/Battery/Charge/Sensor/Value"


def loopback(url):
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "tcp" and parts.hostname in ("127.0.0.1", "localhost")
            and parts.username is None and port is not None and parts.path in ("", "/"))


if not loopback(URL):
    # This probe turns the head 1.5 rad and starts a one-metre walk. It is for a
    # desktop broker with a simulated body only, never a physical robot.
    sys.exit("refusing to run against %s: desktop loopback brokers only" % URL)
RESULTS = []
TEXT = type(u"")


def record(step, status, detail):
    RESULTS.append({"step": step, "status": status, "detail": detail})
    print("%-34s %-5s %s" % (step, status, detail))
    sys.stdout.flush()


def step(name):
    def wrap(function):
        try:
            detail = function()
            record(name, "PASS", detail if detail is not None else "")
        except AssertionError as error:
            record(name, "FAIL", "assertion: %s" % (error,))
        except Exception as error:  # noqa: BLE001 - a probe reports everything
            last = traceback.format_exc().strip().splitlines()[-1]
            record(name, "FAIL", "%s: %s" % (type(error).__name__, last[:300]))
        return function
    return wrap


def settle(future, seconds):
    """Poll a qi future without relying on version-specific wait signatures."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not future.isRunning():
            return True
        time.sleep(0.02)
    return not future.isRunning()


def state(future):
    if future.isRunning():
        return "running"
    if future.isCanceled():
        return "canceled"
    if future.hasError():
        return "error: %s" % (future.error()[:120],)
    return "value"


session = qi.Session()
safety = qi.Session()


@step("connect two sessions")
def _():
    started = time.time()
    session.connect(URL, _async=True).value(3000)
    safety.connect(URL, _async=True).value(3000)
    assert session.isConnected() and safety.isConnected()
    return "%.0f ms, client qi %s" % ((time.time() - started) * 1000, getattr(qi, "__version__", "?"))


if not session.isConnected():
    print(json.dumps(RESULTS))
    sys.exit(1)

memory = session.service("ALMemory", _async=True).value(1000)
try:
    memory.getData(BATTERY, _async=True).value(1000)
except RuntimeError as error:
    if BATTERY not in str(error):
        sys.exit("could not tell whether %s is a simulator: %s" % (URL, error))
else:
    # A loopback address can still be a tunnel to a robot. Only a real robot has
    # a battery, so its presence means stop before any motion call.
    sys.exit("refusing to run: %s reports a battery, so it is a physical robot" % URL)
motion = session.service("ALMotion", _async=True).value(1000)
safety_motion = safety.service("ALMotion", _async=True).value(1000)


@step("version and service list")
def _():
    names = [item["name"] for item in session.services(_async=True).value(1000)]
    return "ALMemory.version=%s, %d services" % (memory.version(_async=True).value(500), len(names))


@step("typed values round trip")
def _():
    samples = {
        "int": 42,
        "float": 1.5,
        "bool": True,
        "text": u"héllo ✓ 日本",
        "list": [1, 2.5, u"x", [3, [4]]],
    }
    for name, value in samples.items():
        key = "QiProbe/Value/" + name
        memory.insertData(key, value, _async=True).value(500)
        back = memory.getData(key, _async=True).value(500)
        if isinstance(value, TEXT) and not isinstance(back, TEXT):
            back = back.decode("utf-8")
        assert back == value, "%s: sent %r got %r" % (name, value, back)
    return "int, float, bool, non-ASCII text, nested list"


@step("non-UTF-8 string round trip")
def _():
    blob = bytes(bytearray((index * 7) % 256 for index in range(300000)))
    memory.insertData("QiProbe/Blob", blob, _async=True).value(2000)
    back = memory.getData("QiProbe/Blob", _async=True).value(2000)
    if isinstance(back, TEXT):
        raise AssertionError("a non-UTF-8 string came back as text of length %d, starting %r" % (len(back), back[:12]))
    assert bytes(back) == blob, "payload differs: sent %d got %d bytes" % (len(blob), len(back))
    return "%d bytes intact, returned as %s" % (len(blob), type(back).__name__)


@step("error from robot is raised")
def _():
    try:
        memory.getData("QiProbe/NoSuchKey", _async=True).value(500)
    except RuntimeError as error:
        # A timeout or a lost connection is also a RuntimeError.
        assert "QiProbe/NoSuchKey" in str(error), "unexpected error: %s" % (error,)
        return "RuntimeError: %s" % (" ".join(str(error).split())[:80],)
    raise AssertionError("no error raised")


@step("plain motion and posture reads")
def _():
    names = motion.getBodyNames("Body", _async=True).value(500)
    angles = motion.getAngles("Body", True, _async=True).value(500)
    limits = motion.getLimits("HeadYaw", _async=True).value(500)
    postures = session.service("ALRobotPosture").getPostureList(_async=True).value(500)
    assert len(names) == len(angles) and limits
    return "%d joints, %d postures, HeadYaw limits %s" % (len(names), len(postures), [round(v, 3) for v in limits[0][:2]])


@step("async motion runs to completion")
def _():
    motion.setStiffnesses("Head", 1.0, _async=True).value(500)
    future = motion.angleInterpolation("HeadYaw", 0.4, 1.0, True, _async=True)
    assert future.isRunning(), "finished immediately: %s" % state(future)
    assert settle(future, 4), "still running after 4 s"
    angle = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    assert state(future) == "value" and abs(angle - 0.4) < 0.05, "%s angle %.3f" % (state(future), angle)
    return "future value, HeadYaw command %.3f" % angle


@step("cancel an in-flight motion future")
def _():
    motion.angleInterpolation("HeadYaw", 0.0, 0.5, True, _async=True).value(3000)
    future = motion.angleInterpolation("HeadYaw", 1.5, 6.0, True, _async=True)
    time.sleep(1.0)
    before = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    future.cancel()
    finished = settle(future, 2)
    after_cancel = state(future)
    first = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    time.sleep(1.0)
    second = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    moving = abs(second - first) > 0.01
    detail = "future %s within 2 s=%s; angle %.3f at cancel, %.3f then %.3f, still moving=%s" % (
        after_cancel, finished, before, first, second, moving)
    if moving or not finished:
        safety_motion.killAll(_async=True).value(1000)
    assert finished and not moving, detail
    return detail


@step("kill motion from the safety session")
def _():
    motion.angleInterpolation("HeadYaw", 0.0, 0.5, True, _async=True).value(3000)
    future = motion.angleInterpolation("HeadYaw", -1.5, 6.0, True, _async=True)
    time.sleep(1.0)
    started = time.time()
    safety_motion.killTasksUsingResources(["HeadYaw"], _async=True).value(1000)
    finished = settle(future, 2)
    took = (time.time() - started) * 1000
    first = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    time.sleep(0.7)
    second = motion.getAngles("HeadYaw", False, _async=True).value(500)[0]
    assert finished and abs(second - first) < 0.01, "future %s, angles %.3f %.3f" % (state(future), first, second)
    return "original future ended as %s in %.0f ms, head stopped at %.3f" % (state(future), took, second)


@step("walk then stopMove")
def _():
    safety_motion.setStiffnesses("Body", 1.0, _async=True).value(1000)
    future = motion.moveTo(1.0, 0.0, 0.0, _async=True)
    deadline = time.time() + 5
    active = False
    while time.time() < deadline and not active:
        active = safety_motion.moveIsActive(_async=True).value(500)
        time.sleep(0.05)
    started = time.time()
    # Stop even when the walk was never seen to start: it may start late.
    safety_motion.stopMove(_async=True).value(3000)
    assert active, "move never became active, future %s" % state(future)
    while time.time() < started + 5 and safety_motion.moveIsActive(_async=True).value(500):
        time.sleep(0.05)
    inactive = not safety_motion.moveIsActive(_async=True).value(500)
    took = (time.time() - started) * 1000
    settle(future, 3)
    assert inactive, "move still active"
    return "inactive %.0f ms after stopMove, moveTo future %s" % (took, state(future))


@step("speech future and stopAll")
def _():
    speech = session.service("ALTextToSpeech", _async=True).value(1000)
    safety_speech = safety.service("ALTextToSpeech", _async=True).value(1000)
    text = u"This is a deliberately long sentence for the cancellation probe. " * 4
    started = time.time()
    future = speech.say(text, _async=True)
    time.sleep(0.5)
    midway = state(future)
    future.cancel()
    stop = safety_speech.stopAll(_async=True)
    settle(future, 3)
    settle(stop, 3)
    return "say %s at 0.5 s, then %s after cancel; stopAll %s; %.0f ms total" % (
        midway, state(future), state(stop), (time.time() - started) * 1000)


@step("signal from robot to client")
def _():
    seen = []
    arrived = threading.Event()

    def receive(value):
        seen.append(value)
        if len(seen) >= 3:
            arrived.set()

    subscriber = memory.subscriber("QiProbe/Event", _async=True).value(1000)
    link = subscriber.signal.connect(receive)
    for index in range(3):
        safety.service("ALMemory").raiseEvent("QiProbe/Event", [index, u"événement"], _async=True).value(500)
    arrived.wait(3)
    subscriber.signal.disconnect(link)
    safety.service("ALMemory").raiseEvent("QiProbe/Event", [99, u"late"], _async=True).value(500)
    time.sleep(0.3)
    assert [item[0] for item in seen] == [0, 1, 2], "received %r" % (seen,)
    return "3 events in order, none after disconnect"


ARRIVED = threading.Event()


def typed(function):
    """Declare the raw parameter as the robot's audio service does, where the binding allows."""
    try:
        return qi.bind(qi.Void, [qi.Int32, qi.Int32, qi.Dynamic, qi.Buffer])(function)
    except Exception:  # noqa: BLE001
        return function


class Receiver(object):
    def __init__(self):
        self.calls = []
        self.audio = []

    def __deepcopy__(self, memo):
        # qi 1.6.7 copies arguments of an async registerService call; the agent does the same.
        return self

    def onEvent(self, key, value, message):
        self.calls.append((key, value, message))
        ARRIVED.set()

    @typed
    def processRemote(self, channels, frames, stamp, raw):
        self.audio.append((channels, frames, stamp, len(raw), type(raw).__name__))
        ARRIVED.set()


@step("client-hosted service called by peer")
def _():
    session.listen(LISTEN, _async=True).value(2000)
    receiver = Receiver()
    name = "QiProbeReceiver%d" % (int(time.time() * 1000) % 100000)
    service_id = session.registerService(name, receiver, _async=True).value(2000)
    try:
        proxy = safety.service(name, _async=True).value(2000)
        raw = bytearray(bytearray(range(256)) * 16)
        proxy.processRemote(1, 2048, [12, 34], raw, _async=True).value(2000)
        assert receiver.audio == [(1, 2048, [12, 34], 4096, receiver.audio[0][4])], repr(receiver.audio)
        return "registered as #%s, second session delivered 4096 raw bytes as %s" % (service_id, receiver.audio[0][4])
    finally:
        session.unregisterService(service_id, _async=True).value(2000)


@step("robot calls client-hosted module")
def _():
    receiver = Receiver()
    name = "QiProbeModule%d" % (int(time.time() * 1000) % 100000)
    service_id = session.registerService(name, receiver, _async=True).value(2000)
    try:
        ARRIVED.clear()
        memory.subscribeToEvent("QiProbe/Legacy", name, "onEvent", _async=True).value(2000)
        safety.service("ALMemory").raiseEvent("QiProbe/Legacy", 7, _async=True).value(500)
        ARRIVED.wait(3)
        try:
            memory.unsubscribeToEvent("QiProbe/Legacy", name, _async=True).value(2000)
        except Exception:  # noqa: BLE001
            pass
        assert receiver.calls, "broker never called the client module"
        return "broker invoked onEvent%r" % (receiver.calls[0][:2],)
    finally:
        session.unregisterService(service_id, _async=True).value(2000)


@step("camera frame")
def _():
    video = session.service("ALVideoDevice", _async=True).value(1000)
    handle = video.subscribeCamera("QiProbeCam", 0, 1, 11, 5, _async=True).value(2000)
    try:
        frame = video.getImageRemote(handle, _async=True).value(3000)
        if frame is None:
            raise AssertionError("getImageRemote returned None (no camera in this broker)")
        width, height, layers = frame[0], frame[1], frame[2]
        data = frame[6]
        assert len(data) == width * height * layers, "payload %d for %dx%dx%d" % (len(data), width, height, layers)
        return "%dx%dx%d, %d bytes as %s" % (width, height, layers, len(data), type(data).__name__)
    finally:
        video.unsubscribe(handle, _async=True).value(2000)


@step("burst of 2000 calls on 8 threads")
def _():
    errors = []

    def worker():
        try:
            for _ in range(250):
                memory.getData("QiProbe/Value/int", _async=True).value(2000)
        except Exception as error:  # noqa: BLE001
            errors.append(repr(error))

    started = time.time()
    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors[:2]
    return "%.0f calls per second" % (2000 / (time.time() - started))


IDLE = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
if IDLE:
    @step("idle then call")
    def _():
        time.sleep(IDLE)
        assert session.isConnected()
        return "connected and answered %s after %.0f s idle" % (memory.version(_async=True).value(1000), IDLE)


@step("close sessions")
def _():
    session.close()
    safety.close()
    assert not session.isConnected()
    fresh = qi.Session()
    fresh.connect(URL, _async=True).value(3000)
    version = fresh.service("ALMemory").version()
    fresh.close()
    return "closed, then a new session connected and read version %s" % version


print("JSON " + json.dumps(RESULTS))
sys.exit(1 if any(item["status"] == "FAIL" for item in RESULTS) else 0)
