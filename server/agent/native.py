"""NAOqi adapters. Only this process loads the legacy SDK."""
from __future__ import print_function

from collections import deque
import json
import logging
import numbers
import os
import threading
import time

import qi
from motion import MotionObservation, PostureObservation, FixtureMotion, FixturePosture, valid_trajectory, valid_motion_action
from wire import monotonic
from autonomy import Autonomy, FixtureAutonomy
from observations import string_type, BATTERY_KEY, SpeechActivity, MotionEvents, PassiveSensors, passive_definitions, battery_value
from locomotion import Locomotion, Odometry, LocomotionError
from recognition import Recognition, FixtureRecognition
from sonar import Sonar, FixtureSonar, KEYS as SONAR_KEYS
from camera import VideoDevice, FixtureVideo
from microphone import AudioDevice, FixtureAudio
from speaker import Speaker
from faces import EVENT as FACE_EVENT, FaceDetector, FixtureFaces
from landmarks import EVENT as LANDMARK_EVENT, LandmarkDetector, FixtureLandmarks
from people import EVENT as PEOPLE_EVENT, PeopleDetector, FixturePeople
from tracker import FaceTracker, FixtureTracker
from lights import Lights, FixtureLights
from behaviors import EVENT as BEHAVIOR_EVENT, Behaviors, FixtureBehaviors, sdk_message
from velocity import MAX_ROTATION, MAX_TRANSLATION

with open(os.path.join(os.path.dirname(__file__), "..", "nao_bridge", "contract", "contact-sensors.json")) as source:
    CONTACTS = json.load(source)
TOUCH = dict((item["event"], item["id"]) for item in CONTACTS)
MEMORY_KEYS = [key for item in CONTACTS for key in item["memory_keys"]]


def contact_values(values):
    # A foot is pressed when either internal switch is pressed. Unknown switches
    # cannot establish a released foot; never turn missing data into False.
    raw = dict(zip(MEMORY_KEYS, values))
    touch, unavailable = {}, {}
    for item in CONTACTS:
        parts = [raw.get(key) for key in item["memory_keys"]]
        valid = [isinstance(v, numbers.Real) and v in (0, 1) for v in parts]
        if any(ok and value == 1 for ok, value in zip(valid, parts)):
            touch[item["id"]] = True
        elif all(valid):
            touch[item["id"]] = False
        else:
            touch[item["id"]] = None
            unavailable[item["id"]] = "missing_or_invalid_reading"
    return {"touch": touch, "touch_unavailable": unavailable}


def threaded_future(function, *args):
    # Leave qi's transport threads free for stop requests and reverse callbacks.
    promise = qi.Promise()

    def run():
        try:
            promise.setValue(function(*args))
        except Exception as error:
            promise.setError(sdk_message(error))

    worker = threading.Thread(target=run)
    worker.daemon = True
    worker.start()
    return promise.future()


