"""Read-only ALMotion/ALRobotPosture discovery and observation."""
from __future__ import print_function

import math
import numbers

from locomotion import valid_move


def finite(value):
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and not math.isnan(value) and not math.isinf(value)


def valid_trajectory(payload):
    fields = {"names", "angles", "times"}
    if not isinstance(payload, dict) or set(payload) not in (fields, fields | {"gesture"}):
        return False
    names, angles, times = payload["names"], payload["angles"], payload["times"]
    if not isinstance(names, list) or not 0 < len(names) <= 32 or not all(isinstance(n, type(u"")) and n for n in names):
        return False
    if len(set(names)) != len(names) or not isinstance(angles, list) or not isinstance(times, list) or len(names) != len(angles) or len(names) != len(times):
        return False
    for positions, stamps in zip(angles, times):
        if not isinstance(positions, list) or not isinstance(stamps, list) or not 0 < len(stamps) <= 1000 or len(stamps) != len(positions):
            return False
        if not all(finite(value) for value in positions) or not all(finite(at) and 0 < at <= 600 for at in stamps):
            return False
        if any(right <= left for left, right in zip(stamps, stamps[1:])):
            return False
    if "gesture" in payload:
        gesture = payload["gesture"]
        if not isinstance(gesture, dict) or set(gesture) != {"measured_start", "required_posture"}:
            return False
        start = gesture["measured_start"]
        if (not isinstance(start, list) or len(start) != len(names) or not all(finite(v) for v in start)
                or gesture["required_posture"] not in (None, "StandInit")):
            return False
    return True


def valid_motion_action(payload):
    if not isinstance(payload, dict):
        return False
    kind, names = payload.get("kind"), payload.get("names")
    if not isinstance(names, list) or not 0 < len(names) <= 32 or not all(isinstance(n, type(u"")) and n for n in names) or len(set(names)) != len(names):
        return False
    fields = set(["kind", "names"])
    if kind == "walk":
        return set(payload) == fields | set(["move"]) and valid_move(payload["move"])
    if kind == "stiffness":
        values, duration = payload.get("values"), payload.get("duration")
        return set(payload) == fields | set(["values", "duration"]) and isinstance(values, list) and len(values) == len(names) and all(finite(v) and 0 <= v <= 1 for v in values) and finite(duration) and 0 < duration <= 600
    if kind == "posture":
        speed = payload.get("speed")
        return set(payload) == fields | set(["name", "speed"]) and isinstance(payload.get("name"), type(u"")) and finite(speed) and 0 < speed <= 1
    return kind in ("wake", "rest") and set(payload) == fields


class MotionObservation(object):
    def __init__(self, session, call):
        self.call = call
        self.motion = session.service("ALMotion", _async=True).value(1000)
        self.names = call(self.motion, "getBodyNames", "Body")
        if not self.names or len(set(self.names)) != len(self.names):
            raise ValueError("Invalid native joint catalog")
        limits = call(self.motion, "getLimits", "Body")
        if len(limits) != len(self.names):
            raise ValueError("Incomplete native joint limits")
        self.chains = {"Body": list(self.names)}
        for chain in call(self.motion, "getBodyNames", "Chains"):
            members = call(self.motion, "getBodyNames", chain)
            if set(members) - set(self.names):
                raise ValueError("Unknown joint in native chain")
            self.chains[chain] = members
        self.joints = []
        hips = set(["LHipYawPitch", "RHipYawPitch"]) & set(self.names)
        for name, bounds in zip(self.names, limits):
            valid = len(bounds) >= 3 and all(finite(v) for v in bounds[:3]) and bounds[0] <= bounds[1] and bounds[2] > 0
            self.joints.append({
                "name": name, "unit": "ratio" if name in ("LHand", "RHand") else "rad",
                "minimum": bounds[0] if valid else None,
                "maximum": bounds[1] if valid else None,
                "max_velocity": bounds[2] if valid else None,
                "chains": sorted(chain for chain, members in self.chains.items() if name in members),
                "coupled_with": sorted(hips - set([name])) if name in hips else [],
                "readable": True, "writable": valid, "stiffness_supported": True,
                "reason": None if valid else "invalid_native_limits",
            })

    def sample_joints(self):
        result = {}
        for field, method, args in [
            ("measured", "getAngles", [self.names, True]),
            ("commanded", "getAngles", [self.names, False]),
            ("stiffness", "getStiffnesses", [self.names]),
        ]:
            values = self.call(self.motion, method, *args)
            if len(values) != len(self.names) or not all(finite(v) for v in values):
                raise ValueError("Incomplete or invalid native " + field)
            if field == "stiffness" and not all(0 <= value <= 1 for value in values):
                raise ValueError("Invalid native stiffness ratio")
            result[field] = dict(zip(self.names, values))
        return result

    def sample_motion(self, read):
        awake = read(self.motion, "robotIsWakeUp")
        moving = read(self.motion, "moveIsActive")
        if not isinstance(awake, bool) or not isinstance(moving, bool):
            raise ValueError("Invalid native motion state")
        return {"awake": awake, "locomotion_active": moving}


class PostureObservation(object):
    def __init__(self, session, call):
        self.call = call
        self.posture = session.service("ALRobotPosture", _async=True).value(1000)
        self.names = call(self.posture, "getPostureList")
        try:
            self.families = call(self.posture, "getPostureFamilyList")
        except Exception:
            # Some services expose named postures without family discovery.
            self.families = []

    def sample(self, read=None):
        name = (read or self.call)(self.posture, "getPosture")
        return name if name in self.names else None


