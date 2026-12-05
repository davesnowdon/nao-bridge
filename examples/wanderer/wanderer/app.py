import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from nao_bridge_client import (
    AmbiguousRequest,
    AsyncNao,
    AsyncOperation,
    AsyncSubscription,
    BridgeError,
    Event,
    OperationCancelled,
    OperationFailed,
    ProtocolError,
    State,
    StreamNotice,
    VisionDetections,
)
from nao_bridge_client.models import AutonomyProfile, Capabilities

from .observations import (
    BUMPER_IDS,
    STALE_OBSERVATIONS,
    START_MAX_AGE_MS,
    STEPS,
    LocalMap,
    Observation,
    choose_step,
)

MAX_AVOIDANCE_TURNS = 12


class Wanderer:
    def __init__(
        self,
        url: str,
        photos: Path,
        *,
        faces: bool = True,
        report: Callable[[str], None] = print,
    ) -> None:
        self.url, self.photos, self.faces, self.report = url, photos, faces, report
        self.map = LocalMap()
        self.observation: Observation | None = None
        self.state_changed = asyncio.Event()
        self.halt = asyncio.Event()
        self.halt.set()
        self.reconnect_requested = asyncio.Event()
        self.client: AsyncNao | None = None
        self.operation: AsyncOperation | None = None
        self.drive: asyncio.Task | None = None
        self.observer: asyncio.Task | None = None
        self.identity: tuple[str, int] | None = None
        self.face_id: str | None = None
        self.ready = False
        self.can_move = self.can_capture = self.can_record_video = False
        self.pressed_bumpers: set[str] = set()
        self.uncertain = False
        self.drive_status = "idle"
        self.preparing = False
        self.last_face: VisionDetections | None = None
        self.life_state: str | None = None
        self.can_disable_life = False
        self.life_attempt: tuple[str, int] | None = None
        self.life_task: asyncio.Task[None] | None = None
        self.life_error: str | None = None

    async def watch(self) -> None:
        while True:
            try:
                await self.watch_connection()
            except (BridgeError, TimeoutError) as error:
                self.report(f"Observations interrupted: {error}")
            await asyncio.sleep(0.5)

    async def watch_connection(self) -> None:
        self.reconnect_requested.clear()
        async with AsyncExitStack() as stack:
            observing = asyncio.create_task(self.observe_connection(stack))
            reconnect = asyncio.create_task(self.reconnect_requested.wait())
            try:
                completed, _ = await asyncio.wait(
                    [observing, reconnect], return_when=asyncio.FIRST_COMPLETED
                )
                if observing in completed:
                    await observing
            finally:
                observing.cancel()
                reconnect.cancel()
                await asyncio.gather(observing, reconnect, return_exceptions=True)
                self.ready = False
                self.stop("Observation connection ended")
                await self.join_drive()
                if self.life_task is not None:
                    await self.life_task
                    self.life_task = None
                self.life_state = None
                self.observation = self.client = self.identity = self.face_id = None
                self.pressed_bumpers.clear()
                self.can_move = self.can_capture = self.can_record_video = False
                self.state_changed.set()

    async def observe_connection(self, stack: AsyncExitStack) -> None:
        client = await stack.enter_async_context(AsyncNao(self.url, timeout=3, cleanup_timeout=3))
        robot = await client.robot.info()
        if robot.connection != "connected":
            return
        self.client = client
        self.identity = (robot.bridge_instance_id, robot.connection_generation)
        if self.identity != self.life_attempt:
            self.life_error = None
        caps = await client.robot.capabilities()
        features = self.apply_capabilities(caps)
        if "sensors.observers" in features:
            try:
                await stack.enter_async_context(await client.sensors.observe(["sonar"]))
            except BridgeError as error:
                self.report(f"Sonar observer unavailable: {error}")
        if self.faces and "vision.observers" in features:
            try:
                observer = await stack.enter_async_context(await client.vision.observe())
                self.face_id = observer.id
            except BridgeError as error:
                self.report(f"Face observer unavailable: {error}")
        subscription = await stack.enter_async_context(
            await client.events.subscribe(
                events=[
                    "touch.changed",
                    "vision.detections",
                    "vision.observer_changed",
                    "robot.connection_changed",
                    "robot.capabilities_changed",
                    "motion.fall_changed",
                ],
                samples=[{"groups": ["motion", "sensors", "autonomy"], "rate_hz": 10}],
                allow_lower_rate=True,
            )
        )
        self.report(f"Observing {robot.name or robot.robot_id} ({robot.backend}). Drive is idle.")
        await self.read_stream(subscription, client, features)

    def apply_capabilities(self, caps: Capabilities) -> set[str]:
        features = {name for name, value in caps.features.items() if value.status == "available"}
        life = caps.autonomy.get("life_state")
        self.can_disable_life = life is not None and life.status == "available"
        self.can_move = "motion.moves" in features
        self.can_capture = "vision.captures" in features
        self.can_record_video = "recordings.camera" in features
        if not self.can_move:
            self.stop("Walking is unavailable")
        return features

    async def read_stream(
        self, subscription: AsyncSubscription, client: AsyncNao, initial_features: set[str]
    ) -> None:
        observer_features = {"sensors.observers"}
        if self.faces:
            observer_features.add("vision.observers")

        async for event in subscription:
            if self.event(event):
                return
            if event.type in {"stream.ready", "robot.capabilities_changed"}:
                # Reading after stream attachment also covers changes during session setup.
                caps = (
                    await client.robot.capabilities()
                    if event.type == "stream.ready"
                    else Capabilities.model_validate(event.data)
                )
                features = self.apply_capabilities(caps)
                if (features ^ initial_features) & observer_features:
                    return  # Reopen the observer set for the discovered producers.

    def reconnect(self) -> None:
        self.ready = False
        self.stop("Reconnecting observations")
        self.report("Reopening observations. Drive will stay idle.")
        if self.observer is None or self.observer.done():
            if (
                self.observer
                and not self.observer.cancelled()
                and (error := self.observer.exception())
            ):
                self.report(f"Previous observer ended: {error}")
            self.observer = asyncio.create_task(self.watch())
        else:
            self.reconnect_requested.set()

    def event(self, event: Event | StreamNotice) -> bool:
        if isinstance(event, StreamNotice):
            self.ready = False
            self.life_state = None
            self.observation = None
            self.pressed_bumpers.clear()
            self.stop("Event stream gap")
            return False
        if (event.bridge_instance_id, event.connection_generation) != self.identity:
            return True
        if event.type == "robot.connection_changed" and event.data["connection"] != "connected":
            return True
        if event.type == "stream.ready":
            self.ready = True
        elif event.type == "stream.reset":
            self.life_state = None
            self.observation = None
            self.stop("Event stream reset")
        elif event.type == "state.sample":
            self.accept(State.model_validate(event.data["state"]), event.bridge_time_ms)
        elif event.type == "touch.changed":
            sensor = event.data["sensor"]
            if sensor in BUMPER_IDS:
                if event.data["pressed"] is True:
                    self.pressed_bumpers.add(sensor)
                    self.stop("Foot bumper pressed")
                else:
                    self.pressed_bumpers.discard(sensor)
        elif event.type == "motion.fall_changed":
            self.stop(f"Robot reported {event.data['phase']}")
        elif event.type == "vision.detections":
            detection = VisionDetections.model_validate(event.data)
            if detection.observer_id == self.face_id and detection.faces:
                self.last_face = detection
                self.stop(f"Face detected in {detection.frame}")
        elif (
            event.type == "vision.observer_changed"
            and event.data["id"] == self.face_id
            and event.data["status"] in {"unknown", "failed"}
        ):
            self.report("Face observation is unavailable")
        return False

    def accept(self, state: State, sent_at_ms: float) -> None:
        if (state.bridge_instance_id, state.connection_generation) != self.identity:
            self.stop("Observation identity changed")
            return
        observation = Observation.from_state(state, sent_at_ms)
        if self.map.add(observation):
            self.stop("Odometry origin changed")
            self.report("Map and path reset for the new odometry origin.")
        self.observation = observation
        autonomy = state.groups.get("autonomy")
        if autonomy is not None and autonomy.quality == "fresh":
            self.life_state = (autonomy.value or {}).get("settings", {}).get("life_state")
            if (
                self.life_state in {"solitary", "interactive"}
                and self.can_disable_life
                and self.identity != self.life_attempt
                and self.client is not None
                and self.drive is None
                and not self.uncertain
                and observation.group_quality[0] == "fresh"
                and observation.moving is False
            ):
                self.life_attempt = self.identity
                self.report("Disabling Autonomous Life. NAO may crouch and relax its motors.")
                self.life_task = asyncio.create_task(self.disable_life(self.client))
        elif autonomy is not None and autonomy.quality == "unavailable":
            self.life_state = None
        if reason := self.blocked(during_move=self.drive is not None, preparing=self.preparing):
            self.stop(reason)
        self.state_changed.set()

    async def disable_life(self, client: AsyncNao) -> None:
        try:
            await client.autonomy.configure({"life_state": "disabled"}, timeout=25)
        except (BridgeError, TimeoutError) as error:
            self.life_error = (
                f"Could not confirm Autonomous Life was disabled ({error}). "
                "Inspect before using prepare"
            )
            self.report(self.life_error)
        else:
            self.report(
                "Autonomous Life disabled. Use step or start when ready for NAO to stand and drive."
            )

    def status(self) -> str:
        readiness = self.blocked()
        if not self.ready:
            readiness = "Awaiting event continuity"
        elif not self.can_move:
            readiness = "Waiting for the bridge to discover walking support"
        if self.uncertain:
            readiness = "Stop outcome unknown. Inspect the robot, then use acknowledge when idle"
        return f"{self.drive_status}. {readiness or 'Ready for an explicit drive command'}."

    def blocked(self, *, during_move: bool = False, preparing: bool = False) -> str | None:
        if self.life_task is not None and not self.life_task.done():
            return "Disabling Autonomous Life"
        if self.life_error:
            return self.life_error
        if self.life_state == "safeguard":
            return "Autonomous Life is in safeguard"
        if self.life_state is None:
            return "Waiting for Autonomous Life state"
        if self.life_state != "disabled":
            if not self.can_disable_life:
                return "Waiting for the bridge to discover Autonomous Life control"
            return "Autonomous Life is active. Driving requires Life to be disabled"
        if self.pressed_bumpers:
            return "Foot bumper pressed"
        return (
            self.observation.blocked(during_move=during_move, preparing=preparing)
            if self.observation
            else "Awaiting fresh observations"
        )

    def start(self, direction: str, *, repeat: bool = False) -> None:
        if direction != "auto" and direction not in STEPS:
            raise ValueError("Unknown step direction")
        if self.drive is not None:
            raise ValueError("A drive command is already active")
        if self.uncertain:
            raise ValueError("Acknowledge the stop outcome after inspecting the robot")
        if self.client is None or not self.ready or not self.can_move:
            raise ValueError("The bridge is still establishing motion and observation availability")
        observation = self.observation
        preparing = observation is not None and observation.needs_stand
        reason = self.blocked(preparing=preparing)
        if reason:
            raise ValueError(reason)
        if observation is None or observation.moving is not False:
            raise ValueError("Awaiting an idle locomotion observation")
        self.preparing = preparing
        self.halt.clear()
        self.drive = asyncio.create_task(self.run_drive(self.client, direction, repeat))

    def stop(self, reason: str = "User stop requested") -> None:
        if not self.halt.is_set():
            if reason == STALE_OBSERVATIONS and self.observation:
                reason = f"{reason} ({self.observation.freshness_details()})"
            self.report(reason)
            self.halt.set()
        self.state_changed.set()

    def acknowledge(self) -> None:
        sample = self.observation
        if (
            self.drive is not None
            or not self.ready
            or sample is None
            or sample.moving is not False
            or sample.group_quality[0] != "fresh"
            or not sample.within_age_limit(START_MAX_AGE_MS)
        ):
            raise ValueError("Wait for fresh idle locomotion before acknowledging")
        self.uncertain = False
        self.drive_status = "Stop acknowledged. Drive is idle"

    async def run_drive(self, client: AsyncNao, direction: str, repeat: bool) -> None:
        avoidance_direction = None
        consecutive_turns = 0
        try:
            if self.preparing:
                if not await self.prepare_standing(client):
                    return
                self.preparing = False
            while not self.halt.is_set():
                observation = self.observation
                if observation is None or self.blocked() or observation.moving is not False:
                    self.stop("Drive needs fresh, idle observations")
                    break
                chosen = choose_step(observation) if direction == "auto" else direction
                if direction == "auto" and chosen != "forward":
                    if consecutive_turns >= MAX_AVOIDANCE_TURNS:
                        self.drive_status = "No clear forward path after repeated turns"
                        self.stop(self.drive_status)
                        break
                    avoidance_direction = avoidance_direction or chosen
                    chosen = avoidance_direction
                    consecutive_turns += 1
                else:
                    avoidance_direction = None
                    consecutive_turns = 0
                if not await self.move(client, chosen) or not repeat or self.halt.is_set():
                    break
                latest = self.observation
                stamp = latest.pose.at_ms if latest and latest.pose else -1
                if not await self.next_idle_pose(stamp):
                    self.stop("No fresh idle pose after movement")
                    break
        finally:
            self.halt.set()
            if self.preparing and self.drive_status in {"Waking NAO", "Standing NAO"}:
                self.drive_status = "Drive idle after preparation stopped"
            self.preparing = False
            self.operation = self.drive = None

    async def prepare_standing(self, client: AsyncNao) -> bool:
        observation = self.observation
        if observation is None or self.halt.is_set():
            return False
        if reason := self.blocked(preparing=True):
            self.stop(reason)
            return False
        if observation.awake is False:
            self.drive_status = "Waking NAO"
            self.report(self.drive_status)
            if not await self.perform(client.motion.wake(wait=False), "Wake", timeout=25):
                return False
        if self.halt.is_set():
            return False
        if reason := self.blocked(preparing=True):
            self.stop(reason)
            return False
        self.drive_status = "Standing NAO"
        self.report(self.drive_status)
        if not await self.perform(client.motion.stand(wait=False), "Stand", timeout=25):
            return False
        # Require new motion and sonar samples after the posture operation settles.
        latest = self.observation
        if latest and await self.next_idle_pose(latest.sample_bridge_time_ms, fresh_sensors=True):
            return True
        if not self.halt.is_set():
            self.stop(self.blocked() or "No fresh standing pose and sonar after standing")
        return False

    async def next_idle_pose(self, after_ms: float, *, fresh_sensors: bool = False) -> bool:
        try:
            async with asyncio.timeout(1.5):
                while not self.halt.is_set():
                    observation = self.observation
                    if (
                        observation
                        and observation.pose
                        and observation.pose.at_ms > after_ms
                        and (not fresh_sensors or (observation.sensor_time_ms or 0) > after_ms)
                        and observation.moving is False
                        and self.blocked() is None
                    ):
                        return True
                    self.state_changed.clear()
                    await self.state_changed.wait()
        except TimeoutError:
            pass
        return False

    async def move(self, client: AsyncNao, direction: str) -> bool:
        step = STEPS[direction]
        self.drive_status = f"Moving {direction}"
        self.report(self.drive_status)
        if not await self.perform(
            client.motion.move(x=step.x, y=step.y, yaw=step.yaw, wait=False), "Move", timeout=8
        ):
            return False
        self.drive_status = f"Completed {direction}"
        self.report(self.drive_status)
        return True

    async def perform(
        self, request: Awaitable[AsyncOperation], action: str, *, timeout: float
    ) -> bool:
        try:
            operation = await request
        except (AmbiguousRequest, ProtocolError):
            self.mark_unknown(f"{action} acceptance unknown")
            return False
        except BridgeError as error:
            self.report(f"{action} rejected: {error}")
            self.drive_status = f"{action} rejected"
            return False
        self.operation = operation
        waiting = asyncio.create_task(operation.wait(timeout=timeout, observe=False))
        try:
            while not waiting.done():
                reason = self.blocked(during_move=True, preparing=self.preparing)
                if reason:
                    self.stop(reason)
                if self.halt.is_set():
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)
                    await self.cancel(operation, action)
                    return False
                await asyncio.wait([waiting], timeout=0.05)
            await waiting
        except OperationCancelled:
            self.drive_status = f"{action} cancelled by bridge"
            self.report(self.drive_status)
            return False
        except OperationFailed as error:
            self.drive_status = f"{action} failed"
            self.report(f"{self.drive_status}: {error}")
            return False
        except (BridgeError, TimeoutError):
            self.stop(f"{action} outcome requires reconciliation")
            await self.cancel(operation, action)
            return False
        finally:
            if not waiting.done():
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
        return True

    async def cancel(self, operation: AsyncOperation, action: str) -> None:
        try:
            await operation.cancel(wait=False)
            await operation.wait(timeout=3, observe=False)
        except OperationCancelled:
            self.drive_status = "Stop confirmed by bridge"
            self.report(self.drive_status)
        except (BridgeError, TimeoutError) as error:
            self.mark_unknown(f"Stop outcome unknown: {error}")
        else:
            self.drive_status = f"{action} had already completed"
            self.report(self.drive_status)

    def mark_unknown(self, message: str) -> None:
        self.uncertain = True
        self.drive_status = message
        self.report(message)

    async def manual_profile(self) -> AutonomyProfile:
        if self.client is None or not self.ready:
            raise ValueError("Awaiting an observation connection")
        catalog = await self.client.autonomy.profiles()
        for profile in catalog.items:
            if profile.name == "manual":
                return profile
        raise ValueError("The manual autonomy profile is unavailable")

    async def prepare(self, *, allow_partial: bool = False) -> AsyncOperation:
        if self.client is None or not self.ready or self.uncertain:
            raise ValueError("Wait for a ready connection and resolve any unknown drive outcome")
        if self.drive is not None:
            raise ValueError("Stop the drive before applying the manual profile")
        if self.life_task is not None and not self.life_task.done():
            raise ValueError("Wait for Autonomous Life to finish disabling")
        operation = await self.client.autonomy.apply(
            "manual", allow_partial=allow_partial, timeout=25
        )
        self.life_error = None
        return operation

    async def photo(self, camera: str | None = None) -> Path:
        if self.client is None or not self.ready or not self.can_capture:
            raise ValueError("Camera capture is unavailable")
        if self.drive is not None:
            raise ValueError("Stop the drive before requesting a still")
        client = self.client
        identity = self.map.identity
        result = (await client.vision.capture(camera, timeout=7)).data.result
        if not result:
            raise ValueError("Capture returned no asset")
        capture = result["capture"]
        window = capture["acquisition"]
        midpoint = (window["started_bridge_time_ms"] + window["finished_bridge_time_ms"]) / 2
        pose = (
            self.map.nearest(
                capture["bridge_instance_id"], capture["connection_generation"], midpoint
            )
            if self.map.identity == identity
            else None
        )
        self.photos.mkdir(parents=True, exist_ok=True)
        path = self.photos / f"{uuid4().hex}.png"
        asset = await client.assets.download(result["asset_id"], path)
        data = {
            "camera": capture,
            "asset_id": asset.id,
            "sha256": asset.sha256,
            "pose": asdict(pose) if pose else None,
            "pose_offset_ms": round(pose.at_ms - midpoint, 3) if pose else None,
        }
        path.with_suffix(".json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    async def video(self, duration: int = 3) -> Path:
        if not 1 <= duration <= 10:
            raise ValueError("Choose a whole number of seconds from 1 to 10")
        if self.client is None or not self.ready or not self.can_record_video:
            raise ValueError("Camera recording is unavailable")
        if self.drive is not None:
            raise ValueError("Stop the drive before recording a clip")
        client = self.client
        async with await client.recordings.camera(duration=duration) as recording:
            await recording.wait(timeout=duration + 5)
            if not recording.asset_id:
                raise ValueError("Camera recording returned no finalized asset")
            self.photos.mkdir(parents=True, exist_ok=True)
            path = self.photos / f"{uuid4().hex}.avi"
            await client.assets.download(recording.asset_id, path)
        return path

    async def join_drive(self) -> None:
        if self.drive is not None:
            await self.drive

    async def close(self) -> None:
        self.stop("Closing Wanderer")
        await self.join_drive()
        if self.observer is not None:
            self.observer.cancel()
            await asyncio.gather(self.observer, return_exceptions=True)