class NativeDriver(object):
    def __init__(self, endpoint, observe, lock=None):
        self.endpoint = endpoint
        self.observe = observe
        self.session = None
        self.safety_session = None
        self.tts = None
        self.speech_dispatch_lock = threading.Lock()
        self.selecting_speech = set()
        self.animated_speech = None
        self.safety = None
        self.memory = None
        self.subscribers = []
        self.description = {}
        self.motion = None
        self.locomotion = None
        self.odometry = None
        self.safety_motion = None
        self.posture = None
        self.safety_posture = None
        self.autonomy = None
        self.motion_events = None
        self.speech_activity = None
        self.recognition = None
        self.sonar = None
        self.camera = None
        self.microphone = None
        self.speaker = None
        self.faces = None
        self.landmarks = None
        self.people = None
        self.tracker = None
        self.lights = None
        self.behaviors = None
        self.passive_sensors = None
        self.adapter_lock = lock if lock is not None else threading.RLock()
        self._connected = threading.Event()

    def call(self, service, method, *args):
        return getattr(service, method)(*args, **{"_async": True}).value(1000)

    def connect(self):
        self.close()
        self.session = qi.Session()
        self.session.disconnected.connect(lambda *args: self._connected.clear())
        self.safety_session = qi.Session()
        self.session.connect(self.endpoint, _async=True).value(2000)
        self.safety_session.connect(self.endpoint, _async=True).value(2000)
        self.start_speech_probe()
        self.memory = self.session.service("ALMemory", _async=True).value(1000)
        touch_events = []
        for event, sensor in TOUCH.items():
            try:
                subscriber = self.call(self.memory, "subscriber", event)
                callback = self.touch_callback(sensor)
                link = subscriber.signal.connect(callback)
                self.subscribers.append((subscriber, link, callback))
                touch_events.append(sensor)
            except Exception:
                pass
        self.description = {
            "connection": "connected", "reason": None, "name": None, "model": None,
            "naoqi_version": None, "touch_available": bool(touch_events),
            "touch_events": touch_events,
            "speech": {"available": False, "cancellable": False, "languages": [], "voices": [],
                       "default_language": None, "default_voice": None,
                       "animated": {"available": False, "reason": "native_service_unavailable"}},
        }
        probe = self.boot_probe()
        self.apply_boot_probe(probe())
        self.autonomy = Autonomy(self.session, self.call, monotonic)
        self.description["autonomy"] = self.autonomy.catalog
        self.speech_activity = SpeechActivity(self.memory, self.call, self.observe)
        self.description["speech"]["activity_events"] = self.speech_activity.enabled
        self.motion_events = MotionEvents(self.memory, self.call, self.observe)
        self.description["motion_events"] = self.motion_events.support
        self.recognition = Recognition(self.session, self.memory, self.call, self.observe, self.adapter_lock)
        self.description["recognition"] = self.recognition.catalog
        self.camera = VideoDevice(self.session, monotonic)
        self.description["cameras"] = self.camera.items
        audio = AudioDevice(self.session, monotonic)
        self.microphone = audio if audio.service is not None else None
        self.description["microphone"] = self.microphone is not None
        if self.microphone is None:
            self.description["microphone_reason"] = "native_service_unavailable"
        self.speaker = Speaker(audio.service, monotonic)
        self.description["speaker_sample_rate_hz"] = self.speaker.rate
        self.faces = FaceDetector(self.session, self.memory, self.observe, monotonic, self.adapter_lock)
        self.description["faces"] = self.faces.catalog
        self.landmarks = LandmarkDetector(self.session, self.memory, self.observe, monotonic, self.adapter_lock)
        self.description["landmarks"] = self.landmarks.catalog
        self.people = PeopleDetector(self.session, self.memory, self.observe, monotonic, self.adapter_lock)
        self.description["people"] = self.people.catalog
        self.lights = Lights(self.session, self.memory, self.call)
        self.description["lights"] = self.lights.catalog()
        self.behaviors = Behaviors(self.session, self.safety_session, self.memory, self.call,
                                   self.observe)
        self.description["behaviors"] = self.behaviors.catalog
        self._connected.set()
        self.refresh_speech()
        return self.description

    def boot_probe(self):
        # Capture this connection's proxies. A slow probe can finish after reconnect.
        session, safety_session, memory = self.session, self.safety_session, self.memory
        motion, safety = self.motion, self.safety_motion
        missing_motion = motion is None
        missing_legs = motion and not (motion.chains.get("LLeg") or motion.chains.get("RLeg"))
        missing_walk = not self.velocity_control_available()
        missing_posture = self.posture is None
        missing_sonar = self.sonar is None or not self.sonar.catalog["available"]
        missing_identity = [(method, field) for method, field in
                            (("robotName", "name"), ("systemVersion", "naoqi_version"))
                            if not self.description.get(field)]
        need_initial = self.passive_sensors is None

        def probe():
            adapters, catalog = {}, {}
            for method, field in missing_identity:
                try:
                    system = session.service("ALSystem", _async=True).value(500)
                    value = self.call(system, method)
                    if value:
                        catalog[field] = value
                except Exception:
                    pass
            found_motion, found_safety = motion, safety
            if missing_motion or missing_legs:
                try:
                    candidate = MotionObservation(session, self.call)
                    if missing_motion or candidate.chains.get("LLeg") or candidate.chains.get("RLeg"):
                        found_safety = safety or safety_session.service("ALMotion", _async=True).value(1000)
                        found_motion = candidate
                        adapters.update(motion=candidate, safety_motion=found_safety)
                        if missing_motion:
                            adapters["odometry"] = Odometry(candidate.motion, self.call)
                        catalog.update(joints=candidate.joints, chains=candidate.chains)
                except Exception:
                    pass
            if found_motion and missing_walk:
                legs = found_motion.chains.get("LLeg", []) + found_motion.chains.get("RLeg", [])
                walk = Locomotion(found_motion.motion, found_safety, found_motion.names, legs,
                                  self.call, monotonic)
                if missing_motion or walk.catalog["available"] or need_initial:
                    adapters["locomotion"] = walk
                    catalog["locomotion"] = walk.catalog
            if missing_posture:
                try:
                    posture = PostureObservation(session, self.call)
                    stop = safety_session.service("ALRobotPosture", _async=True).value(1000)
                    if posture.names:
                        adapters.update(posture=posture, safety_posture=stop)
                        catalog["postures"] = posture.names
                except Exception:
                    pass
            if missing_sonar:
                sonar = Sonar(session, memory, self.call, self.observe, monotonic, self.adapter_lock)
                if need_initial or sonar.catalog["available"]:
                    adapters["sonar"] = sonar
                    catalog["sonar"] = sonar.catalog
            if need_initial or "motion" in adapters or "sonar" in adapters:
                sensors = PassiveSensors(memory, self.call, found_motion.names if found_motion else [])
                adapters["passive_sensors"] = sensors
                catalog["sensor_catalog"] = sensors.catalog
            if need_initial or "odometry" in adapters:
                tracker = FaceTracker(session, bool(found_motion and found_safety),
                                      self.require_stiff, lambda names: self.hold_joints(names, found_safety))
                adapters["tracker"] = tracker
                catalog["face_tracker"] = tracker.catalog
            return adapters, catalog

        return probe

    def apply_boot_probe(self, result):
        adapters, updates = result
        for name, adapter in adapters.items():
            setattr(self, name, adapter)
        joints = self.joint_control_available()
        walking = self.velocity_control_available()
        catalog = dict(self.description, **updates)
        catalog["gestures_available"] = joints
        catalog["joint_controls"] = {
            "available": joints, "reason": None if joints else "native_hold_unavailable",
            "max_active": 4, "max_ttl": 1.0, "default_ttl": 0.5, "default_speed": 0.1,
        }
        catalog["velocity_control"] = {
            "available": walking, "reason": None if walking else "native_locomotion_unavailable",
            "frame": "robot", "max_ttl": 1.0, "default_ttl": 0.5,
            "max_translation_m_s": MAX_TRANSLATION, "max_rotation_rad_s": MAX_ROTATION,
        }
        catalog["speech"] = dict(catalog["speech"], animated=self.animated_support())
        changed = catalog != self.description
        self.description = catalog
        self.next_boot_probe = monotonic() + self.boot_retry_seconds
        self.boot_retry_seconds = min(30, self.boot_retry_seconds * 2)
        return changed

    def refresh_boot_services(self):
        if self.boot_result is not None:
            if not self.boot_result:
                return False
            result = self.boot_result.popleft()
            self.boot_result = None
            return self.apply_boot_probe(result)
        if monotonic() < self.next_boot_probe:
            return False
        if (self.description.get("name") and self.description.get("naoqi_version")
                and self.velocity_control_available() and self.posture and self.sonar.catalog["available"]):
            return False
        probe = self.boot_probe()
        slot = self.boot_result = deque()

        def run():
            try:
                slot.append(probe())
            except Exception:
                logging.exception("Native boot discovery retry failed")
                slot.append(({}, {}))

        worker = threading.Thread(target=run)
        worker.daemon = True
        worker.start()
        return False

    def animated_support(self):
        available = bool(self.tts and self.animated_speech and self.joint_control_available()
                         and self.velocity_control_available())
        return {"available": available, "reason": None if available else "native_service_unavailable"}

    def touch_callback(self, sensor):
        def callback(value):
            if isinstance(value, numbers.Real) and value in (0, 1):
                self.observe("touch.changed", {"sensor": sensor, "pressed": bool(value)})
        return callback

    def connected(self):
        return self._connected.is_set()

    def sample_sensors(self, memory, passive_sensors, sonar=None):
        token, sonar_keys = sonar.sample_request() if sonar else (None, [])
        passive_keys = MEMORY_KEYS + [BATTERY_KEY] + passive_sensors.keys
        keys = passive_keys + sonar_keys
        values = self.call(memory, "getListData", keys)
        if not isinstance(values, (list, tuple)) or len(values) != len(keys):
            raise ValueError("Incomplete native sensor batch")
        value = contact_values(values)
        value["battery"] = battery_value(values[len(MEMORY_KEYS)])
        value["readings"] = passive_sensors.normalize(values[len(MEMORY_KEYS) + 1:len(passive_keys)])
        if sonar:
            with sonar.lock:
                value["readings"].update(sonar.readings(token, sonar_keys, values[len(passive_keys):]))
                value["_sonar"] = sonar.snapshot()
        if self.speech_activity:
            value["_speech_activity"] = self.speech_activity.snapshot()
        return value

    def sample_motion_state(self, motion, posture, odometry):
        requests = [(motion.motion, "robotIsWakeUp", ()), (motion.motion, "moveIsActive", ())]
        if odometry:
            requests.extend([(odometry.motion, "getRobotPosition", (True,)),
                             (odometry.motion, "getRobotVelocity", ())])
        if posture:
            requests.append((posture.posture, "getPosture", ()))
            if posture.families:
                requests.append((posture.posture, "getPostureFamily", ()))
        futures, errors = {}, {}
        deadline = monotonic() + 1.0
        for service, method, args in requests:
            key = (id(service), method, args)
            try:
                futures[key] = getattr(service, method)(*args, **{"_async": True})
            except Exception as error:
                errors[key] = error

        def read(service, method, *args):
            key = (id(service), method, args)
            if key in errors:
                raise errors[key]
            future = futures[key]
            remaining_ms = int((deadline - monotonic()) * 1000)
            if remaining_ms <= 0 and not future.isFinished():
                raise RuntimeError("Native motion sample timed out")
            return future.value(max(1, remaining_ms))

        try:
            value = motion.sample_motion(read)
            value["posture"] = None
            value["posture_family"] = None
            if posture:
                try:
                    value["posture"] = posture.sample(read)
                except Exception:
                    pass
            if posture and posture.families:
                try:
                    family = read(posture.posture, "getPostureFamily")
                    if (isinstance(family, string_type) and 0 < len(family) <= 128
                            and family != "Unknown" and family in posture.families):
                        value["posture_family"] = family
                except Exception:
                    pass
            if odometry:
                value["odometry"] = odometry.sample(read)
            return value
        finally:
            for future in futures.values():
                if not future.isFinished():
                    try:
                        future.cancel()
                    except RuntimeError:
                        pass

    def sample_readers(self):
        # Capture this connection's adapters, never mutable driver fields inside a read.
        memory, motion, posture, autonomy = self.memory, self.motion, self.posture, self.autonomy
        passive_sensors = self.passive_sensors
        sonar = self.sonar
        odometry = self.odometry
        lights = self.lights

        def unavailable():
            raise ValueError("native_service_unavailable")

        return {"sensors": lambda: self.sample_sensors(memory, passive_sensors, sonar),
                "joints": motion.sample_joints if motion else unavailable,
                "motion": (lambda: self.sample_motion_state(motion, posture, odometry)) if motion else unavailable,
                "autonomy": autonomy.sample if autonomy else unavailable,
                "lights": lights.sample if lights and lights.groups else unavailable}

    def light_transition(self, payload):
        if not self.lights:
            raise ValueError("Lights unavailable")
        return self.lights.dispatch(payload)

    def start_speech_probe(self):
        # The result slot belongs to this connection. A late result after reconnect
        # cannot publish proxies or change the new connection's capabilities.
        result = self.speech_probe = deque()
        session, safety_session = self.session, self.safety_session
        discover_tts = self.tts is None
        animated = self.animated_speech

        def probe():
            tts = safety = options = None
            animated_service = animated
            if discover_tts:
                try:
                    tts = session.service("ALTextToSpeech", _async=True).value(1000)
                    safety = safety_session.service("ALTextToSpeech", _async=True).value(1000)
                    languages = self.call(tts, "getAvailableLanguages")
                    if languages:
                        options = {"available": True, "cancellable": True, "languages": list(languages),
                                   "voices": list(self.call(tts, "getAvailableVoices")),
                                   "default_language": self.call(tts, "getLanguage"),
                                   "default_voice": self.call(tts, "getVoice")}
                except Exception:
                    pass
            if animated_service is None:
                try:
                    animated_service = session.service("ALAnimatedSpeech", _async=True).value(500)
                except Exception:
                    pass
            result.append((tts, safety, options, animated_service))

        worker = threading.Thread(target=probe)
        worker.daemon = True
        worker.start()

    def refresh_speech(self):
        if self.speech_probe is None:
            needs_animated = self.locomotion and self.locomotion.catalog["available"] and self.animated_speech is None
            if (self.tts is None or needs_animated) and monotonic() >= self.next_speech_probe:
                self.start_speech_probe()
            return False
        if not self.speech_probe:
            return False
        tts, safety, options, animated = self.speech_probe.popleft()
        self.speech_probe = None
        self.next_speech_probe = monotonic() + self.speech_retry_seconds
        self.speech_retry_seconds = min(30, self.speech_retry_seconds * 2)
        speech = self.description["speech"].copy()
        if options is not None:
            self.tts, self.safety = tts, safety
            speech.update(options)
        self.animated_speech = animated
        speech["animated"] = self.animated_support()
        if self.description["speech"] == speech:
            return False
        self.description = dict(self.description, speech=speech)
        return True

    def prepare_animated_speech(self, payload):
        speech = self.description["speech"]
        if not speech["animated"]["available"] or not self.animated_speech:
            raise ValueError("Animated speech is unavailable")
        if self.call(self.motion.motion, "robotIsWakeUp") is not True:
            error = ValueError("Animated speech requires an awake robot")
            error.code = "precondition_failed"
            raise error

    def speak(self, payload):
        if self.tts is None or self.safety is None:
            raise ValueError("Speech is unavailable")
        text = u"\\vol=%d\\\\rspd=%d\\%s" % (
            int(round(payload["volume"] * 100)), int(round(payload["rate"] * 100)), payload["text"])
        animated = payload.get("animated", False)
        service = self.animated_speech if animated else self.tts
        if "voice" not in payload and not (animated and "language" in payload):
            if animated:
                return self.speech_activity.dispatch(service.say, text, {"bodyLanguageMode": "contextual"})
            if "language" in payload:
                return self.speech_activity.dispatch(service.say, text, payload["language"])
            return self.speech_activity.dispatch(service.say, text)

        # The composite future covers selection, actual speech and restoration.
        # Priority stop can fence dispatch even while setVoice is still in flight.
        stopped = threading.Event()
        with self.speech_dispatch_lock:
            self.selecting_speech.add(stopped)
        tts, activity = self.tts, self.speech_activity
        try:
            return threaded_future(self.speak_selected, tts, service, activity, text, payload, stopped)
        except Exception:
            with self.speech_dispatch_lock:
                self.selecting_speech.discard(stopped)
            raise

    def speak_selected(self, tts, service, activity, text, payload, stopped):
        voice, language = payload.get("voice"), payload.get("language")
        changed = False
        applied_voice = None
        try:
            before = self.call(tts, "getVoice")
            before_language = self.call(tts, "getLanguage")
            try:
                if stopped.is_set():
                    return
                if voice and voice != before:
                    changed = True
                    tts.setVoice(voice, _async=True).value()
                elif not voice and language != before_language:
                    changed = True
                    tts.setLanguage(language, _async=True).value()
                applied_voice = self.call(tts, "getVoice")
                actual_language = self.call(tts, "getLanguage")
                if (voice and applied_voice != voice) or (language and actual_language != language):
                    return {"selection_error": "Requested speech voice and language are incompatible"}
            except Exception as error:
                return {"selection_error": u"NAOqi speech selection failed: " + sdk_message(error)}
            with self.speech_dispatch_lock:
                if stopped.is_set():
                    return
                if payload.get("animated"):
                    future = activity.dispatch(service.say, text, {"bodyLanguageMode": "contextual"})
                else:
                    future = activity.dispatch(service.say, text)
            try:
                return future.value()
            except Exception:
                if stopped.is_set() and future.isCanceled():
                    return
                raise
        finally:
            try:
                if changed:
                    current = self.call(tts, "getVoice")
                    current_language = self.call(tts, "getLanguage")
                    if current != before or current_language != before_language:
                        if applied_voice is None or current == applied_voice:
                            tts.setVoice(before, _async=True).value()
                        if (self.call(tts, "getVoice") != before
                                or self.call(tts, "getLanguage") != before_language):
                            raise RuntimeError("Original speech voice and language were not restored")
            finally:
                with self.speech_dispatch_lock:
                    self.selecting_speech.discard(stopped)

    def fence_speech_selection(self):
        with self.speech_dispatch_lock:
            for stopped in self.selecting_speech:
                stopped.set()

    def stop(self):
        self.fence_speech_selection()
        self.safety.stopAll(_async=True).value(1000)

    def prepare_trajectory(self, payload):
        if not valid_trajectory(payload) or not self.motion:
            raise ValueError("Invalid or unavailable trajectory")
        catalog = dict((joint["name"], joint) for joint in self.motion.joints)
        for name, values in zip(payload["names"], payload["angles"]):
            joint = catalog.get(name)
            if not joint or not joint["writable"]:
                raise ValueError("Unknown or unavailable joint")
            if set(joint["coupled_with"]) & set(payload["names"]):
                raise ValueError("Duplicate coupled motor target")
            for peer in [name] + joint["coupled_with"]:
                bounds = catalog[peer]
                if not bounds["writable"] or not all(bounds["minimum"] <= value <= bounds["maximum"] for value in values):
                    raise ValueError("Joint target outside limits")
        self.require_stiff(payload["names"])
        if "gesture" in payload:
            self.prepare_gesture(payload)

    def prepare_gesture(self, payload):
        if not self.motion or not self.safety_motion:
            raise ValueError("Physical gesture execution is unavailable")
        names, gesture = payload["names"], payload["gesture"]
        expected = gesture["required_posture"]
        measured = self.call(self.motion.motion, "getAngles", names, True)
        if (len(measured) != len(names) or not all(isinstance(value, numbers.Real)
                and not isinstance(value, bool) and abs(value - start) <= 0.1
                for value, start in zip(measured, gesture["measured_start"]))
                or self.call(self.motion.motion, "moveIsActive") is not False
                or expected is not None and (not self.posture or self.posture.sample() != expected)):
            error = ValueError("The native gesture starting pose changed before dispatch")
            error.code = "precondition_failed"
            raise error

    def require_stiff(self, names):
        awake = self.call(self.motion.motion, "robotIsWakeUp")
        stiffness = self.call(self.motion.motion, "getStiffnesses", names)
        if awake is not True or len(stiffness) != len(names) or not all(isinstance(v, numbers.Real) and not isinstance(v, bool) and 0 < v <= 1 for v in stiffness):
            error = ValueError("Motion requires an awake robot and stiff target joints")
            error.code = "precondition_failed"
            raise error

    def trajectory(self, payload):
        return self.motion.motion.angleInterpolation(payload["names"], payload["angles"], payload["times"], True, _async=True)

    def joint_control_available(self):
        return bool(self.motion and self.safety_motion)

    def velocity_control_available(self):
        return bool(self.locomotion and self.locomotion.catalog["available"])

    def validate_joint_target(self, payload):
        if not self.motion:
            raise ValueError("Motion service unavailable")
        catalog = dict((joint["name"], joint) for joint in self.motion.joints)
        resources = set()
        for name, value in zip(payload["names"], payload["angles"]):
            joint = catalog.get(name)
            if not joint or not joint["writable"] or set(joint["coupled_with"]) & set(payload["names"]):
                raise ValueError("Unknown, unavailable or duplicate coupled target")
            for peer in [name] + joint["coupled_with"]:
                bounds = catalog[peer]
                if not bounds["writable"] or not bounds["minimum"] <= value <= bounds["maximum"]:
                    raise ValueError("Joint target outside limits")
                resources.add(peer)
        return sorted(resources)

    def prepare_joint_target(self, payload):
        self.validate_joint_target(payload)
        self.require_stiff(payload["names"])

    def set_joint_target(self, payload):
        return self.motion.motion.setAngles(payload["names"], payload["angles"], payload["speed"], _async=True)

    def hold_joints(self, names, safety_motion=None):
        motion = safety_motion if safety_motion is not None else self.safety_motion
        start = monotonic()
        angles = motion.getAngles(names, True, _async=True).value(150)
        if (len(angles) != len(names) or not all(isinstance(v, numbers.Real) and not isinstance(v, bool)
                and v == v and abs(v) != float("inf") for v in angles) or monotonic() - start > 0.15):
            raise ValueError("Fresh measured joint targets unavailable for hold")
        payload = {"names": names, "angles": angles, "speed": 0.1}
        self.validate_joint_target(payload)
        motion.setAngles(names, angles, 0.1, _async=True).value(150)
        deadline = monotonic() + 0.30
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ValueError("Native hold targets were not confirmed")
            commanded = motion.getAngles(names, False, _async=True).value(max(1, int(remaining * 1000)))
            if (len(commanded) != len(angles) or not all(isinstance(v, numbers.Real) and not isinstance(v, bool)
                    and v == v and abs(v) != float("inf") for v in commanded)):
                raise ValueError("Invalid native hold readback")
            if monotonic() <= deadline and all(abs(v - target) <= 0.01 for v, target in zip(commanded, angles)):
                break
            time.sleep(min(0.02, max(0, deadline - monotonic())))
        return {"required": True, "confirmed": True,
                "mechanism": "fresh_measured_target", "speed": 0.1,
                "acquisition_to_confirmation_ms": (monotonic() - start) * 1000}

    def prepare_motion_action(self, payload):
        if not valid_motion_action(payload) or not self.motion:
            raise ValueError("Invalid or unavailable motion action")
        names = set(payload["names"])
        if names - set(self.motion.names):
            raise ValueError("Unknown joint")
        kind = payload["kind"]
        if kind != "stiffness" and names != set(self.motion.names):
            raise ValueError("Whole-body action must declare all joints")
        if kind == "walk":
            if not self.locomotion:
                raise LocomotionError("unsupported", "Walking unavailable")
            self.locomotion.prepare(payload["move"])
        if kind == "stiffness":
            for joint in self.motion.joints:
                if joint["name"] in names and set(joint["coupled_with"]) & names:
                    raise ValueError("Duplicate coupled motor target")
        if kind == "posture":
            if not self.posture or payload["name"] not in self.posture.names:
                raise ValueError("Unknown or unavailable posture")
            self.require_stiff([name for name in payload["names"] if name not in ("LHand", "RHand")])

    def motion_action(self, payload):
        kind = payload["kind"]
        if kind == "walk":
            return self.locomotion.dispatch(payload["move"])
        if kind == "stiffness":
            return self.motion.motion.stiffnessInterpolation(payload["names"], payload["values"], [payload["duration"]] * len(payload["names"]), _async=True)
        if kind == "posture":
            return self.posture.posture.goToPosture(payload["name"], payload["speed"], _async=True)
        if kind == "wake":
            return self.motion.motion.wakeUp(_async=True)
        return self.motion.motion.rest(_async=True)

    def stop_motion(self, names, stop_posture=False):
        futures = []
        deadline = monotonic() + 0.5
        if self.safety_motion:
            expanded = set(self.motion.names if "Body" in names else names)
            for joint in self.motion.joints:
                if joint["name"] in expanded:
                    expanded.update(joint["coupled_with"])
            futures.append(self.safety_motion.killTasksUsingResources(sorted(expanded), _async=True))
        if stop_posture and self.safety_posture:
            futures.append(self.safety_posture.stopMove(_async=True))
        for future in futures:
            future.value(max(1, int((deadline - monotonic()) * 1000)))

    def close(self):
        self.fence_speech_selection()
        self._connected.clear()
        self.speech_probe = None
        self.speech_retry_seconds = 1
        self.next_speech_probe = 0
        self.tts = self.safety = None
        self.locomotion = self.odometry = None
        self.motion = self.safety_motion = self.posture = self.safety_posture = None
        self.passive_sensors = None
        self.boot_retry_seconds = 1
        self.next_boot_probe = 0
        self.boot_result = None
        self.lights = None
        self.animated_speech = None
        if self.behaviors:
            self.behaviors.close()
            self.behaviors = None
        if self.faces:
            self.faces.close()
            self.faces = None
        if self.landmarks:
            self.landmarks.close()
            self.landmarks = None
        if self.people:
            self.people.close()
            self.people = None
        if self.tracker:
            self.tracker.cleanup()
            self.tracker = None
        if self.camera:
            self.camera.invalidate()
            self.camera.cleanup()
            self.camera = None
        if self.microphone:
            self.microphone.invalidate()
            self.microphone.cleanup()
            self.microphone = None
        self.speaker = None
        if self.sonar:
            self.sonar.close()
            self.sonar = None
        if self.recognition:
            self.recognition.close()
            self.recognition = None
        if self.speech_activity:
            self.speech_activity.close()
            self.speech_activity = None
        if self.motion_events:
            self.motion_events.close()
            self.motion_events = None
        for subscriber, link, _ in self.subscribers:
            try:
                subscriber.signal.disconnect(link)
            except Exception:
                pass
        self.subscribers = []
        for session in (self.session, self.safety_session):
            if session:
                try:
                    session.close()
                except Exception:
                    pass
        self.session = None
        self.safety_session = None


