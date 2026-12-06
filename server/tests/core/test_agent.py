import asyncio
import importlib.util
import json
import queue
import socket
import sys
import threading
import types
from pathlib import Path
from textwrap import dedent

import pytest
from nao_bridge.config import Settings
from nao_bridge.ipc import AgentBackend

AGENT = Path(__file__).resolve().parents[2] / "agent"


async def test_native_discovery_supports_full_sized_robot_catalog(tmp_path):
    discovery = {
        "connection": "connected",
        "locomotion": {"available": True},
        "sensor_catalog": [
            {"id": f"sensor.{index}", "source": "ALMemory", "description": "x" * 290}
            for index in range(60)
        ],
    }
    assert 16 * 1024 < len(json.dumps(discovery)) < 64 * 1024
    bootstrap = tmp_path / "agent_bootstrap.py"
    bootstrap.write_text(
        dedent(f"""\
            import sys
            import threading
            import types

            sys.path.insert(0, {str(AGENT)!r})
            sys.modules['qi'] = types.ModuleType('qi')
            import agent

            agent.FixtureDriver = lambda *args: types.SimpleNamespace()
            fixture = agent.Agent()
            fixture.description = {discovery!r}
            for lane in ('priority', 'command', 'controls', 'events'):
                agent.background(fixture.serve, lane)
            threading.Event().wait()
            """)
    )
    backend = AgentBackend(
        Settings(backend="native-fixture", agent_python=sys.executable, agent_script=bootstrap)
    )
    received = asyncio.get_running_loop().create_future()

    async def sink(kind, data):
        if kind == "connection" and data["connection"] == "connected" and not received.done():
            received.set_result(data)

    await backend.start(sink)
    try:
        actual = await asyncio.wait_for(received, 3)
        assert actual == {**discovery, "agent_instance_id": backend.instance}
    finally:
        await backend.close()


