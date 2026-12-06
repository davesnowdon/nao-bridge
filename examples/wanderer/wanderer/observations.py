import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from nao_bridge_client import Odometry, State
from nao_bridge_client.models import StateGroup

START_MAX_AGE_MS = 350
MOVE_MAX_AGE_MS = 550
STALE_OBSERVATIONS = "Odometry or sensor observations are stale"
NEAR_M = 0.30
CAUTION_M = 0.55
CELL_M = 0.1
BUMPER_IDS = ("bumper.left", "bumper.right")
SONAR_IDS = ("sonar.left", "sonar.right")


@dataclass(frozen=True)
class Pose:
    bridge: str
    generation: int
    origin: str
    at_ms: float
    x: float
    y: float
    yaw: float

    @property
    def identity(self) -> tuple[str, int, str]:
        return self.bridge, self.generation, self.origin


@dataclass(frozen=True)
class Range:
    distance: float | None
    quality: str

    @property
    def usable(self) -> bool:
        return self.distance is not None and self.quality in {"measured", "estimated"}

    @property
    def near(self) -> bool:
        return self.quality == "too_close" or (
            self.distance is not None and self.distance <= NEAR_M
        )


@dataclass(frozen=True)
class Observation:
    pose: Pose | None
    ranges: tuple[Range, Range]
    sensor_time_ms: float | None
    bumpers: tuple[bool | None, bool | None]
    grounded: bool | None
    moving: bool | None
    awake: bool | None
    posture_family: str | None
    oldest_sample_at: float
    received_at: float
    sample_bridge_time_ms: float
    bridge_queue_ms: float
    group_ages_ms: tuple[float | None, float | None]
    group_quality: tuple[str, str]

    @classmethod
    def from_state(cls, state: State, sent_at_ms: float) -> "Observation":
        motion, sensors = state.groups["motion"], state.groups["sensors"]
        pose = None
        movement = None
        if has_timed_value(motion):
            raw = motion.value.get("odometry")
            if raw is not None:
                odometry = Odometry.model_validate(raw)
                if odometry.pose is not None and motion.sampled_bridge_time_ms is not None:
                    pose = Pose(
                        state.bridge_instance_id,
                        state.connection_generation,
                        odometry.origin_id,
                        motion.sampled_bridge_time_ms,
                        odometry.pose.x,
                        odometry.pose.y,
                        odometry.pose.yaw,
                    )
            movement = boolean(motion.value.get("locomotion_active"))
        sensor = sensors.value if has_timed_value(sensors) else {}
        touch, readings = sensor.get("touch", {}), sensor.get("readings", {})
        left, right = (sonar(readings.get(name, {})) for name in SONAR_IDS)
        ages = [group.age_ms for group in (motion, sensors) if group.age_ms is not None]
        queued = max(0.0, sent_at_ms - state.bridge_time_ms)
        received_at = time.monotonic()
        return cls(
            pose,
            (left, right),
            sensors.sampled_bridge_time_ms,
            (boolean(touch.get(BUMPER_IDS[0])), boolean(touch.get(BUMPER_IDS[1]))),
            boolean(readings.get("foot.contact", {}).get("value")),
            movement,
            boolean(motion.value.get("awake")) if has_timed_value(motion) else None,
            motion.value.get("posture_family") if has_timed_value(motion) else None,
            received_at - (max(ages, default=math.inf) + queued) / 1000,
            received_at,
            state.bridge_time_ms,
            queued,
            (motion.age_ms, sensors.age_ms),
            (motion.quality, sensors.quality),
        )

    def freshness_details(self) -> str:
        groups = []
        for name, age, quality in zip(
            ("motion", "sensors"), self.group_ages_ms, self.group_quality, strict=True
        ):
            groups.append(
                f"{name}={quality}" if age is None else f"{name}={quality} at {age:.0f} ms"
            )
        elapsed_ms = (time.monotonic() - self.received_at) * 1000
        return (
            f"{', '.join(groups)}, bridge queue {self.bridge_queue_ms:.0f} ms, "
            f"local elapsed {elapsed_ms:.0f} ms, bridge sample {self.sample_bridge_time_ms:.1f} ms"
        )

    def within_age_limit(self, limit_ms: int) -> bool:
        return time.monotonic() < self.oldest_sample_at + limit_ms / 1000

    @property
    def needs_stand(self) -> bool:
        return self.awake is False or self.posture_family in {"Sitting", "Crouching"}

    def blocked(self, *, during_move: bool = False, preparing: bool = False) -> str | None:
        if any(pressed is True for pressed in self.bumpers):
            return "Foot bumper pressed"
        if self.grounded is False:
            return "Feet are off the ground"
        if any(range_.near for range_ in self.ranges):
            return "Obstacle within the stop threshold"
        if (
            self.pose is None
            or (not during_move and "stale" in self.group_quality)
            or not self.within_age_limit(MOVE_MAX_AGE_MS if during_move else START_MAX_AGE_MS)
        ):
            return STALE_OBSERVATIONS
        if self.grounded is None:
            return "Foot contact state unavailable"
        if any(pressed is None for pressed in self.bumpers):
            return "Foot bumper state unavailable"
        if preparing and self.moving is not False:
            return "Awaiting idle locomotion before standing"
        if not during_move:
            if self.awake is None or self.posture_family not in {
                "Sitting",
                "Standing",
                "Crouching",
            }:
                return "Awaiting a known standing, sitting or crouching posture and motor state"
            if self.needs_stand and not preparing:
                return "NAO needs to stand. Use step or start to prepare and drive"
        if during_move and self.awake is False and not preparing:
            return "NAO is resting"
        if not preparing and not all(range_.usable for range_ in self.ranges):
            return "Sonar readings are warming, stale or unavailable"
        return None


