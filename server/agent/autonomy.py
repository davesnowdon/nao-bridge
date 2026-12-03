"""Explicit autonomy settings, with observed read-back and guarded rollback."""
from __future__ import print_function

import logging


ABILITIES = {
    "basic_awareness": "BasicAwareness",
    "background_movement": "BackgroundMovement",
    "listening_movement": "ListeningMovement",
    "speaking_movement": "SpeakingMovement",
    "autonomous_blinking": "AutonomousBlinking",
}
SETTINGS = set(ABILITIES) | set(["life_state", "breathing", "idle_posture", "awareness_running"])
WRITABLE_LIFE_STATES = ("disabled", "solitary")
LIFE_WRITE_TIMEOUT_MS = 8000
MISSING_SERVICE_PROBES = 6
LOG = logging.getLogger(__name__)

LIFE_PROBES = [("life_state", "getState", "setState", [], "life_state")] + [
    (name, "getAutonomousAbilityEnabled", "setAutonomousAbilityEnabled", [native], "ability_enabled")
    for name, native in sorted(ABILITIES.items())
]
MOTION_PROBES = [
    ("breathing", "getBreathEnabled", "setBreathEnabled", ["Body"], "body_animation_enabled"),
    ("idle_posture", "getIdlePostureEnabled", "setIdlePostureEnabled", ["Body"], "body_animation_enabled"),
]
AWARENESS_PROBES = [
    ("awareness_running", "isAwarenessRunning", "startAwareness", [], "awareness_running"),
]


def valid_autonomy(payload):
    required = {"settings", "allow_partial"}
    if not isinstance(payload, dict) or not required <= set(payload) <= required | {"unavailable_settings"}:
        return False
    settings = payload["settings"]
    unavailable = payload.get("unavailable_settings", [])
    return (isinstance(payload["allow_partial"], bool) and isinstance(settings, dict)
            and bool(settings) and not set(settings) - SETTINGS
            and isinstance(unavailable, list) and (not unavailable or payload["allow_partial"])
            and all(name in tuple(settings) for name in unavailable)
            and all(value in WRITABLE_LIFE_STATES if name == "life_state"
                    else isinstance(value, bool) for name, value in settings.items()))


def valid_restoration(payload):
    if not isinstance(payload, dict) or set(payload) != {"settings"}:
        return False
    settings = payload["settings"]
    if not isinstance(settings, dict) or not settings:
        return False
    if any(not isinstance(item, dict) or set(item) != {"before", "applied"}
           or item["before"] == item["applied"] for item in settings.values()):
        return False
    return all(valid_autonomy({"allow_partial": True,
                               "settings": dict((name, item[key]) for name, item in settings.items())})
               for key in ("before", "applied"))


class TransitionStopped(Exception):
    pass


class SafeguardActive(Exception):
    pass