class FixtureSpeech(object):
    def __init__(self, memory):
        self.memory = memory
        self.stop_event = threading.Event()
        self.calls = 0
        self.voice = "default"

    def say(self, text, *languages):
        self.last_selection = (self.voice, languages[0] if languages else self.getLanguage())
        self.calls += 1
        self.stop_event.clear()
        self.memory.sources[SpeechActivity.events[0]].signal(1)
        return threaded_future(self._finish, 30 if "[fixture:block]" in text else 0.15)

    def _finish(self, duration):
        self.stop_event.wait(duration)
        self.memory.sources[SpeechActivity.events[2 if self.stop_event.is_set() else 1]].signal(1)

    def getAvailableLanguages(self):
        return ["English", "Japanese"]

    def getAvailableVoices(self):
        return ["default", "fixture-japanese"]

    def getLanguage(self):
        return "English" if self.voice == "default" else "Japanese"

    def getVoice(self):
        return self.voice

    def setVoice(self, voice):
        if voice not in self.getAvailableVoices():
            raise ValueError("Unknown voice")
        if voice == "default" and self.voice != voice:
            time.sleep(1.5)  # Model a restore that outlasts the priority stop acknowledgement.
        self.voice = voice

    def setLanguage(self, language):
        self.setVoice(dict(zip(self.getAvailableLanguages(), self.getAvailableVoices()))[language])

    def stopAll(self):
        self.stop_event.set()


