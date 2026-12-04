import asyncio
import copy
import math
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from .camera_frames import CAMERA_SIZES
from .contract import CONTACTS, PASSIVE_SENSORS
from .errors import BackendUnknown, BridgeError
from .fake_controls import FakeControls, FakeVelocityControls
from .lights import RGB_CHANNELS
from .playback import AudioSource
from .wav import SAMPLE_RATE

EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


class Backend(Protocol):
    instance: str | None

    async def start(self, sink: EventSink) -> None: ...
    async def close(self) -> None: ...
    async def speak(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def play_audio(
        self,
        operation_id: str,
        session_id: str,
        payload: dict[str, Any],
        source: AudioSource,
    ) -> dict[str, Any]: ...
    async def trajectory(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def motion_action(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def configure_autonomy(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def restore_autonomy(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def light_transition(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def behavior_page(self, cursor: str | None, limit: int) -> dict[str, Any]: ...
    async def installed_behaviors(self, names: set[str]) -> set[str]: ...
    async def behavior_run(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def configure_recognition(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def configure_sonar(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def configure_faces(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def configure_landmarks(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def configure_people(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def track_face(self, operation_id: str, session_id: str) -> dict[str, Any]: ...
    async def capture_image(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], bytes]: ...
    async def run_camera_feed(self, feed_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def camera_feed_released(self, feed_id: str) -> bool: ...
    async def latest_camera_frame(
        self, feed_id: str, payload: dict[str, Any], after: int
    ) -> tuple[dict[str, Any], bytes] | None: ...
    async def run_microphone_feed(self, operation_id: str, session_id: str) -> dict[str, Any]: ...
    async def microphone_blocks(
        self, operation_id: str, after: int
    ) -> list[tuple[dict[str, Any], bytes]]: ...
    async def joint_setpoint(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def joint_control_status(self, session_id: str, operation_id: str) -> dict[str, Any]: ...
    async def release_joint_controls(self, session_id: str) -> dict[str, Any]: ...
    async def velocity_setpoint(
        self, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def velocity_control_status(
        self, session_id: str, operation_id: str
    ) -> dict[str, Any]: ...
    async def release_velocity_controls(self, session_id: str) -> dict[str, Any]: ...
    async def stop(
        self,
        operation_id: str | None = None,
        session_id: str | None = None,
        *,
        motion_scope: str | None = None,
        operation_ids: list[str] | None = None,
    ) -> dict[str, Any]: ...
    async def fence(self, session_id: str) -> bool: ...
    async def diagnostics(self) -> dict[str, Any]: ...


class FakeBackend:
    """Deterministic service double behind the production core, never a physical robot."""

    speech_voices = {"default": "English", "fixture-japanese": "Japanese"}

    def __init__(self, duration: float = 0.1) -> None:
        self.instance: str | None = uuid.uuid4().hex
        self.duration = duration
        self.connected = True
        self.fail_next: str | None = None
        self.stop_confirmed = True
        self.fence_confirmed = True
        self.posture_reached = True
        self.calls: list[dict[str, Any]] = []
        self.autonomy_results: dict[str, dict[str, Any]] = {}
        self.light_results: dict[str, dict[str, Any]] = {}
        self.behavior_names = ["fixture/greet", "fixture/long"]
        self.running_behaviors: set[str] = set()
        self.controls = FakeControls(self)
        self.velocity_controls = FakeVelocityControls(self)
        self.active: dict[str, tuple[str, asyncio.Event]] = {}
        self.camera_feed_frame: tuple[dict[str, Any], bytes] | None = None
        self.camera_feed_id: str | None = None
        self.microphone_id: str | None = None
        self.audio_blocks: deque[tuple[dict[str, Any], bytes]] = deque(maxlen=8)
        self.motion_stop_ids: deque[str] = deque(maxlen=4096)
        self.revoked: set[str] = set()
        self.sink: EventSink | None = None
        self.samples_task: asyncio.Task | None = None
        self.touch = {item["id"]: False for item in CONTACTS}
        self.recognition: dict[str, Any] | None = None
        self.recognition_calls: list[dict[str, Any]] = []
        self.recognition_failure: str | None = None
        self.sonar: dict[str, Any] = {
            "producer_id": None,
            "revision": 0,
            "enabled": False,
            "status": "stopped",
            "reason": None,
        }
        self.sonar_ready_at = 0.0
        self.sonar_calls: list[dict[str, Any]] = []
        self.sonar_failure: str | None = None
        self.faces: dict[str, Any] | None = None
        self.landmarks: dict[str, Any] | None = None
        self.next_landmark = 0.0
        self.landmark_calls: list[dict[str, Any]] = []
        self.people: dict[str, Any] | None = None
        self.next_people = 0.0
        self.face_calls: list[dict[str, Any]] = []
        self.face_failure: str | None = None
        self.next_face = 0.0
        arms = ("ShoulderPitch", "ShoulderRoll", "ElbowYaw", "ElbowRoll", "Hand")
        self.chains = {
            "Head": ["HeadYaw", "HeadPitch"],
            "LArm": ["L" + joint for joint in arms],
            "RArm": ["R" + joint for joint in arms],
            "LLeg": ["LHipYawPitch"],
            "RLeg": ["RHipYawPitch"],
        }
        self.chains["Body"] = [name for members in self.chains.values() for name in members]
        self.joints = [
            {
                "name": name,
                "unit": "ratio" if name.endswith("Hand") else "rad",
                "minimum": 0.0 if name.endswith("Hand") else -1.0,
                "maximum": 1.0,
                "max_velocity": 1.0 if name.endswith("Hand") else 2.0,
                "chains": sorted(chain for chain, names in self.chains.items() if name in names),
                "coupled_with": ["RHipYawPitch" if name[0] == "L" else "LHipYawPitch"]
                if name.endswith("HipYawPitch")
                else [],
                "readable": True,
                "writable": True,
                "stiffness_supported": True,
                "reason": None,
            }
            for name in self.chains["Body"]
        ]
        self.speech_revision = 0
        self.joint_state = {
            field: dict.fromkeys(self.chains["Body"], value)
            for field, value in [("measured", 0.1), ("commanded", 0.2), ("stiffness", 0.5)]
        }
        self.sensor_catalog = copy.deepcopy(PASSIVE_SENSORS["fixed"])
        for name in self.chains["Body"]:
            item = dict(PASSIVE_SENSORS["joint_temperature"])
            item.update(id=item["id"].format(joint=name), label=item["label"].format(joint=name))
            self.sensor_catalog.append(item)
        self.sensor_readings = {}
        for item in self.sensor_catalog:
            item.pop("memory_keys")
            item["source"] = {"status": "available", "reason": None}
            self.sensor_readings[item["id"]] = {
                "value": True
                if item["value_type"] == "boolean"
                else 35.0
                if item["unit"] == "degC"
                else 0.5
                if item["unit"] == "kg"
                else 0.0,
                "reason": None,
            }
        self.motion_state: dict[str, Any] = {
            "awake": True,
            "posture": "StandInit",
            "posture_family": "Standing",
            "locomotion_active": False,
        }
        self.autonomy_state: dict[str, bool | str | None] = {
            "life_state": "solitary",
            **dict.fromkeys(
                [
                    "basic_awareness",
                    "background_movement",
                    "listening_movement",
                    "speaking_movement",
                    "autonomous_blinking",
                    "breathing",
                    "idle_posture",
                ],
                True,
            ),
            "awareness_running": None,
        }
        self.autonomy_catalog = {
            name: {
                "type": "string" if name == "life_state" else "boolean",
                "values": ["disabled", "solitary"] if name == "life_state" else [False, True],
                "status": "unavailable" if value is None else "available",
                "reason": "native_control_unavailable" if value is None else None,
                "mechanism": "fake" if value is not None else None,
            }
            for name, value in self.autonomy_state.items()
        }
        self.light_channels = {
            "eyes.left": dict.fromkeys(RGB_CHANNELS, 0.0),
            "eyes.right": dict.fromkeys(RGB_CHANNELS, 0.0),
            "ears.left": {"intensity": 0.0},
        }
        self.light_members = {
            "eyes": ("eyes.left", "eyes.right"),
            "eyes.left": ("eyes.left",),
            "eyes.right": ("eyes.right",),
            "ears": ("ears.left",),
            "ears.left": ("ears.left",),
        }
        self.light_catalog = [
            {
                "id": group,
                "mode": "mono" if group.startswith("ears") else "rgb",
                "resources": [f"lights.{group.split('.')[0]}+{leaf}" for leaf in members],
            }
            for group, members in self.light_members.items()
        ]

    async def start(self, sink: EventSink) -> None:
        self.sink = sink
        await self.connection(self.connected)
        self.samples_task = asyncio.create_task(self._samples())

    async def connection(self, connected: bool) -> None:
        if not connected:
            self.velocity_controls.invalidate()
            self.motion_state["locomotion_active"] = False
            if self.camera_feed_id is not None:
                self.active[self.camera_feed_id][1].set()
            if self.microphone_id is not None:
                self.active[self.microphone_id][1].set()
        self.connected = connected
        self.faces = None
        self.landmarks = None
        self.people = None
        self.motion_state["odometry"] = {
            "origin_id": uuid.uuid4().hex,
            "origin_reason": "connection_started",
            "frame": "odometry",
            "velocity_frame": "robot",
            "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0},
            "pose_reason": None,
            "velocity": {"x": 0.0, "y": 0.0, "yaw": 0.0},
            "velocity_reason": None,
            "pose_source": "joint_sensors",
            "velocity_source": "native_estimate",
        }
        self.sonar = {
            "producer_id": None,
            "revision": 0,
            "enabled": False,
            "status": "stopped",
            "reason": None,
        }
        if self.sink:
            await self.sink(
                "connection",
                {
                    "connection": "connected" if connected else "disconnected",
                    "agent_instance_id": self.instance,
                    "name": "Fake NAO",
                    "model": "simulated",
                    "naoqi_version": None,
                    "reason": None if connected else "injected_disconnect",
                    "speech": {
                        "activity_events": connected,
                        "available": connected,
                        "cancellable": True,
                        "languages": list(dict.fromkeys(self.speech_voices.values())),
                        "voices": list(self.speech_voices),
                        "default_language": "English",
                        "default_voice": "default",
                        "animated": {"available": True, "reason": None},
                    },
                    "touch_available": connected,
                    "touch_events": list(self.touch) if connected else [],
                    "sensor_catalog": copy.deepcopy(self.sensor_catalog),
                    "joints": self.joints,
                    "gestures_available": connected,
                    "chains": self.chains,
                    "postures": ["StandInit", "Sit", "Crouch"],
                    "autonomy": self.autonomy_catalog,
                    "lights": self.light_catalog,
                    "behaviors": {
                        "discovered": True,
                        "available": connected,
                        "events": connected,
                        "truncated": False,
                    },
                    "motion_events": {
                        "posture_fields": ["family", "posture"],
                        "fall_phases": ["fallen", "falling"],
                    },
                    "recognition": {
                        "available": connected,
                        "languages": ["English", "French"],
                        "default_language": "English",
                        "readiness_observed": True,
                        "max_vocabulary": 64,
                        "max_vocabulary_characters": 2048,
                    },
                    "sonar": {
                        "available": connected,
                        "reason": None if connected else "disconnected",
                        "sensor_ids": ["sonar.left", "sonar.right"],
                        "warmup_seconds": 0.5,
                        "reliable_range_m": [0.2, 0.8],
                        "estimated_beyond_m": 0.8,
                    },
                    "joint_controls": {
                        "available": connected,
                        "reason": None if connected else "disconnected",
                    },
                    "velocity_control": {
                        "available": connected,
                        "reason": None if connected else "disconnected",
                        "frame": "robot",
                        "max_ttl": 1.0,
                        "default_ttl": 0.5,
                        "max_translation_m_s": 0.10,
                        "max_rotation_rad_s": 0.40,
                    },
                    "microphone": connected,
                    "speaker_sample_rate_hz": 22050 if connected else None,
                    "cameras": [
                        {
                            "id": camera,
                            "frame": "camera." + camera,
                            "resolutions": sorted(CAMERA_SIZES),
                            "pixel_format": "rgb8",
                            "horizontal_fov_rad": 1.05,
                            "vertical_fov_rad": 0.83,
                        }
                        for camera in ("top", "bottom")
                        if connected
                    ],
                    "faces": {
                        "available": connected,
                        "camera": "top" if connected else None,
                        "rates_hz": [1, 2, 5] if connected else [],
                    },
                    "landmarks": {
                        "available": connected,
                        "camera": "top" if connected else None,
                        "rates_hz": [1, 2, 5] if connected else [],
                    },
                    "people": {
                        "available": connected,
                        "camera": None,
                        "rates_hz": [1, 2, 5] if connected else [],
                    },
                    "face_tracker": {
                        "available": connected,
                        "reason": None if connected else "not_connected",
                    },
                    "locomotion": {
                        "available": connected,
                        "reason": None if connected else "disconnected",
                        "max_translation_m": 1.0,
                        "max_rotation_rad": math.pi,
                        "minimum_speed": 0.0,
                        "default_speed": 0.3,
                        "speed_mapping": "default_step_frequency_fraction",
                        "hardware_verified": False,
                    },
                },
            )

    async def _samples(self) -> None:
        while True:
            if self.connected and self.sink:
                now = time.monotonic()
                if self.faces and now >= self.next_face:
                    await self.sample_face(now)
                if self.landmarks and now >= self.next_landmark:
                    self.next_landmark = now + 1 / self.landmarks["configuration"]["rate_hz"]
                    await self.sample_vision(now, "landmarks", self.landmarks)
                if self.people and now >= self.next_people:
                    self.next_people = now + 1 / self.people["configuration"]["rate_hz"]
                    await self.sample_vision(now, "people", self.people)
                if (
                    self.sonar["enabled"]
                    and self.sonar["status"] == "warming"
                    and now >= self.sonar_ready_at
                ):
                    self.sonar["status"] = "active"
                    await self.sink("sonar.state", dict(self.sonar))
                readings = copy.deepcopy(self.sensor_readings)
                for name, distance in [("sonar.left", 0.4), ("sonar.right", 1.2)]:
                    available = self.sonar["enabled"] and self.sonar["status"] == "active"
                    readings[name] = {
                        "value": distance if available else None,
                        "reason": None
                        if available
                        else "warming"
                        if self.sonar["enabled"]
                        else "producer_stopped",
                        "quality": ("measured" if distance <= 0.8 else "estimated")
                        if available
                        else "unavailable",
                    }
                await self.sink(
                    "sample",
                    {
                        "groups": {
                            "sensors": {
                                "touch": dict(self.touch),
                                "touch_unavailable": {},
                                "battery": {"charge": 76, "reason": None},
                                "readings": readings,
                                "_sonar": dict(self.sonar),
                            },
                            "joints": {key: dict(value) for key, value in self.joint_state.items()},
                            "motion": copy.deepcopy(self.motion_state),
                            "autonomy": {
                                "settings": dict(self.autonomy_state),
                                "unavailable": {
                                    name: "unsupported"
                                    for name, value in self.autonomy_state.items()
                                    if value is None
                                },
                            },
                            "lights": self.sample_lights() if self.light_catalog else None,
                        },
                        "started": now,
                        "finished": now,
                    },
                )
            await asyncio.sleep(0.1)

    async def touch_changed(self, sensor: str, pressed: bool) -> None:
        self.touch[sensor] = pressed
        if self.sink:
            await self.sink("touch.changed", {"sensor": sensor, "pressed": pressed})

    def sample_lights(self) -> dict[str, Any]:
        groups = {}
        for group, members in self.light_members.items():
            first = self.light_channels[members[0]]
            channels = {
                name: value
                if all(self.light_channels[member][name] == value for member in members)
                else None
                for name, value in first.items()
            }
            groups[group] = {
                "quality": "mixed" if None in channels.values() else "observed",
                "channels": channels,
            }
        return {"groups": groups}

    async def speak(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if (
            "voice" in payload
            and "language" in payload
            and self.speech_voices.get(payload["voice"]) != payload["language"]
        ):
            raise BridgeError(
                "unsupported", "Requested speech voice and language are incompatible", 422
            )
        animated = payload.get("animated", False)
        result = await self._execute(
            operation_id, session_id, payload, "animated_speech" if animated else "speech"
        )
        if animated:
            result["animated"] = True
            if result.get("cancelled") and result.get("dispatched") is not False:
                result["stop_confirmed"] = True
        return result

    async def speech_activity(self, active: bool, source: str = "bridge_possible") -> None:
        self.speech_revision += 1
        if self.connected and self.sink:
            await self.sink(
                "speech.activity",
                {"active": active, "source": source, "revision": self.speech_revision},
            )

    async def configure_sonar(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.sonar_calls.append(copy.deepcopy(payload))
        if self.sonar_failure == "unknown":
            raise BackendUnknown("Injected sonar uncertainty")
        if self.sonar_failure:
            raise BridgeError("unsupported", "Injected sonar rejection", 422)
        enabled = payload["enabled"]
        if enabled and not self.sonar["enabled"]:
            self.sonar_ready_at = time.monotonic() + 0.5
        self.sonar = {
            **payload,
            "status": ("warming" if time.monotonic() < self.sonar_ready_at else "active")
            if enabled
            else "stopped",
            "reason": None,
        }
        if self.sink:
            await self.sink("sonar.state", dict(self.sonar))
        return dict(self.sonar)

    async def configure_faces(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.face_calls.append(copy.deepcopy(payload))
        value = self.configure_vision(payload, self.face_failure)
        self.faces = value if value["configuration"] else None
        self.next_face = 0
        return value

    async def configure_landmarks(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.landmark_calls.append(copy.deepcopy(payload))
        value = self.configure_vision(payload)
        self.landmarks = value if value["configuration"] else None
        self.next_landmark = 0
        return value

    async def configure_people(self, payload: dict[str, Any]) -> dict[str, Any]:
        value = self.configure_vision(payload, auto_camera=True)
        self.people = value if value["configuration"] else None
        self.next_people = 0
        return value

    async def track_face(self, operation_id: str, session_id: str) -> dict[str, Any]:
        running = asyncio.create_task(
            self._execute(operation_id, session_id, {}, "face_track", delay=3600)
        )
        try:
            while not running.done() and operation_id not in self.active:
                await asyncio.sleep(0)
            for state in ("searching", "tracking", "lost"):
                if running.done() or self.sink is None or not self.connected:
                    break
                await self.sink("tracker.state", {"operation_id": operation_id, "state": state})
                await asyncio.wait({running}, timeout=0.12)
            result = await running
            if result.get("dispatched") is not False:
                result["head_hold"] = {"required": True, "confirmed": True}
            return result
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    def configure_vision(
        self, payload: dict[str, Any], failure: str | None = None, *, auto_camera: bool = False
    ) -> dict[str, Any]:
        if not self.connected or failure == "unknown":
            raise BackendUnknown("Detector acknowledgement lost")
        config = payload["configuration"]
        if config and (
            not auto_camera and config["camera"] not in ("top", None) or failure == "rejected"
        ):
            raise BridgeError(
                "unsupported", "Requested camera is not configured on the detector", 422
            )
        accepted = {**config, "camera": "top"} if config is not None and not auto_camera else config
        return {
            **payload,
            "configuration": accepted,
            "status": "active" if accepted else "stopped",
        }

    async def sample_face(self, now: float) -> None:
        if self.faces is not None:
            self.next_face = now + 1 / self.faces["configuration"]["rate_hz"]
            await self.sample_vision(now, "faces", self.faces)

    async def sample_vision(self, now: float, kind: str, detector: dict[str, Any]) -> None:
        if self.sink is None:
            return
        usecs = int((now % 1) * 1_000_000)
        camera = detector["configuration"]["camera"] or "top"
        detection = {
            "id": f"top-{int(now)}-{usecs}-0",
            "alpha_rad": -0.15,
            "beta_rad": 0.08,
            "width_rad": 0.4,
            "height_rad": 0.3,
        }
        if kind == "landmarks":
            detection.update(marker_id=84, heading_rad=0.2)
        if kind == "people":
            detection = {"id": "person-7", "alpha_rad": -0.15, "beta_rad": 0.05, "distance_m": 1.3}
        await self.sink(
            kind + ".detections",
            {
                "producer_id": detector["producer_id"],
                "revision": detector["revision"],
                "camera": camera,
                "frame": "camera." + camera,
                "source_time": {
                    "clock": "naoqi_camera",
                    "seconds": int(now),
                    "microseconds": usecs,
                },
                kind: [detection],
            },
        )

    async def configure_recognition(self, payload: dict[str, Any]) -> dict[str, Any]:
        import copy

        self.recognition_calls.append(copy.deepcopy(payload))
        await asyncio.sleep(0)
        if self.recognition_failure == "rejected":
            raise BridgeError("resource_busy", "Native recognizer is in use", 409)
        self.recognition = copy.deepcopy(payload)
        if self.recognition_failure == "unknown":
            raise BackendUnknown("Recognition acknowledgement lost")
        config = payload["configuration"]
        value = {
            **payload,
            "status": "stopped"
            if config is None
            else "paused"
            if config["paused"]
            else "listening",
            "reason": None,
        }
        if self.sink:
            await self.sink("recognition.state", value)
        return value

    async def recognized(self, hypotheses: list[dict[str, Any]]) -> None:
        value = self.recognition
        if self.sink and value and value["configuration"] and not value["configuration"]["paused"]:
            await self.sink(
                "recognition.words",
                {
                    "producer_id": value["producer_id"],
                    "revision": value["revision"],
                    "hypotheses": hypotheses,
                },
            )

    async def trajectory(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        gesture = payload.get("gesture")
        delay = 0.0
        if gesture is not None:
            required = gesture["required_posture"]
            measured = self.joint_state["measured"]
            if (
                self.motion_state["locomotion_active"] is not False
                or (required is not None and self.motion_state["posture"] != required)
                or any(
                    abs(measured[name] - start) > 0.1
                    for name, start in zip(payload["names"], gesture["measured_start"], strict=True)
                )
            ):
                raise BridgeError("precondition_failed", "The gesture starting pose changed", 409)
            delay = max(times[-1] for times in payload["times"])
        result = await self._execute(operation_id, session_id, payload, "trajectory", delay=delay)
        if (
            gesture is not None
            and result.get("cancelled")
            and result.get("dispatched") is not False
        ):
            result["stop_confirmed"] = True
        if not result.get("cancelled"):
            for name, points in zip(payload["names"], payload["angles"], strict=True):
                peers = [name, *next(j["coupled_with"] for j in self.joints if j["name"] == name)]
                for peer in peers:
                    self.joint_state["measured"][peer] = points[-1]
                    self.joint_state["commanded"][peer] = points[-1]
        return result

    async def motion_action(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if payload["kind"] == "walk":
            return await self._walk(operation_id, session_id, payload)
        result = await self._execute(operation_id, session_id, payload, payload["kind"])
        if result.get("cancelled"):
            return result
        kind = payload["kind"]
        if kind == "stiffness":
            for name, value in zip(payload["names"], payload["values"], strict=True):
                for peer in [
                    name,
                    *next(j["coupled_with"] for j in self.joints if j["name"] == name),
                ]:
                    self.joint_state["stiffness"][peer] = value
        elif kind in {"wake", "rest"}:
            awake = kind == "wake"
            self.motion_state["awake"] = awake
            self.joint_state["stiffness"] = dict.fromkeys(payload["names"], 1.0 if awake else 0.0)
            if not awake:
                self.motion_state.update(posture="Crouch", posture_family="Crouching")
        elif kind == "posture":
            result["reached"] = self.posture_reached
            if self.posture_reached:
                name = payload["name"]
                families = {"StandInit": "Standing", "Sit": "Sitting", "Crouch": "Crouching"}
                self.motion_state.update(posture=name, posture_family=families.get(name))
        return result

    async def _walk(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if self.motion_state["locomotion_active"]:
            raise BridgeError(
                "resource_busy",
                "Native locomotion already active",
                409,
                {"reason": "native_locomotion_active"},
            )
        odometry = self.motion_state["odometry"]
        self.motion_state["locomotion_active"] = True
        try:
            result = await self._execute(operation_id, session_id, payload, "walk")
            if not result.get("cancelled"):
                pose, move = odometry["pose"], payload["move"]
                c, s = math.cos(pose["yaw"]), math.sin(pose["yaw"])
                yaw = pose["yaw"] + move["yaw"]
                odometry["pose"] = {
                    "x": pose["x"] + c * move["x"] - s * move["y"],
                    "y": pose["y"] + s * move["x"] + c * move["y"],
                    "yaw": math.atan2(math.sin(yaw), math.cos(yaw)),
                }
                result["reached"] = True
            return result
        finally:
            self.motion_state["locomotion_active"] = False

    async def configure_autonomy(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._execute(operation_id, session_id, payload, "autonomy")
        settings = []
        for name, value in payload["settings"].items():
            before = self.autonomy_state[name]
            supported = self.autonomy_catalog[name][
                "status"
            ] == "available" and name not in payload.get("unavailable_settings", [])
            skipped = not supported or result.get("cancelled")
            if not skipped:
                self.autonomy_state[name] = value
            settings.append(
                {
                    "setting": name,
                    "requested": value,
                    "before": before,
                    "observed": self.autonomy_state[name],
                    "status": "skipped"
                    if skipped
                    else "unchanged"
                    if value == before
                    else "applied",
                    "reason": "unsupported"
                    if not supported
                    else "transition_stopped"
                    if skipped
                    else None,
                }
            )
        result = {
            **result,
            "settings": settings,
            "outcome": "cancelled" if result.get("cancelled") else "succeeded",
        }
        self.autonomy_results[operation_id] = result
        return result

    async def restore_autonomy(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._execute(operation_id, session_id, payload, "restore_autonomy")
        cancelled = result.get("cancelled", False)
        settings = []
        for name, entry in payload["settings"].items():
            current = self.autonomy_state[name]
            reason = (
                "restoration_stopped"
                if cancelled
                else "native_safeguard_active"
                if self.autonomy_state["life_state"] == "safeguard"
                else "unsupported"
                if self.autonomy_catalog[name]["status"] != "available"
                else "external_change"
                if current != entry["applied"]
                else None
            )
            if reason is None:
                self.autonomy_state[name] = entry["before"]
            settings.append(
                {
                    **entry,
                    "setting": name,
                    "observed": self.autonomy_state[name],
                    "status": "skipped" if reason else "restored",
                    "reason": reason,
                }
            )
        result = {
            **result,
            "outcome": "cancelled" if cancelled else "succeeded",
            "settings": settings,
        }
        self.autonomy_results[operation_id] = result
        return result

    async def light_transition(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._execute(
            operation_id, session_id, payload, "light_transition", delay=payload["duration"]
        )
        if not result.get("cancelled"):
            for member in self.light_members[payload["group"]]:
                self.light_channels[member] = dict(payload["channels"])
        self.light_results[operation_id] = result
        return result

    async def installed_behaviors(self, names: set[str]) -> set[str]:
        return names.intersection(self.behavior_names)

    async def behavior_page(self, cursor: str | None, limit: int) -> dict[str, Any]:
        if cursor is not None and cursor not in self.behavior_names:
            raise BridgeError("invalid_request", "Behavior cursor is invalid or expired")
        start = self.behavior_names.index(cursor) + 1 if cursor is not None else 0
        names = self.behavior_names[start : start + limit]
        return {
            "items": [{"name": name} for name in names],
            "next_cursor": names[-1] if start + limit < len(self.behavior_names) else None,
            "running": sorted(self.running_behaviors),
        }

    async def behavior_run(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        name = payload["name"]
        if name not in self.behavior_names:
            raise BridgeError("unsupported", f"Behavior is not installed: {name}", 422)
        if name in self.running_behaviors:
            raise BridgeError("resource_busy", "The native behavior is already running", 409)
        result = await self._execute(
            operation_id,
            session_id,
            payload,
            "behavior_run",
            delay=30.0 if name == "fixture/long" else 0,
        )
        return {**result, "name": name}

    async def play_audio(
        self,
        operation_id: str,
        session_id: str,
        payload: dict[str, Any],
        source: AudioSource,
    ) -> dict[str, Any]:
        result = await self._execute(
            operation_id, session_id, payload, "audio_playback", delay=payload["duration_seconds"]
        )
        return {
            **result,
            "sample_rate_hz": payload["sample_rate_hz"],
            "frames_submitted": 0
            if result.get("cancelled")
            else round(payload["sample_rate_hz"] * payload["duration_seconds"]),
        }

    async def _execute(
        self,
        operation_id: str,
        session_id: str,
        payload: dict[str, Any],
        action: str,
        *,
        delay: float = 0.0,
    ) -> dict[str, Any]:
        if not self.connected:
            raise BackendUnknown("Robot disconnected before dispatch could be established")
        if action == "restore_autonomy":
            if session_id not in self.revoked:
                raise BridgeError(
                    "session_invalid", "Session must be fenced before restoration", 409
                )
        elif session_id in self.revoked:
            raise BridgeError("session_invalid", "Agent rejected fenced session", 409)
        if operation_id in self.motion_stop_ids:
            return {"cancelled": True, "dispatched": False}
        self.calls.append(
            {
                "id": operation_id,
                "session_id": session_id,
                "payload": payload.copy(),
                "action": action,
            }
        )
        failure, self.fail_next = self.fail_next, None
        if failure == "unknown":
            self.active[operation_id] = (session_id, asyncio.Event())
            raise BackendUnknown("Injected lost dispatch acknowledgement")
        if failure == "rejected":
            raise BridgeError("unsupported", "Injected native rejection", 422)
        cancel = asyncio.Event()
        self.active[operation_id] = (session_id, cancel)
        behavior = payload["name"] if action == "behavior_run" else None
        speech = action in {"speech", "animated_speech"}
        if speech:
            await self.speech_activity(True)
        try:
            if behavior is not None:
                self.running_behaviors.add(behavior)
                if self.sink:
                    await self.sink("behavior.changed", {"running": sorted(self.running_behaviors)})
            try:
                await asyncio.wait_for(cancel.wait(), timeout=max(self.duration, delay))
                return {"cancelled": True}
            except TimeoutError:
                if not self.connected:
                    raise BackendUnknown("Robot disconnected during command") from None
                return {"backend": "fake", **({"spoken": True} if action == "speech" else {})}
        finally:
            self.active.pop(operation_id, None)
            if speech:
                await self.speech_activity(False)
            if behavior is not None:
                self.running_behaviors.discard(behavior)
                if self.sink:
                    await self.sink("behavior.changed", {"running": sorted(self.running_behaviors)})

    async def capture_image(
        self, operation_id: str, session_id: str, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], bytes]:
        started = time.monotonic()
        outcome = await self._execute(operation_id, session_id, payload, "camera_capture")
        if outcome.get("cancelled"):
            return outcome, b""
        return self.camera_image(payload, started)

    def camera_image(self, payload: dict[str, Any], started: float) -> tuple[dict[str, Any], bytes]:
        width, height = CAMERA_SIZES[payload["resolution"]]
        camera = payload["camera"]
        pixels = b"\x00\x80\xff" if camera == "top" else b"\xff\x10\x00"
        return {
            "camera": camera,
            "frame": "camera." + camera,
            "width": width,
            "height": height,
            "pixel_format": "rgb8",
            "source_time": None,
            "angular_bounds_rad": None,
            "acquisition_started": started,
            "acquisition_finished": time.monotonic(),
        }, pixels * (width * height)

    async def run_camera_feed(self, feed_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.connected:
            raise BackendUnknown("Robot disconnected before camera acquisition")
        if feed_id in self.motion_stop_ids:
            return {"cancelled": True, "dispatched": False}
        if self.camera_feed_id is not None:
            raise BridgeError("camera_busy", "Camera acquisition already running", 409)
        cancel = asyncio.Event()
        self.camera_feed_id = feed_id
        self.active[feed_id] = (feed_id, cancel)
        self.calls.append(
            {"id": feed_id, "session_id": feed_id, "payload": payload, "action": "camera_feed"}
        )
        sequence = 0
        try:
            while not cancel.is_set():
                sequence += 1
                metadata, pixels = self.camera_image(payload, time.monotonic())
                self.camera_feed_frame = ({**metadata, "sequence": sequence}, pixels)
                try:
                    await asyncio.wait_for(cancel.wait(), 1 / payload["frame_rate"])
                except TimeoutError:
                    continue
            return {"cancelled": True, "dispatched": True}
        finally:
            self.active.pop(feed_id, None)
            self.camera_feed_frame = None
            self.camera_feed_id = None

    async def camera_feed_released(self, feed_id: str) -> bool:
        return (
            self.connected
            and feed_id not in self.active
            and any(
                call["id"] == feed_id and call["action"] == "camera_feed" for call in self.calls
            )
        )

    async def latest_camera_frame(
        self, feed_id: str, payload: dict[str, Any], after: int
    ) -> tuple[dict[str, Any], bytes] | None:
        if not self.connected:
            raise BackendUnknown("Camera connection changed during acquisition")
        latest = self.camera_feed_frame
        if feed_id != self.camera_feed_id or latest is None or latest[0]["sequence"] <= after:
            return None
        return latest

    async def run_microphone_feed(self, operation_id: str, session_id: str) -> dict[str, Any]:
        if not self.connected:
            raise BackendUnknown("Robot disconnected before audio acquisition")
        if operation_id in self.motion_stop_ids or session_id in self.revoked:
            return {"cancelled": True, "dispatched": False}
        if self.microphone_id is not None:
            raise BridgeError("resource_busy", "Microphone acquisition is already running", 409)
        cancel = asyncio.Event()
        self.microphone_id = operation_id
        self.active[operation_id] = (session_id, cancel)
        self.calls.append(
            {"id": operation_id, "session_id": session_id, "action": "microphone_feed"}
        )
        sequence = 0
        frames = SAMPLE_RATE // 20
        pcm = b"\x00\x00\x01\x00\xff\x7f\x00\x80" * (frames // 4)
        try:
            while not cancel.is_set():
                sequence += 1
                seconds, microseconds = divmod((sequence - 1) * 50000, 1000000)
                stamp = {"seconds": seconds, "microseconds": microseconds}
                self.audio_blocks.append(
                    (
                        {
                            "frames": frames,
                            "received": time.monotonic(),
                            "sequence": sequence,
                            "source_time": stamp,
                        },
                        pcm,
                    )
                )
                try:
                    await asyncio.wait_for(cancel.wait(), 0.05)
                except TimeoutError:
                    continue
            return {"cancelled": True, "dispatched": True}
        finally:
            self.active.pop(operation_id, None)
            self.audio_blocks.clear()
            self.microphone_id = None

    async def microphone_blocks(
        self, operation_id: str, after: int
    ) -> list[tuple[dict[str, Any], bytes]]:
        if not self.connected:
            raise BackendUnknown("Microphone connection changed during acquisition")
        if operation_id != self.microphone_id:
            return []
        return [
            (metadata, pcm) for metadata, pcm in self.audio_blocks if metadata["sequence"] > after
        ]

    async def stop(
        self,
        operation_id: str | None = None,
        session_id: str | None = None,
        *,
        motion_scope: str | None = None,
        operation_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        controls = (
            {}
            if motion_scope == "locomotion"
            else await self.controls.stop(operation_id, session_id)
        )
        velocity_ids = {
            oid for oid, record in self.velocity_controls.records.items() if not record["released"]
        } | set(operation_ids or [])
        if operation_id is not None:
            velocity_ids.add(operation_id)
        velocity = {
            oid: record
            for oid, record in (await self.velocity_controls.stop(operation_id, session_id)).items()
            if oid in velocity_ids
        }
        selected = (
            {
                call["id"]
                for call in self.calls
                if (
                    call["action"] == "walk"
                    if motion_scope == "locomotion"
                    else call["action"]
                    not in {
                        "speech",
                        "camera_capture",
                        "camera_feed",
                        "microphone_feed",
                        "audio_playback",
                        "light_transition",
                    }
                )
            }
            if motion_scope
            else set()
        )
        matched = [
            key
            for key, (owner, _) in self.active.items()
            if (operation_id is None or key == operation_id)
            and (session_id is None or owner == session_id)
            and (motion_scope is None or key in selected)
        ]
        confirmed = self.connected and self.stop_confirmed
        velocity_clear = all(record["released"] for record in velocity.values())
        scope_result = (
            {
                "locomotion_confirmed": confirmed and velocity_clear,
                "joint_stop_confirmed": confirmed
                if motion_scope == "all" and velocity_clear
                else None,
            }
            if motion_scope
            else {}
        )
        if not self.connected or not self.stop_confirmed:
            return {
                "confirmed_ids": [],
                "unresolved_ids": list(
                    set(
                        matched
                        + list(controls)
                        + list(velocity)
                        + ([operation_id] if operation_id else [])
                    )
                ),
                "controls": controls,
                "velocity_controls": velocity,
                **scope_result,
            }
        if operation_ids:
            self.motion_stop_ids.extend(operation_ids or [])
        if operation_id:
            self.motion_stop_ids.append(operation_id)
        deferred = {
            call["id"]
            for call in self.calls
            if call["action"] == "light_transition" and call["id"] in matched
        }
        for key in matched:
            if key not in deferred:
                self.active[key][1].set()
        behavior_stops = {
            call["id"]: {
                "name": call["payload"]["name"],
                "cancelled": True,
                "stop_confirmed": True,
                "backend": "fake",
            }
            for call in self.calls
            if call["id"] in matched and call["action"] == "behavior_run"
        }
        tracker_stops = {
            call["id"]: {
                "cancelled": True,
                "dispatched": True,
                "head_hold": {"required": True, "confirmed": True},
            }
            for call in self.calls
            if call["id"] in matched and call["action"] == "face_track"
        }
        outcomes = {
            **self.autonomy_results,
            **self.light_results,
            **behavior_stops,
            **tracker_stops,
        }
        completed = [
            key
            for key in outcomes
            if (operation_id is None or key == operation_id)
            and (motion_scope is None or key in selected)
            and (
                session_id is None
                or any(
                    call["id"] == key and call["session_id"] == session_id for call in self.calls
                )
            )
        ]
        unresolved = {
            oid for oid, value in {**controls, **velocity}.items() if not value["released"]
        } | deferred
        return {
            "confirmed_ids": list(
                set(
                    matched
                    + completed
                    + list(controls)
                    + list(velocity)
                    + (operation_ids or [])
                    + ([operation_id] if operation_id else [])
                )
                - unresolved
            ),
            "unresolved_ids": list(unresolved),
            "controls": controls,
            "velocity_controls": velocity,
            "results": {key: outcomes[key] for key in completed},
            **scope_result,
        }

    async def joint_setpoint(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["operation_id"] in self.motion_stop_ids:
            raise BridgeError("control_ended", "Control was stopped before dispatch", 409)
        return await self.controls.submit(session_id, payload)

    async def joint_control_status(self, session_id: str, operation_id: str) -> dict[str, Any]:
        return await self.controls.status(session_id, operation_id)

    async def release_joint_controls(self, session_id: str) -> dict[str, Any]:
        return await self.controls.release(session_id)

    async def velocity_setpoint(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["operation_id"] in self.motion_stop_ids:
            raise BridgeError("control_ended", "Velocity was stopped before dispatch", 409)
        return await self.velocity_controls.submit(session_id, payload)

    async def velocity_control_status(self, session_id: str, operation_id: str) -> dict[str, Any]:
        return await self.velocity_controls.status(session_id, operation_id)

    async def release_velocity_controls(self, session_id: str) -> dict[str, Any]:
        return await self.velocity_controls.release(session_id)

    async def fence(self, session_id: str) -> bool:
        if not self.connected or not self.fence_confirmed:
            return False
        self.revoked.add(session_id)
        return True

    async def diagnostics(self) -> dict[str, Any]:
        return {"backend": "fake", "connected": self.connected, "inflight": list(self.active)}

    async def close(self) -> None:
        await self.controls.close()
        await self.velocity_controls.close()
        if self.samples_task:
            self.samples_task.cancel()
            await asyncio.gather(self.samples_task, return_exceptions=True)
        for _, event in self.active.values():
            event.set()
