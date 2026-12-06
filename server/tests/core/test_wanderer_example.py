import asyncio
import hashlib
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from conftest import wait_operation

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "clients" / "python"))
sys.path.insert(0, str(ROOT / "examples" / "wanderer"))
from nao_bridge_client import AmbiguousRequest, AsyncNao  # noqa: E402
from wanderer.app import Wanderer  # noqa: E402


async def until(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def moves(backend):
    return [call for call in backend.calls if call["action"] == "walk"]


@pytest.fixture
def wanderer_rig(socket_rig, tmp_path):
    @asynccontextmanager
    async def make(*, faces=False, **options):
        async with socket_rig(asset_directory=tmp_path / "assets", **options) as (
            url,
            core,
            backend,
        ):
            backend.autonomy_state["life_state"] = "disabled"
            messages = []
            face = asyncio.Event()
            emit_face = backend.sample_face

            async def sample_face(now):
                if face.is_set():
                    await emit_face(now)

            backend.sample_face = sample_face
            app = Wanderer(url, tmp_path / "photos", faces=faces, report=messages.append)
            app.observer = asyncio.create_task(app.watch())
            try:
                await until(lambda: app.ready and app.blocked() is None)
                yield app, core, backend, messages, face
            finally:
                backend.stop_confirmed = True
                await app.close()

    return make


async def test_finite_steps_update_map_and_capture_checked_assets(wanderer_rig):
    async with wanderer_rig() as (app, core, backend, messages, face):
        assert not backend.calls
        assert app.map.path
        for direction in ("forward", "left", "turn-right"):
            previous = app.map.path[-1].at_ms
            app.start(direction)
            await app.join_drive()
            await until(
                lambda previous=previous: (
                    app.observation
                    and app.observation.pose
                    and app.observation.moving is False
                    and app.observation.pose.at_ms > previous
                )
            )
        assert [
            (item["payload"]["move"]["x"], item["payload"]["move"]["y"]) for item in moves(backend)
        ] == [(0.1, 0), (0, 0.06), (0, 0)]
        assert app.map.path[-1].x == pytest.approx(0.1)
        assert app.map.path[-1].y == pytest.approx(0.06)
        assert app.map.path[-1].yaw == pytest.approx(-0.25)
        assert "#" in app.map.render() and "@" in app.map.render()
        path = await app.photo("bottom")
        metadata = json.loads(path.with_suffix(".json").read_text())
        assert path.read_bytes().startswith(b"\x89PNG")
        assert metadata["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert metadata["camera"]["frame"] == "camera.bottom"
        assert metadata["pose"]["origin"] == app.map.path[-1].origin
        assert abs(metadata["pose_offset_ms"]) <= 250


async def test_manual_profile_requires_explicit_preparation(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, _, _):
        profile = await app.manual_profile()
        assert profile.name == "manual"
        assert profile.settings["life_state"] == "disabled"
        assert not backend.calls
        operation = await app.prepare()
        assert operation.data.kind == "autonomy.transition" and operation.status == "succeeded"
        assert backend.autonomy_state["life_state"] == "disabled"
        assert app.drive is None and not moves(backend)


async def test_optional_camera_clip_uses_verified_asset_download(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, _, _):
        if not app.can_record_video:
            pytest.skip("The camera fixture requires the Linux FFmpeg runtime")
        path = await app.video(1)
        assert path.suffix == ".avi"
        assert path.read_bytes()[:12].endswith(b"AVI ")
        assert [call["action"] for call in backend.calls] == ["camera_feed"]


@pytest.mark.parametrize(
    "hazard", ["bumper", "obstacle", "stale", "foot_contact_missing", "face", "operator"]
)
async def test_drive_hazards_cancel_owned_move_and_do_not_resume(wanderer_rig, hazard):
    async with wanderer_rig(faces=hazard == "face", duration=2) as (
        app,
        core,
        backend,
        messages,
        face,
    ):
        app.start("forward", repeat=True)
        await until(lambda: moves(backend))
        if hazard == "bumper":
            await backend.touch_changed("bumper.left", True)
        elif hazard in {"obstacle", "stale", "foot_contact_missing"}:
            forward = backend.sink
            assert forward is not None

            async def limit(kind, data):
                if kind == "sample":
                    if hazard == "stale":
                        data["groups"].pop("sensors")
                    elif hazard == "foot_contact_missing":
                        data["groups"]["sensors"]["readings"].pop("foot.contact")
                    else:
                        data["groups"]["sensors"]["readings"]["sonar.left"] = {
                            "value": 0.2,
                            "quality": "measured",
                            "reason": None,
                        }
                await forward(kind, data)

            backend.sink = limit
        elif hazard == "face":
            face.set()
        else:
            app.stop()
        await until(lambda: app.drive is None)
        assert not app.uncertain and app.drive_status == "Stop confirmed by bridge"
        assert len(moves(backend)) == 1
        assert not core.resources
        await asyncio.sleep(0.25)
        assert len(moves(backend)) == 1
        if hazard in {"bumper", "obstacle", "stale", "foot_contact_missing"}:
            with pytest.raises(ValueError):
                app.start("forward")
        if hazard == "stale":
            report = next(message for message in messages if "observations are stale" in message)
            assert all(
                field in report
                for field in ("motion=", "sensors=", "bridge queue", "local elapsed")
            )
        if hazard == "face":
            assert app.last_face and app.last_face.frame == "camera.top"


async def test_unknown_stop_stays_visible_until_acknowledged(wanderer_rig):
    async with wanderer_rig(duration=2) as (app, core, backend, messages, face):
        app.start("forward")
        await until(lambda: moves(backend))
        backend.stop_confirmed = False
        app.stop()
        await until(lambda: app.drive is None)
        assert app.uncertain and "unknown" in app.status().lower()
        with pytest.raises(ValueError, match="Acknowledge"):
            app.start("forward")
        with pytest.raises(ValueError, match="idle"):
            app.acknowledge()
        assert core.resources["locomotion"] == moves(backend)[0]["id"]


async def test_lost_acceptance_does_not_retry_a_move(wanderer_rig):
    async with wanderer_rig(duration=0.6) as (app, core, backend, messages, face):
        client = app.client
        assert client is not None
        accept = client.motion.move

        async def lose_reply(**kwargs):
            await accept(**kwargs)
            request = client.last_pending_request
            assert request is not None
            raise AmbiguousRequest(request)

        client.motion.move = lose_reply
        app.start("forward", repeat=True)
        await app.join_drive()
        await until(lambda: len(moves(backend)) == 1)
        assert app.uncertain and app.drive_status == "Move acceptance unknown"
        with pytest.raises(ValueError, match="Acknowledge"):
            app.start("forward")
        await asyncio.sleep(0.7)
        assert len(moves(backend)) == 1


async def test_reconnect_resumes_observation_without_starting_the_drive(wanderer_rig):
    async with wanderer_rig() as (app, core, backend, messages, face):
        old = app.map.identity
        assert app.client and app.client.session_id
        old_session = app.client.session_id
        app.start("forward")
        await app.join_drive()
        await until(lambda: app.map.path[-1].x == pytest.approx(0.1))
        with pytest.warns(RuntimeWarning, match="Bridge cleanup could not be confirmed"):
            await backend.connection(False)
            await backend.connection(True)
            await until(
                lambda: app.ready and app.map.identity != old and app.observation is not None
            )
        assert all(pose.x == 0 for pose in app.map.path)
        assert len(moves(backend)) == 1
        assert any("Map and path reset" in line for line in messages)
        with pytest.raises(ValueError, match="Sonar"):
            app.start("right")
        async with httpx.AsyncClient(base_url=app.url) as bridge:
            revoke = await bridge.post(
                f"/api/sessions/{old_session}/revoke",
                json={"confirm": True, "force_release": True, "reason": "Fixture recovery"},
            )
            assert revoke.status_code == 202
            recovery = await wait_operation(
                bridge, revoke.json()["id"], {"X-Session-ID": old_session}
            )
            assert recovery["status"] == "succeeded"
        app.reconnect()
        await until(lambda: app.ready and app.blocked() is None)
        assert len(moves(backend)) == 1
        app.start("right")
        await app.join_drive()
        assert len(moves(backend)) == 2


async def test_wanderer_moves_with_an_independent_monitor(wanderer_rig):
    async with (
        wanderer_rig() as (app, core, backend, messages, face),
        AsyncNao(app.url) as monitor,
        await monitor.events.subscribe(samples=[{"groups": ["motion"], "rate_hz": 10}]) as stream,
    ):
        app.start("forward")
        await app.join_drive()
        async with asyncio.timeout(3):
            async for event in stream:
                if event.type == "state.sample":
                    motion = event.data["state"]["groups"]["motion"]["value"]
                    if motion and motion["odometry"]["pose"]["x"] == pytest.approx(0.1):
                        break
            else:
                pytest.fail("Monitor stream ended before receiving pose")
        assert moves(backend)[0]["session_id"] != monitor.session_id


async def test_automatic_drive_observes_between_bounded_actions(wanderer_rig):
    async with wanderer_rig() as (app, core, backend, messages, face):
        app.start("auto", repeat=True)
        await until(lambda: len(moves(backend)) >= 2)
        app.stop()
        await app.join_drive()
        assert any(entry == "Completed turn-right" for entry in messages)
        assert app.map.path[-1].yaw < 0
        assert len({item["id"] for item in moves(backend)}) == len(moves(backend))
        assert all(item["payload"]["move"]["yaw"] == -0.25 for item in moves(backend))


async def test_terminal_entry_point_drives_photographs_and_quits(socket_rig, tmp_path):
    async with socket_rig(asset_directory=tmp_path / "assets") as (url, core, backend):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            "from wanderer.cli import main; main()",
            "--bridge",
            url,
            "--no-faces",
            "--photos",
            str(tmp_path / "photos"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(
                    [str(ROOT / "examples" / "wanderer"), str(ROOT / "clients" / "python")]
                ),
            },
        )
        assert process.stdin and process.stdout

        async def read(pattern):
            async with asyncio.timeout(5):
                lines = []
                while line := await process.stdout.readline():
                    lines.append(line)
                    if pattern in line:
                        return
                pytest.fail(b"".join(lines).decode())

        async def send(line):
            process.stdin.write(line + b"\n")
            await process.stdin.drain()

        try:
            await read(b"Observing Fake NAO")
            await until(lambda: core.sensor_observers.native_status == "active")
            await asyncio.sleep(0.2)
            await send(b"step forward")
            await read(b"Completed forward")
            await send(b"map")
            await read(b"Pose (")
            await send(b"photo")
            await read(b"Saved ")
            await send(b"quit")
            assert await asyncio.wait_for(process.wait(), 5) == 0
        finally:
            if process.returncode is None:
                process.terminate()
                await process.wait()
        assert len(list((tmp_path / "photos").glob("*.png"))) == 1
        assert len(moves(backend)) == 1 and not core.resources


@pytest.mark.parametrize(
    "motion_age,sensor_age,elapsed", [(119, 184, 208), (115, 46, 272), (72, 157, 207)]
)
async def test_wanderer_keeps_current_step_through_measured_sample_jitter(
    wanderer_rig, monkeypatch, motion_age, sensor_age, elapsed
):
    from types import SimpleNamespace

    from wanderer import observations

    async with wanderer_rig(duration=3) as (app, _, backend, _, _):
        state = await app.client.robot.state(["motion", "sensors"], require_fresh=True)
        now = [100.0]
        monkeypatch.setattr(observations, "time", SimpleNamespace(monotonic=lambda: now[0]))
        accept = app.accept
        monkeypatch.setattr(app, "accept", lambda *_: None)

        def deliver(motion_ms, sensors_ms):
            for group, age in (("motion", motion_ms), ("sensors", sensors_ms)):
                item = state.groups[group]
                item.age_ms = age
                item.sampled_bridge_time_ms = state.bridge_time_ms - age
                item.quality = "fresh" if age <= 250 else "stale"
                item.reason = None if age <= 250 else "sample_too_old"
            accept(state, state.bridge_time_ms)

        deliver(motion_age, sensor_age)
        app.start("forward", repeat=True)
        await until(lambda: bool(moves(backend)))
        now[0] += elapsed / 1000
        # Let the actual in-flight watchdog inspect the recorded gap.
        await asyncio.sleep(0.11)
        assert app.drive is not None and not app.halt.is_set()
        assert app.blocked() == observations.STALE_OBSERVATIONS  # Not ready for a new step.
        # The bridge labels samples older than 250 ms stale even when they have a value.
        deliver(275, 360)
        assert app.drive is not None and not app.halt.is_set() and app.blocked()
        now[0] += 0.20  # Oldest input is now 560 ms old and no update has arrived.
        await until(lambda: app.drive is None)
        assert len(moves(backend)) == 1 and app.drive_status == "Stop confirmed by bridge"
        with pytest.raises(ValueError, match="stale"):
            app.start("forward")


async def test_late_walking_and_sonar_discovery_without_user_reconnect(socket_rig, tmp_path):
    async with socket_rig() as (url, core, backend):
        discovered = dict(core.info)
        await core.backend_event("connection", {**discovered, "locomotion": {}, "sonar": {}})
        app = Wanderer(url, tmp_path, faces=False, report=lambda _: None)
        app.observer = asyncio.create_task(app.watch())
        try:
            await until(lambda: app.ready)
            assert not app.can_move and not backend.sonar_calls
            generation = core.generation
            await core.backend_event("connection", discovered)
            await until(lambda: app.ready and app.can_move and app.blocked() is None)
            assert core.generation == generation
            assert len(backend.sonar_calls) == 1 and backend.sonar_calls[0]["enabled"]
            assert not moves(backend)
        finally:
            await app.close()


async def test_auto_drive_keeps_turn_direction_until_clear(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, _, _):
        forward = backend.sink

        # Changing heading swaps the clearer side until both sides see open space.
        async def samples(kind, data):
            if kind == "sample" and "sensors" in data["groups"]:
                phase = len(moves(backend))
                distances = [(0.4, 0.65), (0.65, 0.4), (0.7, 0.8), (0.65, 0.4)]
                for name, value in zip(("left", "right"), distances[min(phase, 3)], strict=True):
                    data["groups"]["sensors"]["readings"]["sonar." + name] = {
                        "value": value,
                        "quality": "measured",
                        "reason": None,
                    }
            await forward(kind, data)

        backend.sink = samples
        await until(lambda: app.observation and app.observation.ranges[0].distance == 0.4)
        app.start("auto", repeat=True)
        await until(lambda: len(moves(backend)) >= 4)
        app.stop()
        await app.join_drive()
        assert [call["payload"]["move"]["yaw"] for call in moves(backend)[:4]] == [
            -0.25,
            -0.25,
            0,
            0.25,
        ]


async def test_reconnect_can_reopen_ended_observer_and_preserves_unknown_stop(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, _, _):
        app.observer.cancel()
        await asyncio.gather(app.observer, return_exceptions=True)
        assert app.client is None and not app.ready
        app.mark_unknown("Previous walk outcome unknown")
        app.reconnect()
        await until(lambda: app.ready and app.blocked() is None)
        assert app.uncertain and "acknowledge" in app.status()
        assert not moves(backend)


async def test_auto_drive_stops_search_if_no_forward_path(wanderer_rig, monkeypatch):
    monkeypatch.setattr("wanderer.app.MAX_AVOIDANCE_TURNS", 3)
    async with wanderer_rig() as (app, _, backend, _, _):
        app.start("auto", repeat=True)
        await asyncio.wait_for(app.join_drive(), 5)
        assert len(moves(backend)) == 3
        assert "No clear forward path" in app.status()
        assert not app.uncertain


async def test_reconnect_interrupts_unfinished_observation_setup(wanderer_rig, monkeypatch):
    async with wanderer_rig() as (app, _, backend, _, _):
        entered = asyncio.Event()
        observe = app.observe_connection

        async def stalled_setup(stack):
            entered.set()
            await asyncio.Future()

        monkeypatch.setattr(app, "observe_connection", stalled_setup)
        app.reconnect()
        await asyncio.wait_for(entered.wait(), 5)
        monkeypatch.setattr(app, "observe_connection", observe)
        app.reconnect()
        await until(lambda: app.ready and app.blocked() is None)
        assert not moves(backend)


async def test_reconnect_during_walk_settles_move_before_new_session(wanderer_rig):
    async with wanderer_rig(duration=2) as (app, core, backend, _, _):
        old = app.client.session_id
        app.start("auto", repeat=True)
        await until(lambda: bool(moves(backend)))
        app.reconnect()
        await until(lambda: app.ready and app.client.session_id != old and app.blocked() is None)
        assert app.drive is None and not app.uncertain
        assert app.drive_status == "Stop confirmed by bridge"
        assert len(moves(backend)) == 1 and "locomotion" not in core.resources


@pytest.mark.parametrize("active_state", ["solitary", "interactive"])
async def test_startup_disables_only_life_and_never_starts_walking(
    socket_rig, tmp_path, active_state
):
    async with socket_rig(duration=0.5) as (url, _, backend):
        backend.autonomy_state["life_state"] = active_state
        before = dict(backend.autonomy_state)
        app = Wanderer(url, tmp_path, faces=False, report=lambda _: None)
        app.observer = asyncio.create_task(app.watch())
        try:
            await until(lambda: bool(backend.calls))
            with pytest.raises(ValueError, match="Autonomous Life"):
                app.start("forward")
            await until(lambda: app.ready and app.blocked() is None)
            assert backend.autonomy_state == {**before, "life_state": "disabled"}
            assert [call["action"] for call in backend.calls] == ["autonomy"]
            assert backend.calls[0]["payload"]["settings"] == {"life_state": "disabled"}
            app.reconnect()
            await until(lambda: app.ready and app.blocked() is None)
        finally:
            await app.close()
        assert [call["action"] for call in backend.calls] == ["autonomy"]
        assert backend.autonomy_state["life_state"] == "disabled"


async def test_startup_waits_for_life_discovery_and_respects_safeguard(socket_rig, tmp_path):
    async with socket_rig() as (url, _, backend):
        backend.autonomy_state["life_state"] = None
        app = Wanderer(url, tmp_path, faces=False, report=lambda _: None)
        app.observer = asyncio.create_task(app.watch())
        try:
            await until(lambda: app.ready and app.observation is not None)
            with pytest.raises(ValueError, match="Waiting for Autonomous Life"):
                app.start("forward")
            backend.autonomy_state["life_state"] = "safeguard"
            await until(lambda: "safeguard" in app.status())
            assert not backend.calls
            backend.autonomy_state["life_state"] = "solitary"
            await until(lambda: app.blocked() is None)
            assert [call["action"] for call in backend.calls] == ["autonomy"]
            backend.motion_state.update(awake=False, posture="Crouch", posture_family="Crouching")
            await until(lambda: "needs to stand" in app.status())
            assert len(backend.calls) == 1
            app.start("forward")
            await app.join_drive()
            assert [c["payload"].get("kind", c["action"]) for c in backend.calls[1:]] == [
                "wake",
                "posture",
                "walk",
            ]
            assert backend.motion_state["posture_family"] == "Standing"
        finally:
            await app.close()


async def test_failed_life_transition_blocks_driving_without_replaying(socket_rig, tmp_path):
    async with socket_rig() as (url, _, backend):
        backend.fail_next = "rejected"
        app = Wanderer(url, tmp_path, faces=False, report=lambda _: None)
        app.observer = asyncio.create_task(app.watch())
        try:
            await until(lambda: "Could not confirm" in app.status())
            with pytest.raises(ValueError, match="Could not confirm"):
                app.start("forward")
            app.reconnect()
            await until(lambda: app.ready and app.life_state == "solitary")
            assert "Could not confirm" in app.status()
            assert [call["action"] for call in backend.calls] == ["autonomy"]
        finally:
            await app.close()


async def test_stopping_during_wake_does_not_stand_or_walk(wanderer_rig):
    async with wanderer_rig(duration=1) as (app, _, backend, _, _):
        backend.motion_state.update(awake=False, posture="Crouch", posture_family="Crouching")
        await until(lambda: app.observation.needs_stand)
        app.start("auto", repeat=True)
        await until(lambda: any(c["payload"].get("kind") == "wake" for c in backend.calls))
        app.stop()
        await app.join_drive()
        assert not moves(backend)
        assert not any(c["payload"].get("kind") == "posture" for c in backend.calls)


async def test_stand_without_confirmed_standing_pose_does_not_walk(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, _, _):
        backend.motion_state.update(awake=True, posture="Sit", posture_family="Sitting")
        backend.posture_reached = False
        await until(lambda: app.observation.needs_stand)
        app.start("forward")
        await app.join_drive()
        assert [c["payload"].get("kind", c["action"]) for c in backend.calls] == ["posture"]


async def test_obstacle_seen_from_standing_prevents_first_step(wanderer_rig):
    async with wanderer_rig() as (app, _, backend, messages, _):
        backend.motion_state.update(awake=False, posture="Crouch", posture_family="Crouching")
        forward = backend.sink

        async def obstacle_after_stand(kind, data):
            if kind == "sample" and backend.motion_state["posture_family"] == "Standing":
                data["groups"]["sensors"]["readings"]["sonar.left"] = {
                    "value": 0.2,
                    "quality": "measured",
                    "reason": None,
                }
            await forward(kind, data)

        backend.sink = obstacle_after_stand
        await until(lambda: app.observation.needs_stand)
        app.start("auto", repeat=True)
        await app.join_drive()
        assert backend.motion_state["posture_family"] == "Standing"
        assert not moves(backend)
        assert "Obstacle within the stop threshold" in messages