class FixtureAnimatedSpeech(object):
    def __init__(self, speech, motion):
        self.speech = speech
        self.motion = motion

    def say(self, text, configuration):
        if configuration != {"bodyLanguageMode": "contextual"} or "^" in text:
            raise ValueError("Unexpected animated speech configuration")
        duration = 30 if "[fixture:block]" in text else 0.15
        animation = threading.Thread(target=self.motion._run,
                                     args=(self.motion.names, duration, lambda: None))
        animation.start()
        self.speech.say(text, self.speech.getLanguage()).value()
        animation.join()


class FixtureTouch(object):
    def __init__(self):
        self.signal = qi.Signal("m")


class FixtureMemory(object):
    def __init__(self):
        self.sources = dict((event, FixtureTouch()) for event in TOUCH)
        self.sources.update((event, FixtureTouch()) for event in ["PostureChanged", "PostureFamilyChanged", "ALMotion/RobotIsFalling", "robotHasFallen"])
        self.sources.update((event, FixtureTouch()) for event in ["WordRecognized", "ALSpeechRecognition/ActiveListening", FACE_EVENT, LANDMARK_EVENT, PEOPLE_EVENT, BEHAVIOR_EVENT])
        self.sources.update((event, FixtureTouch()) for event in SpeechActivity.events)
        self.values = dict((key, 0) for key in MEMORY_KEYS)
        self.values[BATTERY_KEY] = 76
        self.values.update(zip(SONAR_KEYS, [0.4, 1.2]))
        for item in passive_definitions(FixtureMotion().names):
            self.values[item["memory_keys"][0]] = (1 if item["value_type"] == "boolean" else
                35.0 if item["unit"] == "degC" else 0.5 if item["unit"] == "kg" else 0.0)

    def getDataListName(self):
        return list(self.values)

    def getEventList(self):
        return list(self.sources)

    def subscriber(self, event):
        return self.sources[event]

    def getListData(self, keys):
        return [self.values.get(key) for key in keys]

    def getData(self, key):
        return self.values.get(key)

    def toggle(self, index):
        item = CONTACTS[index % len(CONTACTS)]
        key = item["memory_keys"][0]
        self.values[key] = 1 - self.values[key]
        self.sources[item["event"]].signal(self.values[key])