@pytest.fixture
def agent_module(monkeypatch):
    monkeypatch.syspath_prepend(str(AGENT))
    monkeypatch.setitem(sys.modules, "qi", types.ModuleType("qi"))
    spec = importlib.util.spec_from_file_location("agent_under_test", AGENT / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("native", None)
    sys.modules.pop("wire", None)
    sys.modules.pop("motion", None)
    sys.modules.pop("locomotion", None)
    sys.modules.pop("autonomy", None)
    sys.modules.pop("controls", None)
    sys.modules.pop("sampling", None)
    sys.modules.pop("observations", None)
    sys.modules.pop("recognition", None)
    sys.modules.pop("sonar", None)


class DrainQueue:
    def __init__(self, item):
        self.item = item

    def get(self, timeout=None):
        if self.item is None:
            raise StopIteration
        item, self.item = self.item, None
        return item


def bare_agent(module):
    agent = module.Agent.__new__(module.Agent)
    agent.instance = "agent"
    agent.api = "api"
    agent.epoch = 1
    agent.heartbeat = module.monotonic()
    agent.revoked = {}
    agent.lock = threading.RLock()
    agent.records = {}
    agent.camera_work = queue.Queue(1)
    agent.priority = queue.Queue(8)
    agent.emergency_stop = threading.Event()
    agent.driver = types.SimpleNamespace(
        connected=lambda: True,
        speak=lambda payload: pytest.fail("Cancelled queued work reached native dispatch"),
        stop=lambda: pytest.fail("Queued-only scoped stop invoked unrelated native output"),
    )
    agent.controls = module.JointControls(
        agent.driver,
        agent.lock,
        module.monotonic,
        lambda *args: None,
        lambda request: agent.valid(request, initial=False) is None,
        lambda *args: None,
    )
    return agent


def test_outbound_oversize_reports_event_lane_and_frame_size(agent_module, caplog):
    closed = threading.Event()
    shutdowns = []
    conn = types.SimpleNamespace(
        sendall=lambda _: pytest.fail("Oversized frame sent"),
        shutdown=shutdowns.append,
    )
    message = {"type": "connection", "data": "x" * agent_module.MAX_EVENT_FRAME}
    size = len(json.dumps(message, separators=(",", ":")).encode()) + 1

    bare_agent(agent_module).write_replies(conn, DrainQueue(message), closed, "events")
    assert closed.is_set() and shutdowns == [socket.SHUT_RDWR]
    assert f"events lane rejected outbound frame: frame has {size} bytes" in caplog.text
    assert f"limit is {agent_module.MAX_EVENT_FRAME} bytes" in caplog.text


def test_stop_includes_completed_control_without_ordinary_ledger_entry(agent_module):
    agent = bare_agent(agent_module)
    snapshot = {"operation_id": "control", "status": "cancelled", "hold": {"confirmed": True}}
    agent.controls = types.SimpleNamespace(
        stop=lambda *args, **kwargs: ["control"],
        start_holds=lambda ids: None,
        snapshot=lambda oid: snapshot,
    )
    result = agent.stop({"payload": {"operation_id": "control"}, "session_id": "session"})
    assert result == {
        "confirmed_ids": ["control"],
        "unresolved_ids": [],
        "controls": {"control": snapshot},
    }


@pytest.mark.parametrize("scope", [None, "all"])
def test_priority_stop_keeps_joint_stop_behind_unconfirmed_velocity(agent_module, scope):
    agent = bare_agent(agent_module)
    pending = {"status": "unknown", "released": False, "stop": {"confirmed": False}}
    agent.velocity_controls = types.SimpleNamespace(
        records={"velocity": pending},
        stop=lambda *args: ["velocity"],
        snapshot=lambda oid: pending,
    )
    agent.driver.locomotion = types.SimpleNamespace(stop=lambda: {"native_inactive": True})
    agent.driver.stop = lambda: None
    agent.driver.stop_motion = lambda *args, **kwargs: pytest.fail(
        "Whole-body stop overtook unconfirmed controlled locomotion stop"
    )
    result = agent.stop({"payload": {"motion_scope": scope}}) if scope else agent.stop(None)
    assert result["unresolved_ids"] == ["velocity"]
    assert result["velocity_controls"]["velocity"] == pending
    if scope:
        assert not result["locomotion_confirmed"] and result["joint_stop_confirmed"] is None


def test_autonomy_restoration_requires_a_fence_in_the_same_epoch(agent_module):
    agent = bare_agent(agent_module)
    request = {
        "agent": agent.instance,
        "api": agent.api,
        "epoch": agent.epoch,
        "action": "restore_autonomy",
        "session_id": "session",
        "deadline": agent_module.monotonic() + 1,
    }
    assert agent.valid(request) == "session_not_fenced"
    agent.revoked["session"] = (agent_module.monotonic(), agent.epoch)
    assert agent.valid(request) is None
    agent.epoch += 1
    request["epoch"] = agent.epoch
    assert agent.valid(request) == "session_not_fenced"


def test_slow_life_setter_is_awaited_and_later_mutations_are_fenced(agent_module):
    import autonomy

    agent = bare_agent(agent_module)
    values = {"life_state": "solitary", "basic_awareness": True}
    writes = []

    class Life:
        def getState(self):
            return values["life_state"]

        def getAutonomousAbilityEnabled(self, name):
            if name != "BasicAwareness":
                raise ValueError("absent")
            return values["basic_awareness"]

        def setState(self, value, **kwargs):
            def complete(timeout):
                if timeout < 6500:
                    raise RuntimeError("Future timeout")
                values["life_state"] = value
                writes.append("life_state")
                agent.revoked["session"] = (agent_module.monotonic(), agent.epoch)

            return types.SimpleNamespace(value=complete)

        def setAutonomousAbilityEnabled(self, *args, **kwargs):
            pytest.fail("Fenced transition dispatched a later setter")

    life = Life()
    services = {"ALAutonomousLife": life}
    session = types.SimpleNamespace(
        service=lambda name, **kwargs: types.SimpleNamespace(value=lambda timeout: services[name])
    )
    control = autonomy.Autonomy(
        session,
        lambda service, method, *args: getattr(service, method)(*args),
        agent_module.monotonic,
    )
    agent.driver.autonomy = control
    request = {
        "id": "operation",
        "session_id": "session",
        "api": "api",
        "agent": "agent",
        "epoch": 1,
        "deadline": agent_module.monotonic() + 1,
        "action": "autonomy",
        "payload": {
            "settings": {"life_state": "disabled", "basic_awareness": False},
            "allow_partial": False,
        },
    }
    record = {
        "phase": "queued",
        "action": "autonomy",
        "session_id": "session",
        "status": "accepted",
    }
    agent.records["operation"] = record
    replies = queue.Queue()
    agent.run_autonomy(request, record, replies)
    assert writes == ["life_state"] and values["basic_awareness"] is True
    assert record["result"]["outcome"] == "cancelled"
    assert [item["status"] for item in record["result"]["settings"]] == ["applied", "skipped"]


def test_stop_does_not_confuse_finished_autonomy_setter_with_finished_transition(agent_module):
    agent = bare_agent(agent_module)
    agent.records["operation"] = {
        "session_id": "session",
        "action": "autonomy",
        "phase": "dispatch_started",
        "status": "accepted",
        "future": types.SimpleNamespace(value=lambda timeout: None),
    }
    request = {"session_id": "session", "payload": {"operation_id": "operation"}}
    assert agent.stop(request)["unresolved_ids"] == ["operation"]
    outcome = {"outcome": "cancelled", "settings": [{"setting": "life_state", "status": "applied"}]}
    agent.records["operation"].update(status="completed", result=outcome)
    assert agent.stop(request)["results"]["operation"] == outcome


def test_stop_during_light_fade_waits_for_actual_completion(agent_module):
    agent = bare_agent(agent_module)
    request = {
        "id": "fade",
        "session_id": "session",
        "action": "light_transition",
        "payload": {"group": "eyes", "channels": {"red": 0, "green": 0, "blue": 1}, "duration": 1},
        "agent": "agent",
        "api": "api",
        "epoch": 1,
        "deadline": agent_module.monotonic() + 1,
    }
    stop = {"session_id": "session", "payload": {"operation_id": "fade"}}

    def complete_fade():
        assert agent.stop(stop) == {"confirmed_ids": [], "unresolved_ids": ["fade"]}

    agent.driver.light_transition = lambda _: types.SimpleNamespace(value=complete_fade)
    agent.records["fade"] = {
        "session_id": "session",
        "action": "light_transition",
        "status": "accepted",
        "phase": "queued",
    }
    replies = queue.Queue(8)
    agent.work = DrainQueue((request, replies))
    with pytest.raises(StopIteration):
        agent.worker()
    assert replies.get_nowait()["status"] == "accepted"
    reply = replies.get_nowait()
    assert reply["status"] == "completed" and reply["result"]["cancelled"] is False
    assert agent.stop(stop)["results"]["fade"] == reply["result"]


@pytest.mark.parametrize("motion_available", [True, False])
def test_animated_speech_discovery_requires_motion_and_speech(agent_module, motion_available):
    from collections import deque

    driver = agent_module.NativeDriver("unused", lambda *args: None)
    driver.description = {"speech": {"available": False}}
    driver.speech_probe = deque([(object(), object(), {"available": True}, object())])
    driver.speech_retry_seconds = 1
    driver.motion = object()
    driver.safety_motion = object() if motion_available else None
    driver.locomotion = types.SimpleNamespace(catalog={"available": True})
    assert driver.refresh_speech()
    assert driver.description["speech"]["animated"]["available"] is motion_available


def test_native_behavior_uses_live_installation_even_outside_catalogue(agent_module):
    from behaviors import BehaviorError, Behaviors

    installed = [f"package/{i:03d}" for i in range(513)]
    manager = types.SimpleNamespace(
        getInstalledBehaviors=lambda: installed,
        isBehaviorInstalled=installed.__contains__,
        isBehaviorRunning=lambda name: False,
    )
    session = types.SimpleNamespace(
        service=lambda *args, **kwargs: types.SimpleNamespace(value=lambda timeout: manager)
    )
    adapter = Behaviors(
        session, session, None, lambda obj, method, *a: getattr(obj, method)(*a), None
    )
    assert adapter.catalog["available"] and adapter.catalog["truncated"]
    installed.append("new/hello")
    names = ["package/512", "new/hello"]
    assert not set(names).intersection(adapter.names)
    assert adapter.installed_names(names) == sorted(names)
    for name in names:
        adapter.prepare(name)
    with pytest.raises(BehaviorError, match="not installed: missing"):
        adapter.prepare("missing")

    def unavailable(name):
        raise RuntimeError("manager disconnected")

    manager.isBehaviorRunning = unavailable
    with pytest.raises(BehaviorError, match="manager disconnected") as error:
        adapter.prepare("new/hello")
    assert error.value.code == "robot_unavailable"


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("unconfirmed", [None, "speech", "joints", "locomotion", "future"])
def test_animated_speech_stop_requires_all_native_confirmations(
    agent_module, unconfirmed, selected
):
    agent = bare_agent(agent_module)
    calls = []

    def stop(domain):
        calls.append(domain)
        if domain == unconfirmed:
            raise RuntimeError("Unconfirmed " + domain)
        return {"native_inactive": True}

    agent.driver.stop = lambda: stop("speech")
    agent.driver.stop_motion = lambda *args, **kwargs: stop("joints")
    agent.driver.safety_motion = object()
    agent.driver.locomotion = types.SimpleNamespace(stop=lambda: stop("locomotion"))
    agent.records["animation"] = {
        "session_id": "session",
        "action": "speak",
        "motion_kind": "animated_speech",
        "speech_selection": selected,
        "phase": "dispatch_started",
        "status": "accepted",
        "future": types.SimpleNamespace(
            isFinished=lambda: unconfirmed != "future",
            value=lambda timeout: None,
        ),
    }
    result = agent.stop({"session_id": "session", "payload": {"operation_id": "animation"}})
    assert calls == ["locomotion", "speech", "joints"]
    if selected:
        assert result["unresolved_ids"] == ["animation"] and not result["confirmed_ids"]
        assert bool(result.get("settling_speech_ids")) == (unconfirmed in {None, "future"})
        replies = queue.Queue()
        agent.finish_guarded_command(
            {"id": "animation"},
            replies,
            agent.records["animation"],
            None,
            failed=unconfirmed == "future",
        )
        reply = replies.get_nowait()
        if unconfirmed is None:
            assert reply["result"]["cancelled"] and reply["result"]["stop_confirmed"]
        else:
            assert reply["status"] == "unknown"
        return
    if unconfirmed is None:
        assert result["confirmed_ids"] == ["animation"]
        assert result["results"]["animation"]["animated"] is True
    else:
        assert result["confirmed_ids"] == [] and result["unresolved_ids"] == ["animation"]


@pytest.mark.parametrize(
    ("ended", "inactive", "confirmed"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_named_behavior_stop_requires_run_to_settle(agent_module, ended, inactive, confirmed):
    agent = bare_agent(agent_module)
    calls = []
    agent.records["run"] = {
        "session_id": "session",
        "action": "behavior_run",
        "motion_kind": "behavior",
        "phase": "dispatch_started",
        "status": "accepted",
        "future": types.SimpleNamespace(isFinished=lambda: ended, value=lambda timeout: None),
        "behavior": types.SimpleNamespace(request_stop=calls.append, inactive=lambda _: inactive),
        "behavior_name": "fixture/long",
    }
    result = agent.stop({"session_id": "session", "payload": {"operation_id": "run"}})
    assert calls == ["fixture/long"]
    if confirmed:
        assert result["confirmed_ids"] == ["run"]
        assert result["results"]["run"]["name"] == "fixture/long"
    else:
        assert result["unresolved_ids"] == ["run"] and not result["confirmed_ids"]


def test_behavior_catalog_page_fits_the_private_ipc_frame(agent_module):
    from behaviors import MAX_NAMES, MAX_PAGE, Behaviors

    adapter = Behaviors.__new__(Behaviors)
    adapter.names = ["é" * 126 + f"/{index:03}" for index in range(MAX_NAMES)]
    adapter.running = adapter.names[:5]
    first = adapter.page(None, MAX_PAGE)
    last = adapter.page(adapter.names[-2], MAX_PAGE)
    assert first["next_cursor"] == adapter.names[MAX_PAGE - 1]
    assert last["items"] == [{"name": adapter.names[-1]}] and last["next_cursor"] is None
    assert b"\\u00e9" in agent_module.encode(
        {"result": first, "id": "reply", "status": "completed", "agent": "fixture", "epoch": 1}
    )


@pytest.mark.parametrize("native_confirmation", [False, True])
def test_gesture_stop_requires_joint_stop_acknowledgement(agent_module, native_confirmation):
    agent = bare_agent(agent_module)
    agent.driver.safety_motion = object()

    def stop(names, stop_posture=False):
        assert names == ["RElbowRoll", "RElbowYaw"]
        assert not stop_posture
        if not native_confirmation:
            raise RuntimeError("Native stop failed")

    agent.driver.stop_motion = stop
    agent.records["gesture"] = {
        "session_id": "session",
        "action": "trajectory",
        "motion_kind": "gesture",
        "phase": "dispatch_started",
        "status": "accepted",
        "names": ["RElbowRoll", "RElbowYaw"],
        "future": types.SimpleNamespace(isFinished=lambda: True),
    }
    result = agent.stop({"session_id": "session", "payload": {"operation_id": "gesture"}})
    if native_confirmation:
        assert result["confirmed_ids"] == ["gesture"]
        assert result["results"]["gesture"]["stop_confirmed"] is True
    else:
        assert result["unresolved_ids"] == ["gesture"] and not result["confirmed_ids"]


def test_finite_control_thread_can_finish_normally_without_killing_agent(agent_module, monkeypatch):
    agent = bare_agent(agent_module)
    monkeypatch.setattr(
        agent_module.os, "_exit", lambda code: pytest.fail("Normal control completion killed agent")
    )
    agent.run_control(lambda: None)
    assert agent.heartbeat and not agent.emergency_stop.is_set()


def test_priority_stop_records_a_tombstone_before_command_arrival(agent_module):
    agent = bare_agent(agent_module)
    result = agent.stop({"session_id": "session", "payload": {"operation_id": "not-arrived"}})
    assert result["confirmed_ids"] == ["not-arrived"]
    record = agent.records["not-arrived"]
    assert record["status"] == "completed"
    assert record["result"] == {"cancelled": True, "dispatched": False}


def test_stop_before_dispatch_confirms_cancellation_and_prevents_later_dispatch(agent_module):
    module = agent_module
    agent = bare_agent(module)
    request = {
        "id": "operation",
        "session_id": "session",
        "action": "speak",
        "payload": {},
        "agent": "agent",
        "api": "api",
        "epoch": 1,
        "deadline": module.monotonic() + 1,
    }
    replies = queue.Queue(8)
    agent.records["operation"] = {"session_id": "session", "status": "accepted", "phase": "queued"}
    result = agent.stop({"payload": {"operation_id": "operation"}, "session_id": "session"})
    assert result == {"confirmed_ids": ["operation"], "unresolved_ids": []}
    agent.work = DrainQueue((request, replies))
    with pytest.raises(StopIteration):
        agent.worker()
    assert replies.get_nowait()["result"] == {"cancelled": True, "dispatched": False}
    assert agent.records["operation"]["status"] == "completed"


def test_epoch_deadline_and_session_fences_reject_stale_dispatch(agent_module):
    module = agent_module
    agent = bare_agent(module)
    request = {
        "action": "speak",
        "session_id": "session",
        "agent": "agent",
        "api": "api",
        "epoch": 1,
        "deadline": module.monotonic() + 1,
    }
    assert agent.valid(request) is None
    agent.revoked["session"] = (module.monotonic(), agent.epoch)
    assert agent.valid(request) == "fenced_session"
    agent.revoked.clear()
    assert agent.valid(dict(request, deadline=module.monotonic() - 1)) == "expired_deadline"
    assert agent.valid(dict(request, deadline=float("inf"))) == "invalid_deadline"
    agent.lose_authority("test")
    assert agent.valid(request) == "stale_generation"
    assert agent.emergency_stop.is_set()
    assert agent.priority.empty()


def test_private_frames_reject_truncation_oversize_nonfinite(agent_module):
    import wire

    class Socket:
        def __init__(self, data):
            self.data = iter(data)

        def recv(self, count):
            return next(self.data, b"")

    for parts in [[b'{"a":1}'], [b"x" * wire.MAX_FRAME], [b'{"n":NaN}\n'], [b"[]\n"]]:
        with pytest.raises(ValueError):
            list(wire.frames(Socket(parts)))
    assert list(wire.frames(Socket([b'{"a":', b'1}\n{"b":2}\n']))) == [{"a": 1}, {"b": 2}]


def test_watchdog_stop_survives_full_priority_queue(agent_module):
    agent = bare_agent(agent_module)
    for _ in range(8):
        agent.priority.put_nowait(({"epoch": 1}, None))
    agent.lose_authority("heartbeat_lost")
    assert agent.emergency_stop.is_set()
    calls = []

    def stop(request):
        calls.append(request)
        raise StopIteration

    agent.stop = stop
    with pytest.raises(StopIteration):
        agent.safety_worker()
    assert calls == [None]


@pytest.mark.parametrize("crashes", [False, True])
def test_critical_thread_failure_fences_and_exits(agent_module, monkeypatch, caplog, crashes):
    agent = bare_agent(agent_module)
    exits = []
    monkeypatch.setattr(agent_module.os, "_exit", exits.append)

    def work():
        if crashes:
            raise RuntimeError("worker failed")

    agent.run_critical(work)
    assert exits == [1]
    assert agent.epoch == 2 and agent.heartbeat == 0
    assert agent.emergency_stop.is_set()
    assert "Critical agent thread failed: work" in caplog.text


class InterruptedFuture:
    def __init__(self, cancelled):
        self.cancelled = cancelled

    def value(self, timeout=None):
        raise RuntimeError("Future canceled." if self.cancelled else "transport lost")

    def isCanceled(self):
        return self.cancelled


def test_contact_values_distinguish_hands_feet_and_missing_switches(agent_module):
    import native

    values = [0] * len(native.MEMORY_KEYS)

    def sample(path, value):
        values[native.MEMORY_KEYS.index("Device/SubDeviceList/" + path + "/Sensor/Value")] = value
        return native.contact_values(values)

    for side in ("L", "R"):
        public = "left" if side == "L" else "right"
        for pad in ("Back", "Left", "Right"):
            path = side + "Hand/Touch/" + pad
            result = sample(path, 1)
            assert [k for k, v in result["touch"].items() if v] == [
                "touch.hand." + public + "." + pad.lower()
            ]
            assert not any(sample(path, 0)["touch"].values())
        for switch in ("Left", "Right"):
            path = side + "Foot/Bumper/" + switch
            assert sample(path, 1)["touch"]["bumper." + public] is True
            assert sample(path, 0)["touch"]["bumper." + public] is False

    result = sample("RFoot/Bumper/Right", None)
    assert result["touch"]["bumper.right"] is None
    assert result["touch_unavailable"] == {"bumper.right": "missing_or_invalid_reading"}
    assert result["touch"]["bumper.left"] is False
    assert sample("RFoot/Bumper/Left", 1)["touch"]["bumper.right"] is True
    assert native.contact_values([])["touch"]["touch.head.front"] is None


def test_dedicated_contact_callbacks_reject_invalid_values(agent_module):
    import native

    events = []
    driver = native.NativeDriver("unused", lambda kind, data: events.append((kind, data)))
    expected = {
        "HandLeftBackTouched": "touch.hand.left.back",
        "HandRightBackTouched": "touch.hand.right.back",
        "LeftBumperPressed": "bumper.left",
        "RightBumperPressed": "bumper.right",
    }
    for event, sensor in expected.items():
        assert native.TOUCH[event] == sensor
        callback = driver.touch_callback(sensor)
        for invalid in (None, "1", [], 2, -1, float("nan")):
            callback(invalid)
        callback(1.0)
        callback(0.0)
        assert events[-2:] == [
            ("touch.changed", {"sensor": sensor, "pressed": True}),
            ("touch.changed", {"sensor": sensor, "pressed": False}),
        ]
    assert len(events) == 8


def test_native_joint_discovery_and_observation_preserve_units_and_sources(agent_module):
    import motion

    fixture = motion.FixtureMotion()
    session = types.SimpleNamespace(
        service=lambda name, **kwargs: types.SimpleNamespace(value=lambda timeout: fixture)
    )
    calls = []

    def call(service, method, *args):
        calls.append((method, args))
        return getattr(service, method)(*args)

    observer = motion.MotionObservation(session, call)
    joints = {item["name"]: item for item in observer.joints}
    assert joints["LHand"]["unit"] == "ratio"
    assert joints["HeadYaw"]["unit"] == "rad"
    assert joints["LHipYawPitch"]["coupled_with"] == ["RHipYawPitch"]
    assert observer.chains["LArm"] == [
        "LShoulderPitch",
        "LShoulderRoll",
        "LElbowYaw",
        "LElbowRoll",
        "LWristYaw",
        "LHand",
    ]
    state = observer.sample_joints()
    assert state["measured"]["HeadYaw"] == 0.1
    assert state["commanded"]["HeadYaw"] == 0.2
    assert state["stiffness"]["HeadYaw"] == 0.5
    assert [args[1] for method, args in calls if method == "getAngles"] == [True, False]
    fixture.getAngles = lambda names, useSensors: [float("nan")] * len(names)
    with pytest.raises(ValueError, match="invalid native measured"):
        observer.sample_joints()
    fixture.getLimits = lambda group: []
    with pytest.raises(ValueError, match="Incomplete native joint limits"):
        motion.MotionObservation(session, call)


def test_stop_during_motion_preparation_never_dispatches(agent_module):
    agent = bare_agent(agent_module)
    request = {
        "id": "operation",
        "session_id": "session",
        "action": "trajectory",
        "payload": {"names": ["HeadYaw"], "angles": [[0.1]], "times": [[1.0]]},
        "agent": "agent",
        "api": "api",
        "epoch": 1,
        "deadline": agent_module.monotonic() + 1,
    }
    agent.records["operation"] = {"session_id": "session", "status": "accepted", "phase": "queued"}
    agent.driver.prepare_trajectory = lambda payload: agent.stop(
        {"payload": {"operation_id": "operation"}, "session_id": "session"}
    )
    agent.driver.trajectory = lambda payload: pytest.fail("Stopped preparation dispatched motion")
    replies = queue.Queue(8)
    agent.work = DrainQueue((request, replies))
    with pytest.raises(StopIteration):
        agent.worker()
    assert replies.get_nowait()["status"] == "accepted"
    assert replies.get_nowait()["result"] == {"cancelled": True, "dispatched": False}


@pytest.mark.parametrize("inactive,ended", [(True, False), (False, True), (True, True)])
def test_walk_stop_needs_native_inactivity_and_ended_future(agent_module, inactive, ended):
    agent = bare_agent(agent_module)
    agent.driver.locomotion = types.SimpleNamespace(stop=lambda: {"native_inactive": inactive})
    record = {
        "session_id": "session",
        "status": "accepted",
        "phase": "dispatch_started",
        "action": "motion_action",
        "motion_kind": "walk",
        "names": ["HeadYaw"],
        "future": types.SimpleNamespace(isFinished=lambda: ended, value=lambda _: None),
    }
    agent.records["move"] = record
    result = agent.stop({"payload": {"operation_id": "move"}})
    replies = queue.Queue(8)
    agent.finish_guarded_command({"id": "move"}, replies, record, False)
    reply = replies.get_nowait()
    if inactive and ended:
        assert result["confirmed_ids"] == ["move"] and reply["result"]["cancelled"]
    else:
        assert result["unresolved_ids"] == ["move"] and reply["status"] == "unknown"


def test_motion_stop_scopes_ignore_speech_and_fence_unseen_commands(agent_module):
    agent = bare_agent(agent_module)
    calls = []
    agent.driver.locomotion = types.SimpleNamespace(
        stop=lambda: calls.append("locomotion") or {"native_inactive": True}
    )
    agent.driver.safety_motion = object()
    agent.driver.stop_motion = lambda names, **kwargs: calls.append(names)
    agent.records.update(
        speech={
            "session_id": "speaker",
            "status": "accepted",
            "phase": "dispatch_started",
            "action": "speak",
        },
        joint={
            "session_id": "owner",
            "status": "accepted",
            "phase": "queued",
            "action": "trajectory",
            "names": ["HeadYaw"],
        },
    )
    scope = {"payload": {"motion_scope": "locomotion", "operation_ids": ["late-walk"]}}
    assert agent_module.valid_stop(scope)
    assert not agent_module.valid_stop({"payload": {"motion_scope": "unknown"}})
    assert not agent_module.valid_stop({"payload": {"motion_scope": "all", "operation_ids": [3]}})
    result = agent.stop(scope)
    assert result["confirmed_ids"] == ["late-walk"] and result["locomotion_confirmed"]
    assert agent.records["late-walk"]["result"] == {"cancelled": True, "dispatched": False}
    assert "stop_requested" not in agent.records["joint"]
    all_motion = {"payload": {"motion_scope": "all", "operation_ids": ["late-control"]}}
    result = agent.stop(all_motion)
    assert set(result["confirmed_ids"]) == {"late-control", "joint"}
    assert result["joint_stop_confirmed"]
    assert "stop_requested" not in agent.records["speech"]
    assert calls == ["locomotion", "locomotion", ["Body"]]


def test_motion_private_payload_validation_rejects_unsafe_shapes(agent_module):
    from motion import valid_trajectory

    valid = {"names": ["HeadYaw"], "angles": [[0.1]], "times": [[1.0]]}
    assert valid_trajectory(valid)
    for patch in [
        {"angles": [[True]]},
        {"times": [[float("nan")]]},
        {"times": [[0]]},
        {"names": []},
        {"times": [[1, 0.5]], "angles": [[0, 0.1]]},
    ]:
        assert not valid_trajectory(dict(valid, **patch))


def test_private_motion_actions_are_bounded_and_cannot_call_arbitrary_methods(agent_module):
    from motion import valid_motion_action

    assert valid_motion_action(
        {"kind": "stiffness", "names": ["HeadYaw"], "values": [0], "duration": 1}
    )
    assert valid_motion_action(
        {"kind": "posture", "names": ["HeadYaw"], "name": "StandInit", "speed": 0.4}
    )
    for value in [
        {"kind": "killAll", "names": ["HeadYaw"]},
        {"kind": "stiffness", "names": ["HeadYaw"], "values": [True], "duration": 1},
        {"kind": "stiffness", "names": ["HeadYaw"], "values": [1], "duration": 0},
        {"kind": "stiffness", "names": ["HeadYaw"], "values": [], "duration": 1},
        {"kind": "wake", "names": ["HeadYaw"], "extra": True},
        {"kind": "posture", "names": ["HeadYaw"], "name": "StandInit", "speed": 1.1},
    ]:
        assert not valid_motion_action(value)


def test_native_motion_stop_expands_body_and_coupled_resources(agent_module):
    import native

    calls = []
    driver = native.NativeDriver("unused", lambda *args: None)
    driver.motion = types.SimpleNamespace(
        names=["HeadYaw", "LHipYawPitch", "RHipYawPitch"],
        joints=[
            {"name": "LHipYawPitch", "coupled_with": ["RHipYawPitch"]},
            {"name": "RHipYawPitch", "coupled_with": ["LHipYawPitch"]},
        ],
    )

    def stop(names, **kwargs):
        calls.append(names)
        return types.SimpleNamespace(value=lambda timeout: None)

    driver.safety_motion = types.SimpleNamespace(killTasksUsingResources=stop)
    driver.stop_motion(["RHipYawPitch"])
    driver.stop_motion(["Body"])
    assert calls == [["LHipYawPitch", "RHipYawPitch"], ["HeadYaw", "LHipYawPitch", "RHipYawPitch"]]


@pytest.mark.parametrize("cancelled", [True, False])
def test_native_interruption_requires_cancelled_future_for_known_outcome(agent_module, cancelled):
    agent = bare_agent(agent_module)
    request = {
        "id": "operation",
        "session_id": "session",
        "action": "speak",
        "payload": {},
        "agent": "agent",
        "api": "api",
        "epoch": 1,
        "deadline": agent_module.monotonic() + 1,
    }
    future = InterruptedFuture(cancelled)
    agent.driver.speak = lambda payload: future
    agent.records["operation"] = {"session_id": "session", "status": "accepted", "phase": "queued"}
    replies = queue.Queue(8)
    agent.work = DrainQueue((request, replies))
    with pytest.raises(StopIteration):
        agent.worker()
    assert replies.get_nowait()["status"] == "accepted"
    result = replies.get_nowait()
    assert result["status"] == ("completed" if cancelled else "unknown")
    if cancelled:
        assert result["result"]["cancelled"] is True


@pytest.mark.parametrize("cancelled", [True, False])
@pytest.mark.parametrize("stop_times_out", [True, False])
def test_stop_checks_native_cancellation_even_when_stop_reply_times_out(
    agent_module, cancelled, stop_times_out, caplog
):
    agent = bare_agent(agent_module)

    def stop():
        if stop_times_out:
            raise RuntimeError("Future timeout")

    agent.driver.stop = stop
    agent.records["operation"] = {
        "session_id": "session",
        "status": "accepted",
        "phase": "dispatch_started",
        "future": InterruptedFuture(cancelled),
    }
    assert agent.stop({"payload": {"operation_id": "operation"}, "session_id": "session"}) == {
        "confirmed_ids": ["operation"] if cancelled else [],
        "unresolved_ids": [] if cancelled else ["operation"],
    }
    assert ("stopAll did not confirm" in caplog.text) == stop_times_out
    if stop_times_out:
        assert caplog.records[-1].exc_info is not None


def test_native_sensor_batch_preserves_contacts_when_an_optional_reading_is_invalid(agent_module):
    import native

    driver = native.NativeDriver("fixture", lambda *_: None)
    values = {key: 0 for key in native.MEMORY_KEYS}
    values.update({native.BATTERY_KEY: 0, "footContact": 0, "leftFootTotalWeight": None})
    calls = []

    def get_values(keys):
        calls.append(keys)
        return [values[key] for key in keys]

    memory = types.SimpleNamespace(getDataListName=lambda: list(values), getListData=get_values)
    driver.call = lambda service, method, *args: getattr(service, method)(*args)
    passive = native.PassiveSensors(memory, driver.call, [])
    result = driver.sample_sensors(memory, passive)
    assert len(calls) == 1
    assert result["battery"] == {"charge": 0, "reason": None}
    assert all(value is False for value in result["touch"].values())
    assert result["readings"]["foot.contact"] == {"value": False, "reason": None}
    assert result["readings"]["foot.left.load"] == {
        "value": None,
        "reason": "missing_or_invalid_reading",
    }
    memory.getListData = lambda keys: [0]
    with pytest.raises(ValueError, match="Incomplete native sensor batch"):
        driver.sample_sensors(memory, passive)


def test_sample_readers_keep_connection_adapters_when_driver_reconnects(agent_module):
    import native

    driver = native.NativeDriver("fixture", lambda *_: None)
    old_memory = object()
    old_passive = object()
    driver.memory = old_memory
    driver.passive_sensors = old_passive
    driver.motion = types.SimpleNamespace(
        sample_joints=lambda: {"source": "old"},
        sample_motion=lambda: {"awake": True},
    )
    driver.posture = types.SimpleNamespace(sample=lambda: "StandInit")
    driver.autonomy = types.SimpleNamespace(sample=lambda: {"life_state": "disabled"})
    driver.sample_sensors = lambda memory, passive, sonar: {
        "old_connection": memory is old_memory and passive is old_passive
    }
    driver.sample_motion_state = lambda motion, posture, odometry: {
        **motion.sample_motion(),
        "posture": posture.sample(),
    }
    readers = driver.sample_readers()
    driver.memory = object()
    driver.passive_sensors = object()
    driver.motion = driver.posture = driver.autonomy = None
    assert readers["sensors"]() == {"old_connection": True}
    assert readers["joints"]() == {"source": "old"}
    assert readers["motion"]() == {"awake": True, "posture": "StandInit"}
    assert readers["autonomy"]() == {"life_state": "disabled"}
    unavailable = driver.sample_readers()
    for group in ("joints", "motion", "autonomy"):
        with pytest.raises(ValueError, match="native_service_unavailable"):
            unavailable[group]()


@pytest.mark.parametrize(
    ("native_name", "native_family", "expected_name", "expected_family"),
    [
        ("Stand", "Standing", "Stand", "Standing"),
        (RuntimeError("pose unavailable"), "Standing", None, "Standing"),
        ("Stand", RuntimeError("family unavailable"), "Stand", None),
        ("Unknown", "Unknown", None, None),
        ("Stand", "unrecognised", "Stand", None),
        ("Stand", "x" * 129, "Stand", None),
    ],
)
@pytest.mark.parametrize("position_error", [None, RuntimeError("pose unavailable")])
def test_native_motion_sampler_starts_reads_together_and_preserves_partial_state(
    agent_module, position_error, native_name, native_family, expected_name, expected_family
):
    import locomotion
    import motion
    import native

    driver = native.NativeDriver("fixture", lambda *_: None)
    sent = []
    waits = []

    def proxy_method(name, result):
        def dispatch(*args, _async):
            assert _async
            sent.append(name)

            def wait(timeout):
                assert len(sent) == 6, sent
                assert 0 < timeout <= 1000
                waits.append(name)
                if isinstance(result, Exception):
                    raise result
                return result

            return types.SimpleNamespace(value=wait, isFinished=lambda: True)

        return dispatch

    motion_proxy = types.SimpleNamespace(
        robotIsWakeUp=proxy_method("awake", True),
        moveIsActive=proxy_method("moving", False),
        getRobotPosition=proxy_method("pose", position_error or [0.1, 0.2, 0.3]),
        getRobotVelocity=proxy_method("velocity", [0.0, 0.0, 0.0]),
    )
    posture = object.__new__(motion.PostureObservation)
    posture.posture = types.SimpleNamespace(
        getPosture=proxy_method("posture", native_name),
        getPostureFamily=proxy_method("family", native_family),
    )
    posture.families = ["Standing", "Sitting", "Unknown", "x" * 129]
    posture.names = ["Stand"]
    motion_observer = object.__new__(motion.MotionObservation)
    motion_observer.motion = motion_proxy

    def unexpected_serial_read(*args):
        pytest.fail("Motion snapshots must use the dispatched read batch")

    odometry = locomotion.Odometry(motion_proxy, unexpected_serial_read)
    motion_observer.call = posture.call = unexpected_serial_read
    driver.motion, driver.posture, driver.odometry = motion_observer, posture, odometry
    sample = driver.sample_readers()["motion"]()
    assert set(waits) == {"awake", "moving", "pose", "velocity", "posture", "family"}
    assert sample["awake"] is True and sample["locomotion_active"] is False
    assert sample["posture"] == expected_name
    assert sample["posture_family"] == expected_family
    assert sample["odometry"]["velocity"] == {"x": 0, "y": 0, "yaw": 0}
    assert (sample["odometry"]["pose"] is None) == (position_error is not None)


@pytest.mark.parametrize("producer", ["recognition", "sonar", "faces"])
def test_priority_stop_leaves_internal_producer_transition_to_ordered_cleanup(
    agent_module, producer
):
    agent = bare_agent(agent_module)
    agent.driver.stop = lambda: None
    agent.driver.stop_motion = lambda *args, **kwargs: None
    record = {
        "session_id": None,
        "action": producer,
        "phase": "dispatch_started",
        "status": "accepted",
    }
    agent.records["internal"] = record
    result = agent.stop(None)
    assert not record.get("stop_requested")
    assert result == {"confirmed_ids": [], "unresolved_ids": []}


@pytest.mark.parametrize("poisoned,status", [(False, "rejected"), (True, "unknown")])
@pytest.mark.parametrize("producer", ["recognition", "sonar", "faces"])
def test_recognition_rpc_does_not_turn_uncertain_mutation_into_known_rejection(
    agent_module, poisoned, status, producer
):
    agent = bare_agent(agent_module)

    def configure(*args):
        raise ValueError("setter failed")

    setattr(agent.driver, producer, types.SimpleNamespace(poisoned=poisoned, configure=configure))
    replies = queue.Queue()
    record = {}
    agent.run_producer({"id": "configure", "payload": {}, "action": producer}, record, replies)
    assert replies.get_nowait()["status"] == status
    assert record["status"] == status


@pytest.mark.parametrize("producer", ["recognition", "sonar", "faces"])
def test_authority_loss_fences_producer_without_waiting_for_native_cleanup(agent_module, producer):
    agent = bare_agent(agent_module)
    calls = []
    adapter = types.SimpleNamespace(
        invalidate=lambda: calls.append("fenced"),
        close=lambda: pytest.fail("native close on authority lock"),
    )
    setattr(agent.driver, producer, adapter)
    agent.lose_authority("watchdog")
    assert calls == ["fenced"]
    assert getattr(agent, producer + "_cleanup") is adapter


@pytest.mark.parametrize("converges", [True, False])
def test_hold_reads_until_command_converges_with_one_measured_target(agent_module, converges):
    from unittest.mock import Mock

    motion = Mock()
    reads = []
    positions = iter([0.2, 0.1, 0.005])

    def angles(names, measured, **kwargs):
        reads.append(measured)
        angle = 0 if measured else next(positions, 0.2) if converges else 0.2
        return Mock(value=lambda timeout: [angle])

    motion.getAngles.side_effect = angles
    driver = agent_module.NativeDriver(None, None)
    driver.validate_joint_target = Mock()
    if converges:
        assert driver.hold_joints(["HeadYaw"], motion)["confirmed"]
        assert reads == [True, False, False, False]
    else:
        with pytest.raises(ValueError, match="not confirmed"):
            driver.hold_joints(["HeadYaw"], motion)
        assert reads.count(True) == 1 and reads.count(False) > 1
    motion.setAngles.assert_called_once_with(["HeadYaw"], [0], 0.1, _async=True)


def test_boot_discovery_recovers_on_existing_session(agent_module, monkeypatch):
    import native

    driver = native.NativeDriver("unused", lambda *_: None)
    driver.close()
    ready = set()

    class Session:
        def service(self, name, **kwargs):
            if name not in ready:
                raise RuntimeError("Service still starting")
            return types.SimpleNamespace(value=lambda timeout: self)

        def robotName(self):
            return "rommie"

        def systemVersion(self):
            return "2.1"

        def getMoveConfig(self, which):
            if "walk" not in ready:
                raise RuntimeError("Gait configuration still starting")
            return [["MaxStepFrequency", {"Min": 0, "Default": 0.5, "Max": 1}[which]]]

    driver.session = driver.safety_session = Session()
    driver.memory = types.SimpleNamespace(getDataListName=lambda: native.SONAR_KEYS)
    driver.call = lambda obj, method, *args: getattr(obj, method)(*args)

    def motion(session, call):
        return types.SimpleNamespace(
            motion=session.service("ALMotion").value(1),
            names=["Knee"],
            joints=[],
            chains={"LLeg": ["Knee"]},
            sample_joints=lambda: {},
        )

    monkeypatch.setattr(native, "MotionObservation", motion)
    monkeypatch.setattr(native, "monotonic", lambda: now[0])
    now = [0.0]
    driver.description = {"name": None, "naoqi_version": None, "speech": {"available": False}}

    def retry():
        assert not driver.refresh_boot_services()
        for _ in range(100):
            if driver.refresh_boot_services():
                return
            threading.Event().wait(0.01)
        pytest.fail("Boot discovery did not publish the recovered services")

    driver.apply_boot_probe(driver.boot_probe()())
    assert driver.description["name"] is None and driver.motion is None
    assert not driver.description["sonar"]["available"]
    ready.update(["ALSystem", "ALMotion", "ALSonar"])
    assert not driver.refresh_boot_services()
    now[0] += 60
    retry()
    assert driver.description["name"] == "rommie"
    assert driver.description["sonar"]["available"] and driver.description["joints"] == []
    assert not driver.description["locomotion"]["available"]
    odometry, sonar, motion = driver.odometry, driver.sonar, driver.motion
    ready.add("walk")
    now[0] += 60
    retry()
    assert driver.description["locomotion"]["available"]
    assert driver.description["velocity_control"]["available"]
    assert driver.description["joint_controls"]["available"]
    assert (driver.odometry, driver.sonar, driver.motion) == (odometry, sonar, motion)