class Autonomy(object):
    def __init__(self, session, call, clock):
        self.session = session
        self.call = call
        self.clock = clock
        self.controls = {}
        self.catalog = {
            name: {"type": "string" if name == "life_state" else "boolean",
                   "values": list(WRITABLE_LIFE_STATES) if name == "life_state" else [False, True],
                   "status": "unavailable", "reason": "native_control_unavailable", "mechanism": None}
            for name in SETTINGS
        }
        self.pending = set(SETTINGS)
        self.missing_probes = {}
        self.retry_seconds = 1.0
        self.publish_catalog = False
        self.discover()
        self.next_probe = self.clock() + self.retry_seconds

    def discover(self):
        self.probe("ALAutonomousLife", LIFE_PROBES)
        self.probe("ALMotion", MOTION_PROBES)
        if "basic_awareness" not in self.controls and "basic_awareness" not in self.pending:
            self.probe("ALBasicAwareness", AWARENESS_PROBES)
        elif "basic_awareness" in self.controls:
            self.pending.discard("awareness_running")
            self.catalog["awareness_running"] = dict(
                self.catalog["awareness_running"], reason="native_control_unavailable")

    def probe(self, service_name, definitions):
        candidates = [item for item in definitions if item[0] in self.pending]
        if not candidates:
            return
        try:
            service = self.session.service(service_name, _async=True).value(1000)
        except Exception as error:
            LOG.debug("Autonomy service discovery unconfirmed for %s", service_name, exc_info=True)
            absent = ("Cannot find service '%s' in index" % service_name) in str(error)
            count = self.missing_probes.get(service_name, 0) + 1 if absent else 0
            self.missing_probes[service_name] = count
            for name, _, _, _, _ in candidates:
                if count >= MISSING_SERVICE_PROBES:
                    self.pending.discard(name)
                    self.catalog[name] = dict(self.catalog[name], reason="native_control_unavailable")
                else:
                    self.catalog[name] = dict(self.catalog[name], reason="native_discovery_unconfirmed")
            return
        self.missing_probes.pop(service_name, None)
        for name, getter, setter, args, mechanism in candidates:
            try:
                getattr(service, setter)
                if name == "awareness_running":
                    getattr(service, "stopAwareness")
                self.validate_value(name, self.call(service, getter, *args))
            except AttributeError:
                self.pending.discard(name)
                self.catalog[name] = dict(self.catalog[name], reason="native_control_unavailable")
                continue
            except Exception:
                LOG.debug("Autonomy setting discovery unconfirmed for %s", name, exc_info=True)
                self.catalog[name] = dict(self.catalog[name], reason="native_discovery_unconfirmed")
                continue
            write_args = [] if name in ("life_state", "awareness_running") else args
            self.controls[name] = (service, getter, args, setter, write_args)
            self.catalog[name] = dict(self.catalog[name], status="available", reason=None, mechanism=mechanism)
            self.pending.discard(name)

    def validate_value(self, name, value):
        if name == "life_state":
            if value not in ("disabled", "solitary", "interactive", "safeguard"):
                raise ValueError("Unknown native life state")
        elif not isinstance(value, bool):
            raise ValueError("Invalid native autonomy boolean")
        return value

    def read(self, name):
        service, getter, args, _, _ = self.controls[name]
        return self.validate_value(name, self.call(service, getter, *args))

    def sample(self):
        if self.pending and self.clock() >= self.next_probe:
            # Use the autonomy sampler so discovery cannot delay sensor or motion reads.
            previous = dict(self.catalog)
            self.discover()
            self.publish_catalog = self.publish_catalog or previous != self.catalog
            self.retry_seconds = min(self.retry_seconds * 2, 30.0)
            self.next_probe = self.clock() + self.retry_seconds
        values, unavailable = {}, {}
        for name in sorted(SETTINGS):
            try:
                values[name] = self.read(name)
            except Exception:
                values[name] = None
                unavailable[name] = ("native_sample_unavailable" if name in self.controls else
                                     "native_discovery_unconfirmed" if name in self.pending else
                                     "unsupported")
        sample = {"settings": values, "unavailable": unavailable}
        if self.publish_catalog:
            # Repeat on this connection so a dropped sample cannot hide recovered controls.
            sample["_catalog"] = dict(self.catalog)
        return sample

    def prepare(self, payload):
        if not valid_autonomy(payload):
            raise ValueError("Invalid autonomy request")
        available = set(self.controls) - set(payload.get("unavailable_settings", []))
        missing = set(payload["settings"]) - available
        if not set(payload["settings"]) & available:
            raise ValueError("No requested autonomy setting is available")
        if missing and not payload["allow_partial"]:
            raise ValueError("Unavailable autonomy settings: " + ", ".join(sorted(missing)))
        # Read every applicable before-value before the first mutation.
        try:
            before = dict((name, self.read(name)) for name in payload["settings"] if name in available)
        except Exception:
            error = ValueError("Fresh autonomy before-values are unavailable")
            error.code = "precondition_failed"
            raise error
        if before.get("life_state") == "safeguard" and payload["settings"].get("life_state") != "safeguard":
            error = ValueError("Cannot override the native safeguard state")
            error.code = "precondition_failed"
            raise error
        return before

    def write(self, name, value, dispatch):
        if name == "life_state" and self.read(name) == "safeguard":
            raise SafeguardActive()
        service, _, _, method, args = self.controls[name]
        if name == "awareness_running":
            method, args = ("startAwareness" if value else "stopAwareness"), []
        else:
            args = args + [value]
        dispatch(service, method, args)

    def transition(self, payload, before, dispatch):
        results, changed = [], []
        outcome = "succeeded"
        ordered = sorted(payload["settings"], key=lambda name: (name != "life_state", name))
        for name in ordered:
            target = payload["settings"][name]
            item = {"setting": name, "requested": target, "before": before.get(name),
                    "observed": None, "status": "skipped", "reason": None}
            results.append(item)
            if name not in before:
                item["reason"] = "unsupported"
                continue
            if outcome != "succeeded":
                item["reason"] = "transition_stopped"
                continue
            try:
                current = self.read(name)
                if current == target:
                    item.update(status="unchanged", observed=current)
                    continue
                item["before"] = current
                self.write(name, target, dispatch)
                item.update(status="applied")
                current = self.read(name)
                item["observed"] = current
                if current == target:
                    changed.append(item)
                else:
                    item.update(status="failed", reason="readback_mismatch")
                    outcome = "failed"
            except TransitionStopped:
                item.update(reason="authority_lost_or_stop_requested")
                outcome = "cancelled"
            except SafeguardActive:
                item.update(status="failed", reason="native_safeguard_active")
                outcome = "failed"
            except Exception:
                item.update(status="unknown", reason="native_result_unconfirmed")
                outcome = "unknown"
        if outcome == "failed":
            for item in reversed(changed):
                try:
                    if item["setting"] == "life_state" and item["before"] not in WRITABLE_LIFE_STATES:
                        item["rollback"] = "skipped_not_restorable"
                        continue
                    if self.read(item["setting"]) != item["requested"]:
                        item["rollback"] = "skipped_external_change"
                        continue
                    self.write(item["setting"], item["before"], dispatch)
                    observed = self.read(item["setting"])
                    item.update(observed=observed, rollback="restored" if observed == item["before"] else "readback_mismatch")
                    if observed != item["before"]:
                        outcome = "unknown"
                except TransitionStopped:
                    item["rollback"] = "skipped_authority_lost"
                except SafeguardActive:
                    item["rollback"] = "skipped_safeguard_active"
                except Exception:
                    item["rollback"] = "unknown"
                    outcome = "unknown"
        return {"outcome": outcome, "settings": results, "backend": "naoqi"}

    def restore(self, payload, dispatch):
        results = []
        outcome = "succeeded"
        # Restore life last. A life change can itself start native activity.
        for name in sorted(payload["settings"], key=lambda name: (name == "life_state", name)):
            entry = payload["settings"][name]
            item = dict(entry, setting=name, observed=None, status="skipped", reason=None)
            results.append(item)
            if outcome != "succeeded":
                item["reason"] = "restoration_stopped"
                continue
            if name not in self.controls:
                item["reason"] = "unsupported"
                continue
            try:
                if "life_state" in self.controls and self.read("life_state") == "safeguard":
                    item["reason"] = "native_safeguard_active"
                    continue
                item["observed"] = self.read(name)
            except Exception:
                item["reason"] = "fresh_value_unavailable"
                continue
            if item["observed"] != entry["applied"]:
                item["reason"] = "external_change"
                continue
            try:
                self.write(name, entry["before"], dispatch)
                item["observed"] = self.read(name)
                if item["observed"] == entry["before"]:
                    item["status"] = "restored"
                else:
                    item.update(status="unknown", reason="readback_mismatch")
                    outcome = "unknown"
            except TransitionStopped:
                item["reason"] = "authority_lost_or_stop_requested"
                outcome = "cancelled"
            except SafeguardActive:
                item["reason"] = "native_safeguard_active"
            except Exception:
                item.update(observed=None, status="unknown", reason="native_result_unconfirmed")
                outcome = "unknown"
        return {"outcome": outcome, "settings": results, "backend": "naoqi"}


class FixtureAutonomy(object):
    def __init__(self):
        self.state = "solitary"
        self.abilities = dict((name, True) for name in ABILITIES.values())

    def getState(self):
        return self.state

    def setState(self, state):
        self.state = state

    def getAutonomousAbilityEnabled(self, name):
        return self.abilities[name]

    def setAutonomousAbilityEnabled(self, name, enabled):
        self.abilities[name] = enabled