class FixtureDriver(NativeDriver):
    """Real SDK calls/signals against local services; never connects to robot hardware."""

    def __init__(self, observe, lock=None):
        self.server = qi.Session()
        self.server.listenStandalone("tcp://127.0.0.1:0")
        self.memory_impl = FixtureMemory()
        self.work_impl = qi.multiThreaded()(FixtureSpeech)(self.memory_impl)
        self.motion_impl = qi.multiThreaded()(FixtureMotion)()
        self.posture_impl = qi.multiThreaded()(FixturePosture)(self.motion_impl)
        self.animated_impl = qi.multiThreaded()(FixtureAnimatedSpeech)(self.work_impl, self.motion_impl)
        self.autonomy_impl = qi.multiThreaded()(FixtureAutonomy)()
        self.recognition_impl = qi.multiThreaded()(FixtureRecognition)(self.memory_impl)
        self.sonar_impl = qi.multiThreaded()(FixtureSonar)()
        self.video_impl = qi.multiThreaded()(FixtureVideo)()
        self.audio_impl = qi.multiThreaded()(FixtureAudio)(self.server)
        self.faces_impl = qi.multiThreaded()(FixtureFaces)(self.memory_impl)
        self.landmarks_impl = qi.multiThreaded()(FixtureLandmarks)(self.memory_impl)
        self.people_impl = qi.multiThreaded()(FixturePeople)(self.memory_impl)
        self.tracker_impl = FixtureTracker()
        self.lights_impl = qi.multiThreaded()(FixtureLights)(self.memory_impl)
        self.behaviors_impl = qi.multiThreaded()(FixtureBehaviors)(self.memory_impl)
        self.face_sequence = 0
        self.contact_index = 0
        self.server.registerService("ALTextToSpeech", self.work_impl)
        self.server.registerService("ALMemory", self.memory_impl)
        self.server.registerService("ALMotion", self.motion_impl)
        self.server.registerService("ALAnimatedSpeech", self.animated_impl)
        self.server.registerService("ALRobotPosture", self.posture_impl)
        self.server.registerService("ALAutonomousLife", self.autonomy_impl)
        self.server.registerService("ALSpeechRecognition", self.recognition_impl)
        self.server.registerService("ALSonar", self.sonar_impl)
        self.server.registerService("ALVideoDevice", self.video_impl)
        self.server.registerService("ALAudioDevice", self.audio_impl)
        self.server.registerService("ALFaceDetection", self.faces_impl)
        self.server.registerService("ALLandMarkDetection", self.landmarks_impl)
        self.server.registerService("ALPeoplePerception", self.people_impl)
        self.server.registerService("ALTracker", self.tracker_impl)
        self.server.registerService("ALLeds", self.lights_impl)
        self.server.registerService("ALBehaviorManager", self.behaviors_impl)
        super(FixtureDriver, self).__init__(self.server.endpoints()[0], observe, lock)
        self.last_touch = time.time()

    def connect(self):
        result = super(FixtureDriver, self).connect()
        result.update(name="Native SDK fixture", model="simulated", naoqi_version="fixture")
        return result

    def sample_sensors(self, memory, passive_sensors, sonar=None):
        self.face_sequence += 1
        self.faces_impl.sample(self.face_sequence)
        self.landmarks_impl.sample(self.face_sequence)
        self.people_impl.sample(self.face_sequence)
        if time.time() - self.last_touch >= 0.5:
            self.last_touch = time.time()
            self.memory_impl.toggle(self.contact_index // 2)
            observations = [("PostureChanged", "StandInit"), ("PostureFamilyChanged", "Standing"),
                            ("ALMotion/RobotIsFalling", True), ("robotHasFallen", True)]
            event, value = observations[self.contact_index % len(observations)]
            self.memory_impl.sources[event].signal(value)
            if self.recognition_impl.vocabulary:
                self.recognition_impl.emit([self.recognition_impl.vocabulary[0], 0.9])
            self.contact_index += 1
        return super(FixtureDriver, self).sample_sensors(memory, passive_sensors, sonar)