def has_timed_value(group: StateGroup) -> bool:
    return (
        group.value is not None
        and group.age_ms is not None
        and group.age_ms >= 0
        and group.sampled_bridge_time_ms is not None
        and (
            group.quality == "fresh"
            or (group.quality == "stale" and group.reason == "sample_too_old")
        )
    )


def boolean(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def sonar(raw: dict[str, Any]) -> Range:
    value = raw.get("value")
    quality = raw.get("quality", "unavailable")
    if (
        isinstance(value, (float, int))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    ):
        return Range(float(value), quality)
    return Range(None, quality)


@dataclass(frozen=True)
class Step:
    x: float = 0
    y: float = 0
    yaw: float = 0


STEPS = {
    "forward": Step(x=0.10),
    "left": Step(y=0.06),
    "right": Step(y=-0.06),
    "turn-left": Step(yaw=0.25),
    "turn-right": Step(yaw=-0.25),
}


def choose_step(observation: Observation) -> str:
    left, right = observation.ranges
    if (
        left.distance is not None
        and right.distance is not None
        and min(left.distance, right.distance) <= CAUTION_M
    ):
        return "turn-left" if left.distance > right.distance else "turn-right"
    return "forward"


def cell(x: float, y: float) -> tuple[int, int]:
    return round(x / CELL_M), round(y / CELL_M)


class LocalMap:
    def __init__(self) -> None:
        self.identity: tuple[str, int, str] | None = None
        self.cells: dict[tuple[int, int], bool] = {}
        self.path: deque[Pose] = deque(maxlen=1200)

    def add(self, observation: Observation) -> bool:
        pose = observation.pose
        if pose is None or observation.group_quality[0] != "fresh":
            return False
        changed = self.identity is not None and self.identity != pose.identity
        if self.identity != pose.identity:
            self.identity = pose.identity
            self.cells.clear()
            self.path.clear()
        if self.path and pose.at_ms <= self.path[-1].at_ms:
            return changed
        self.path.append(pose)
        sensor_time = observation.sensor_time_ms
        if (
            observation.group_quality[1] == "fresh"
            and sensor_time is not None
            and abs(sensor_time - pose.at_ms) <= 150
        ):
            for sensor, bearing in zip(observation.ranges, (0.35, -0.35), strict=True):
                if sensor.quality == "measured" and sensor.distance is not None:
                    self.ray(pose, bearing, sensor.distance)
        return changed

    def ray(self, pose: Pose, bearing: float, distance: float) -> None:
        angle = pose.yaw + bearing
        x_projection, y_projection = math.cos(angle), math.sin(angle)
        if not 0 < distance <= 0.8:
            return
        for index in range(1, math.ceil(distance / CELL_M) + 1):
            at = min(distance, index * CELL_M)
            point = cell(pose.x + at * x_projection, pose.y + at * y_projection)
            if max(map(abs, point)) <= 100:
                if at == distance:
                    self.cells[point] = True
                else:
                    self.cells.setdefault(point, False)

    def nearest(self, bridge: str, generation: int, at_ms: float) -> Pose | None:
        candidate = min(
            (pose for pose in self.path if pose.identity[:2] == (bridge, generation)),
            key=lambda pose: abs(pose.at_ms - at_ms),
            default=None,
        )
        return candidate if candidate and abs(candidate.at_ms - at_ms) <= 250 else None

    def render(self, radius: int = 8) -> str:
        if not self.path:
            return "Awaiting fresh odometry."
        latest = self.path[-1]
        px, py = cell(latest.x, latest.y)
        path = {cell(pose.x, pose.y) for pose in self.path}

        def marker(x: int, y: int) -> str:
            point = (x, y)
            if point == (px, py):
                return "@"
            if self.cells.get(point):
                return "#"
            if point in path:
                return "o"
            return "." if point in self.cells else " "

        rows = [
            "|" + "".join(marker(x, y) for y in range(py + radius, py - radius - 1, -1)) + "|"
            for x in range(px + radius, px - radius - 1, -1)
        ]
        return "\n".join(
            [
                "↑ x   ← y   0.10 m/cell",
                *rows,
                "@ robot   o path   # sonar return   . sampled ray",
                f"Pose ({latest.x:+.2f}, {latest.y:+.2f}) m, yaw {latest.yaw:+.2f} rad",
            ]
        )