class FixtureMotion(object):
    def __init__(self):
        import threading
        self.lock = threading.RLock()
        self.active = []
        self.commanded = {}
        self.calls = []
        self.setpoints = []
        arm = ("ShoulderPitch", "ShoulderRoll", "ElbowYaw", "ElbowRoll", "WristYaw", "Hand")
        leg = ("HipYawPitch", "HipRoll", "HipPitch", "KneePitch", "AnklePitch", "AnkleRoll")
        self.chains = {
            "Head": ["HeadYaw", "HeadPitch"],
            "LArm": ["L" + joint for joint in arm],
            "LLeg": ["L" + joint for joint in leg],
            "RLeg": ["R" + joint for joint in leg],
            "RArm": ["R" + joint for joint in arm],
        }
        self.names = [joint for chain in ("Head", "LArm", "LLeg", "RLeg", "RArm")
                      for joint in self.chains[chain]]
        self.stiffness = dict((name, 0.5) for name in self.names)
        self.awake = True
        self.posture = "StandInit"
        self.breathing = True
        self.idle = True
        self.base_pose = [0., 0., 0.]
        self.base_move = None
        self.base_velocity = [0., 0., 0.]

    def getBodyNames(self, group):
        return self.names if group == "Body" else sorted(self.chains) if group == "Chains" else self.chains[group]

    def getLimits(self, group):
        return [[0., 1., 1., 1.] if name.endswith("Hand") else [-1., 1., 2., 1.] for name in self.getBodyNames(group)]

    def getAngles(self, names, useSensors):
        with self.lock:
            return [self.commanded.get(name, 0.1 if useSensors else 0.2) for name in names]

    def angleInterpolation(self, names, angles, times, absolute):
        def apply():
            for name, values in zip(names, angles):
                self.commanded[name] = values[-1]
        with self.lock:
            self.calls.append([names, angles, times, absolute])
        self._run(names, max(points[-1] for points in times), apply)

    def setAngles(self, names, angles, speed):
        with self.lock:
            self.setpoints.append([list(names), list(angles), speed])
            for name, value in zip(names, angles):
                self.commanded[name] = value
                if name in ("LHipYawPitch", "RHipYawPitch"):
                    self.commanded["LHipYawPitch"] = self.commanded["RHipYawPitch"] = value

    def _run(self, names, duration, apply):
        import threading
        stop_event = threading.Event()
        record = (names, stop_event)
        with self.lock:
            self.active.append(record)
        try:
            interrupted = stop_event.wait(duration)
            if not interrupted:
                with self.lock:
                    apply()
            return not interrupted
        finally:
            with self.lock:
                self.active.remove(record)

    def killTasksUsingResources(self, names):
        with self.lock:
            for joints, stop in self.active:
                if "Body" in names or set(names) & set(joints):
                    stop.set()

    def getStiffnesses(self, names):
        with self.lock:
            return [self.stiffness[name] for name in names]

    def stiffnessInterpolation(self, names, values, times):
        def apply():
            for name, value in zip(names, values):
                self.stiffness[name] = value
                if name in ("LHipYawPitch", "RHipYawPitch"):
                    self.stiffness["LHipYawPitch"] = self.stiffness["RHipYawPitch"] = value
        self._run(names, max(times), apply)

    def wakeUp(self):
        def apply():
            self.awake = True
            self.stiffness = dict((name, 1.) for name in self.names)
        self._run(self.names, 0.1, apply)

    def rest(self):
        def apply():
            self.awake = False
            self.posture = "Crouch"
            self.stiffness = dict((name, 0.) for name in self.names)
        self._run(self.names, 0.1, apply)

    def robotIsWakeUp(self):
        with self.lock:
            return self.awake

    def moveIsActive(self):
        with self.lock:
            return self.base_move is not None or any(self.base_velocity)

    def getMoveConfig(self, which):
        return [["MaxStepFrequency", 0. if which == "Min" else 1.]]

    def getRobotPosition(self, useSensors):
        with self.lock:
            return list(self.base_pose)

    def getRobotVelocity(self):
        with self.lock:
            return [0.1, 0., 0.] if self.base_move else list(self.base_velocity)

    def move(self, x, y, yaw):
        with self.lock:
            self.base_velocity = [x, y, yaw]

    def moveTo(self, x, y, yaw, config):
        import threading
        stopped = threading.Event()
        with self.lock:
            self.base_move = stopped
        try:
            if stopped.wait(0.8):
                return False
            with self.lock:
                px, py, heading = self.base_pose
                c, s = math.cos(heading), math.sin(heading)
                self.base_pose = [px + c * x - s * y, py + s * x + c * y,
                                  math.atan2(math.sin(heading + yaw), math.cos(heading + yaw))]
            return True
        finally:
            with self.lock:
                self.base_move = None

    def stopMove(self):
        with self.lock:
            self.base_velocity = [0., 0., 0.]
            if self.base_move:
                self.base_move.set()

    def getBreathEnabled(self, chain):
        return self.breathing

    def setBreathEnabled(self, chain, enabled):
        self.breathing = enabled

    def getIdlePostureEnabled(self, chain):
        return self.idle

    def setIdlePostureEnabled(self, chain, enabled):
        self.idle = enabled


class FixturePosture(object):
    def __init__(self, motion=None):
        self.motion = motion or FixtureMotion()

    def getPostureList(self):
        return ["StandInit", "Sit", "Crouch"]

    def getPostureFamilyList(self):
        return ["Standing", "Sitting", "Crouching"]

    def getPostureFamily(self):
        with self.motion.lock:
            return {"StandInit": "Standing", "Sit": "Sitting", "Crouch": "Crouching"}[self.motion.posture]

    def getPosture(self):
        with self.motion.lock:
            return self.motion.posture

    def goToPosture(self, name, speed):
        def apply():
            self.motion.posture = name
        return self.motion._run(self.motion.names, 0.2, apply)

    def stopMove(self):
        self.motion.killTasksUsingResources(self.motion.names)
