"""Guided speech and contact checks over public HTTP/SSE."""

import argparse
import asyncio
import json
import math
import platform
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator, FormatChecker

TERMINAL = {"succeeded", "cancelled", "failed", "unknown"}
CORE_CHECKS = [
    "discovery, readiness and fresh state",
    "speech defaults, settings and duplicate-request identity",
    "cancel protocol outcome",
    "stop protocol outcome",
    "fresh speech after cancellation and stop",
    *["two independent touch subscribers: " + sensor for sensor in ("front", "middle", "rear")],
    "remaining subscriber after deleting the first",
    "fresh touch after SSE reset",
    "SSE reconnect explicitly reports reset",
    "session renewal during guided checks",
    "session cleanup",
]
FAULT_CHECKS = ["network loss", "network recovery", "bridge restart"]
HAND_FOOT_CONTACTS = {
    "touch.hand.left.back": "back of the left hand",
    "touch.hand.right.back": "back of the right hand",
    "bumper.left": "front of the left foot bumper",
    "bumper.right": "front of the right foot bumper",
}
TIMING_GROUPS = ("sensors", "joints", "motion")
TIMING_SECONDS = 10
TIMING_CHECK = "shared state sampling cadence, age and skew"


def contact_check(sensor_id):
    return "state and two SSE subscribers: " + sensor_id


def body_evidence(state):
    groups = state["groups"]

    def fresh(name):
        group = groups[name]
        return (group.get("value") or {}) if group["quality"] == "fresh" else {}

    joints = fresh("joints")
    angles = joints.get("measured", {})
    legs = {}
    for side in ("L", "R"):
        knee = angles.get(side + "KneePitch")
        hip = angles.get(side + "HipPitch")
        if knee is None or hip is None:
            continue
        knee, hip = math.degrees(knee), math.degrees(hip)
        if knee < 25 and hip > -20:
            label = "standing"
        elif knee > 100 and -55 <= hip <= -30:
            label = "crouched"
        elif 65 <= knee <= 95 and hip < -75:
            label = "sitting"
        else:
            label = "between postures"
        legs[side] = {"knee_deg": round(knee, 1), "hip_deg": round(hip, 1), "shape": label}
    posture = None
    if len(legs) == 2:
        posture = legs["L"]["shape"] if legs["L"]["shape"] == legs["R"]["shape"] else "asymmetric"
    stiffness = joints.get("stiffness", {})
    return {
        "native_posture": fresh("motion").get("posture"),
        "posture_family": fresh("motion").get("posture_family"),
        "awake": fresh("motion").get("awake"),
        "leg_shape": posture,
        "legs": legs,
        "max_stiffness": max(stiffness.values(), default=None),
        "life_state": fresh("autonomy").get("settings", {}).get("life_state"),
        "group_quality": {name: group["quality"] for name, group in groups.items()},
    }


def p95_ms(values):
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 2) if values else None


def longest_gap_ms(stamps):
    return round(max(b - a for a, b in pairwise(stamps)), 2) if len(stamps) > 1 else None


def sampling_metrics(samples, accepted_rate, group_names=TIMING_GROUPS):
    states = [sample["state"] for sample in samples]
    publication = [sample["sent_bridge_ms"] for sample in samples]
    duration_ms = publication[-1] - publication[0]
    groups = {}
    for name in group_names:
        observed = [state["groups"][name] for state in states]
        fresh = [group for group in observed if group["quality"] == "fresh"]
        stamps = sorted(
            {
                group["sampled_bridge_time_ms"]
                for group in fresh
                if group["sampled_bridge_time_ms"] is not None
            }
        )
        age = [group["age_ms"] for group in fresh if group["age_ms"] is not None]
        all_ages = [group["age_ms"] for group in observed if group["age_ms"] is not None]
        groups[name] = {
            "fresh_frames": len(fresh),
            "distinct_fresh_samples": len(stamps),
            "observed_hz": round((len(stamps) - 1) * 1000 / (stamps[-1] - stamps[0]), 2)
            if len(stamps) >= 2
            else None,
            "age_p95_ms": p95_ms(age),
            "age_max_ms": round(max(all_ages), 2) if all_ages else None,
            "sample_gap_max_ms": longest_gap_ms(stamps),
        }
    skew = []
    for state in states:
        group_values = [state["groups"][name] for name in group_names]
        stamps = [group["sampled_bridge_time_ms"] for group in group_values]
        if all(group["quality"] == "fresh" for group in group_values) and None not in stamps:
            skew.append(max(stamps) - min(stamps))
    return {
        "accepted_rate_hz": accepted_rate,
        "elapsed_s": round(duration_ms / 1000, 3),
        "frames": len(states),
        "coalesced_samples": sum(sample["skipped_samples"] for sample in samples),
        "delivery_hz": round((len(states) - 1) * 1000 / duration_ms, 2)
        if duration_ms > 0
        else None,
        "bridge_gap_max_ms": longest_gap_ms(publication),
        "receipt_gap_max_ms": longest_gap_ms([sample["client_received_ms"] for sample in samples]),
        "bridge_queue_p95_ms": p95_ms(
            [
                max(0, sent - state["bridge_time_ms"])
                for sent, state in zip(publication, states, strict=True)
            ]
        ),
        "groups": groups,
        "all_groups_fresh_frames": len(skew),
        "group_start_skew_p95_ms": p95_ms(skew),
    }


def sensor_acquisition_metrics(samples):
    windows = {}
    for sample in samples:
        state = sample["state"]
        start = state["groups"]["sensors"]["sampled_bridge_time_ms"]
        end = state["acquisition_finished_bridge_time_ms"]
        if start is not None and end is not None:
            windows[start] = end - start
    return {
        "distinct_samples": len(windows),
        "duration_p95_ms": p95_ms(windows.values()),
        "duration_max_ms": round(max(windows.values()), 2) if windows else None,
    }


class ObservationFailed(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


async def prompt(message):
    # An async stdin reader lets renewals continue and Ctrl-C cancel a pending prompt.
    print(message, flush=True)
    loop = asyncio.get_running_loop()
    ready = loop.create_future()

    def readable():
        if not ready.done():
            ready.set_result(sys.stdin.readline())

    loop.add_reader(sys.stdin.fileno(), readable)
    try:
        answer = await ready
    finally:
        loop.remove_reader(sys.stdin.fileno())
    if not answer or answer.strip().lower() == "q":
        raise RuntimeError("Operator ended the run")
    return answer.strip()


class Evidence:
    def __init__(self, directory, metadata):
        directory.mkdir(parents=True, exist_ok=False)
        self.directory = directory
        self.file = (directory / "evidence.jsonl").open("w")
        self.started = time.monotonic()
        self.summary = {
            "started_at": datetime.now(UTC).isoformat(),
            "metadata": metadata,
            "automation": "running",
            "hardware_acceptance": "incomplete",
            "checks": [
                {"name": name, "result": "not tested"}
                for name in [
                    *CORE_CHECKS,
                    *(
                        contact_check(sensor)
                        for sensor in HAND_FOOT_CONTACTS
                        if metadata.get("hand_foot")
                    ),
                    *([TIMING_CHECK] if metadata.get("sample_timing") else []),
                    *FAULT_CHECKS,
                ]
            ],
            "observations": [],
        }
        self.save()

    def record(self, kind, **data):
        self.file.write(
            json.dumps(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "elapsed_s": self.elapsed(),
                    "kind": kind,
                    **data,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        self.file.flush()

    def elapsed(self):
        return round(time.monotonic() - self.started, 3)

    def save(self):
        path = self.directory / "summary.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.summary, indent=2) + "\n")
        temporary.replace(path)
        self.write_report()

    def write_report(self):
        summary = self.summary
        metadata = summary["metadata"]
        robot = summary.get("robot", {})
        scope = "connection, speech and head touch"
        if metadata.get("sample_timing"):
            scope = "shared state sampling over SSE"
            if metadata.get("with_sonar"):
                scope += " with a managed sonar observer"
        elif metadata.get("hand_foot_only"):
            scope = "connection, hand-back and foot-bumper state and events"
        elif metadata.get("hand_foot"):
            scope += ", plus hand-back and foot-bumper state and events"
        lines = [
            "# Robot test report",
            "",
            "Result: **" + summary.get("result", "RUNNING") + "**",
            "",
            "Scope: " + scope + ".",
            "",
            "| Check | Result |",
            "| --- | --- |",
        ]
        for check in summary["checks"]:
            result = check["result"].upper()
            if "detail" in check:
                result += " (" + check["detail"] + ")"
            lines.append(f"| {check['name']} | {result} |")
        if not (metadata.get("hand_foot_only") or metadata.get("sample_timing")):
            lines += ["", "## What you observed", ""]
            for item in summary["observations"]:
                outcome = {"y": "PASS", "n": "FAIL", "s": "NOT OBSERVED"}[item["answer"].lower()]
                lines.append(f"- {outcome}: {item['question']}")
            if len(summary["observations"]) < 4:
                lines.append("- Remaining listening checks: NOT TESTED.")
        if body := summary.get("body"):
            life_history = ", ".join(
                f"{row['sampled_bridge_time_ms']:.0f} {row['state'] or 'unavailable'}"
                for row in body["life_observations"]
            )
            lines += [
                "",
                "## Observed body",
                "",
                f"Native posture: {body['native_posture'] or 'unavailable'}. "
                f"Posture family: {body['posture_family'] or 'unavailable'}. "
                f"Leg shape: {body['leg_shape'] or 'unavailable'}. "
                f"Awake: {body['awake']}. Maximum joint stiffness: {body['max_stiffness']}.",
                f"Observed Life state: {body['life_state']}.",
                "Life observations on this connection (bridge milliseconds): "
                + (life_history or "none observed"),
            ]
        if timing := summary.get("sample_timing"):
            lines += [
                "",
                "## Sampling measurements",
                "",
                f"{timing['frames']} frames in {timing['elapsed_s']} seconds. "
                f"Accepted rate {timing['accepted_rate_hz']} Hz. "
                f"SSE frame rate {timing['delivery_hz']} Hz. "
                f"{timing['coalesced_samples']} samples coalesced.",
                "",
                f"Largest gap at bridge send {timing['bridge_gap_max_ms']} ms, "
                f"at client receipt {timing['receipt_gap_max_ms']} ms. "
                f"Bridge queue p95 {timing['bridge_queue_p95_ms']} ms.",
                "",
                "| Group | Fresh frames | Distinct fresh samples | Observed Hz | "
                "p95 fresh age (ms) | Max age (ms) | Max fresh sample gap (ms) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
            for name, values in timing["groups"].items():
                cells = (
                    name,
                    values["fresh_frames"],
                    values["distinct_fresh_samples"],
                    values["observed_hz"],
                    values["age_p95_ms"],
                    values["age_max_ms"],
                    values["sample_gap_max_ms"],
                )
                lines.append(
                    "| " + " | ".join("—" if cell is None else str(cell) for cell in cells) + " |"
                )
            skew = timing["group_start_skew_p95_ms"]
            if skew is not None:
                lines += [
                    "",
                    f"Acquisition-start skew p95 was {skew} ms "
                    f"across {timing['all_groups_fresh_frames']} fully fresh frames.",
                ]
            if acquisition := timing.get("sensor_acquisition"):
                lines += [
                    "",
                    f"Sensor-only window recorded {acquisition['distinct_samples']} distinct "
                    f"acquisitions, with p95 duration {acquisition['duration_p95_ms']} ms "
                    f"and maximum {acquisition['duration_max_ms']} ms.",
                ]
        for field in ("error", "cleanup_error"):
            if field in summary:
                lines += ["", "## " + field.replace("_", " ").title(), "", summary[field]]
        lines += [
            "",
            "## Automatically collected details",
            "",
            "```json",
            json.dumps({"started_at": summary["started_at"], "robot": robot, **metadata}, indent=2),
            "```",
            "",
            "HTTP/SSE details: [evidence.jsonl](evidence.jsonl). "
            "Machine-readable results: [summary.json](summary.json).",
            "",
            "No result here verifies motion, media, eight-stream load, in-flight network "
            "faults, agent-only loss or a frozen API on this robot. Other robot/host "
            "configurations remain untested. Physical stop latency is not measured by "
            "HTTP polling time.",
            "",
        ]
        if (self.directory / "container.log").exists():
            lines.append("Captured container output: [container.log](container.log).")
        report = self.directory / "report.md"
        temporary = report.with_suffix(".tmp")
        temporary.write_text("\n".join(lines) + "\n")
        temporary.replace(report)

    def passed(self, name):
        self.mark(name, "passed")
        print("PASS (protocol): " + name, flush=True)

    def mark(self, name, result, *, detail=None):
        check = next((item for item in self.summary["checks"] if item["name"] == name), None)
        if check is None:
            check = {"name": name}
            self.summary["checks"].append(check)
        check["result"] = result
        if detail is not None:
            check["detail"] = detail
        self.save()


class Stream:
    def __init__(self, runner, subscription, reconnect=False, *, include_samples=False):
        self.runner = runner
        self.subscription = subscription
        self.queue = asyncio.Queue(maxsize=256)
        self.include_samples = include_samples
        self.task = asyncio.create_task(self.read(reconnect))

    async def read(self, reconnect):
        headers = self.runner.headers()
        if reconnect:
            headers["Last-Event-ID"] = "hardware-check-no-replay"
        async with self.runner.http.stream(
            "GET",
            self.subscription["stream_url"],
            headers=headers,
            timeout=httpx.Timeout(20, connect=5),
        ) as response:
            require(response.status_code == 200, "SSE HTTP status: " + str(response.status_code))
            require(
                response.headers.get("content-type", "").startswith("text/event-stream"),
                "Incorrect SSE content type",
            )
            fields, data, size = {}, [], 0
            async for line in response.aiter_lines():
                size += len(line.encode()) + 1
                require(size <= 262144, "SSE frame exceeded byte bound")
                if not line:
                    if data:
                        received_ms = time.monotonic() * 1000
                        event = json.loads("\n".join(data))
                        self.runner.validate("Event", event)
                        require(
                            fields.get("id") == event["id"]
                            and fields.get("event") == event["type"],
                            "SSE envelope mismatch",
                        )
                        self.runner.evidence.record(
                            "sse", subscription=self.subscription["id"], event=event
                        )
                        # Samples remain in the evidence, not in the operator's touch queue.
                        if self.include_samples or event["type"] != "state.sample":
                            self.queue.put_nowait((event, received_ms))
                    fields, data, size = {}, [], 0
                elif not line.startswith(":"):
                    key, _, value = line.partition(":")
                    value = value.removeprefix(" ")
                    if key == "data":
                        data.append(value)
                    else:
                        fields[key] = value
        raise RuntimeError("SSE ended unexpectedly")

    async def event(self, kind, timeout=45, *, with_receipt_time=False):
        async with asyncio.timeout(timeout):
            while True:
                item = asyncio.create_task(self.queue.get())
                try:
                    done, _ = await asyncio.wait(
                        [item, self.task], return_when=asyncio.FIRST_COMPLETED
                    )
                    if self.task in done:
                        await self.task
                    event, received_ms = await item
                    if event["type"] == kind:
                        return (event, received_ms) if with_receipt_time else event
                finally:
                    item.cancel()
                    with suppress(asyncio.CancelledError):
                        await item

    def discard_pending(self):
        while not self.queue.empty():
            self.queue.get_nowait()

    async def close(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task


class Runner:
    def __init__(self, http, evidence, *, ask=prompt, rehearsal=False):
        self.http, self.evidence, self.ask = http, evidence, ask
        self.rehearsal = rehearsal
        self.schemas = None
        self.session = None
        self.lease_deadline = 0.0
        self.renewal = None
        self.renewed = asyncio.Event()
        self.streams = []
        self.robot = None

    def headers(self):
        return {"X-Session-ID": self.session["id"]} if self.session else {}

    def validate(self, name, value):
        Draft202012Validator(
            {"$defs": self.schemas["$defs"], "$ref": "#/$defs/" + name},
            format_checker=FormatChecker(),
        ).validate(value)

    async def request(
        self, method, path, body=None, *, status=200, schema=None, key=None, session_id=None
    ):
        headers = self.headers()
        if session_id:
            headers["X-Session-ID"] = session_id
        if key:
            headers["Idempotency-Key"] = key
        started = time.monotonic()
        try:
            response = await self.http.request(method, path, json=body, headers=headers)
            value = response.json() if response.content else None
            self.evidence.record(
                "http",
                method=method,
                path=path,
                request=body,
                session_id=headers.get("X-Session-ID"),
                idempotency_key=key,
                status=response.status_code,
                response=value,
                latency_ms=round((time.monotonic() - started) * 1000, 2),
            )
            require(
                response.status_code == status,
                f"{method} {path}: expected {status}, got {response.status_code}: {value}",
            )
            if schema:
                self.validate(schema, value)
            return value
        except Exception as exc:
            self.evidence.record("request_error", method=method, path=path, error=str(exc))
            raise

    async def preflight(self):
        self.schemas = await self.request("GET", "/api/schemas.json")
        self.robot = await self.request("GET", "/api/robot", schema="Robot")
        self.evidence.summary["robot"] = self.robot
        require(
            self.robot["backend"] == "naoqi" or self.rehearsal,
            "Hardware checks require backend=naoqi; --rehearsal labels simulated runs",
        )
        require(self.robot["contract_version"].split(".")[0] == "1", "Unsupported contract major")
        require(self.robot["connection"] == "connected", "Robot is not connected")
        if self.robot["backend"] != "naoqi" or self.rehearsal:
            self.evidence.summary["hardware_acceptance"] = "rehearsal_not_hardware_evidence"
        await self.request("GET", "/health/live")
        await self.request("GET", "/health/ready")
        capabilities = await self.request("GET", "/api/robot/capabilities", schema="Capabilities")
        state = await self.request(
            "GET", "/api/state?include=sensors&wait_for_fresh_ms=1000", schema="State"
        )
        require(state["groups"]["sensors"]["quality"] == "fresh", "Touch state is not fresh")
        body = await self.request(
            "GET",
            "/api/state?include=joints,motion,autonomy&wait_for_fresh_ms=1000",
            schema="State",
        )
        diagnostics = await self.request("GET", "/api/robot/diagnostics")
        self.evidence.summary["body"] = {
            **body_evidence(body),
            "life_observations": diagnostics.get("life_observations", []),
            "hottest_joint": diagnostics.get("hottest_joint"),
        }
        self.evidence.passed("discovery, readiness and fresh state")
        print(
            "Robot: {name}; model: {model}; NAOqi: {naoqi_version}".format(**self.robot), flush=True
        )
        return capabilities

    async def authority(self):
        if self.renewal and self.renewal.done():
            try:
                await self.renewal
            except Exception as exc:
                raise RuntimeError("Session renewal stopped: " + str(exc)) from exc
            raise RuntimeError("Session renewal stopped")
        if self.session:
            require(time.monotonic() < self.lease_deadline, "Session renewal deadline elapsed")
        current = await self.request("GET", "/api/robot", schema="Robot")
        for field in ("bridge_instance_id", "agent_instance_id", "connection_generation"):
            require(
                current[field] == self.robot[field], "Control identity changed; start a new run"
            )
        require(current["connection"] == "connected", "Robot connection lost")

    @staticmethod
    def confirmed_deadline(session, sent):
        # Request dispatch is conservative and does not depend on the server's wall clock.
        lease = session["lease_seconds"]
        return sent + lease - min(1.0, lease * 0.1)

    async def renew(self):
        while True:
            await asyncio.sleep(
                min(
                    self.session["renew_after_seconds"],
                    max(0, self.lease_deadline - time.monotonic()),
                )
            )
            delay = 0.1
            while True:
                sent = time.monotonic()
                remaining = self.lease_deadline - sent
                require(remaining > 0, "Session renewal deadline elapsed")
                try:
                    async with asyncio.timeout(remaining):
                        renewed = await self.request(
                            "PATCH", "/api/sessions/" + self.session["id"], {}, schema="Session"
                        )
                except httpx.TransportError:
                    await asyncio.sleep(min(delay, max(0, self.lease_deadline - time.monotonic())))
                    delay = min(1.0, delay * 2)
                    continue
                except TimeoutError as exc:
                    raise RuntimeError("Session renewal deadline elapsed") from exc
                for field in ("id", "bridge_instance_id", "connection_generation"):
                    require(renewed[field] == self.session[field], "Renewal identity changed")
                require(renewed["status"] == "active", "Session is no longer active")
                self.session = renewed
                self.lease_deadline = self.confirmed_deadline(renewed, sent)
                self.renewed.set()
                break

    async def wait(self, operation, expected, timeout=30):
        async with asyncio.timeout(timeout):
            while True:
                operation = await self.request(
                    "GET", "/api/operations/" + operation["id"], schema="Operation"
                )
                if operation["status"] in TERMINAL:
                    require(
                        operation["status"] == expected,
                        f"Operation {operation['id']}: {operation['status']}, expected {expected}",
                    )
                    return operation
                await asyncio.sleep(0.2)

    async def observe(self, question):
        while True:
            answer = await self.ask(question + " [y=yes, n=no, s=not observed; q=quit]")
            if answer.lower() in {"y", "n", "s"}:
                break
            print("Please enter y, n or s.", flush=True)
        self.evidence.summary["observations"].append({"question": question, "answer": answer})
        self.evidence.save()
        if answer.lower() == "n":
            raise ObservationFailed("Operator reported a failed physical check: " + question)

    async def speak(self, body, *, duplicate=False):
        await self.authority()
        key = uuid.uuid4().hex
        operation = await self.request(
            "POST", "/api/speech/utterances", body, status=202, schema="Operation", key=key
        )
        if duplicate:
            again = await self.request(
                "POST", "/api/speech/utterances", body, status=202, schema="Operation", key=key
            )
            require(again["id"] == operation["id"], "Duplicate speech created another operation")
        return operation

    async def subscription(self, *, speech_activity=False):
        events = ["touch.changed"]
        if speech_activity:
            events.append("speech.activity")
        return await self.request(
            "POST",
            "/api/events/subscriptions",
            {"events": events, "samples": [{"groups": ["sensors"], "rate_hz": 2}]},
            status=201,
            schema="Subscription",
            key=uuid.uuid4().hex,
        )

    async def open_stream(self, subscription, reconnect=False, *, include_samples=False):
        stream = Stream(self, subscription, reconnect, include_samples=include_samples)
        self.streams.append(stream)
        await stream.event("stream.ready", timeout=10)
        return stream

    async def expect_contact_state(self, sensor_id, state_path, pressed):
        try:
            async with asyncio.timeout(1.5):
                while True:
                    state = await self.request("GET", "/api/state?include=sensors", schema="State")
                    group = state["groups"]["sensors"]
                    value = group["value"]
                    for part in state_path:
                        value = value.get(part) if isinstance(value, dict) else None
                    if group["quality"] == "fresh" and value is pressed:
                        return
                    await asyncio.sleep(0.05)
        except TimeoutError as exc:
            raise RuntimeError(f"Fresh state did not show {sensor_id} pressed={pressed}") from exc

    async def touch(self, streams, label, sensor="front", *, state_path=None):
        self.evidence.summary["active_check"] = label
        sensor_id = sensor if state_path is not None else "touch.head." + sensor
        contact = (
            HAND_FOOT_CONTACTS[sensor]
            if state_path is not None
            else f"{sensor.upper()} head sensor"
        )
        release = "the selected contact" if state_path is not None else "all head sensors"
        await self.ask(f"{label}: release {release}, then press Enter when ready.")
        for stream in streams:
            stream.discard_pending()
        action = (
            "Press and hold for two seconds, then release"
            if state_path is not None
            else "Press and release once"
        )
        print(
            f"{contact}: {action} (within 180 seconds).",
            flush=True,
        )

        async def edges(stream):
            result = []
            for pressed in (True, False):
                while True:
                    event = await stream.event("touch.changed", timeout=180)
                    if event["data"]["sensor"] != sensor_id:
                        continue
                    if pressed and not event["data"]["pressed"]:
                        continue
                    break
                require(event["data"]["pressed"] is pressed, "Unexpected contact edge")
                result.append(pressed)
                if state_path is not None and stream is streams[0]:
                    await self.expect_contact_state(sensor_id, state_path, pressed)
            return result

        try:
            async with asyncio.timeout(180):
                results = await asyncio.gather(*(edges(stream) for stream in streams))
        except TimeoutError as exc:
            raise RuntimeError(f"No complete {sensor} press/release within 180 seconds") from exc
        require(all(value == results[0] for value in results), "Observers disagree on touch edges")
        self.evidence.passed(label)
        self.evidence.summary.pop("active_check", None)

    async def hand_foot_paths(self):
        catalog = await self.request("GET", "/api/sensors", schema="Sensors")
        sensors = {sensor["id"]: sensor for sensor in catalog["items"]}
        contact_paths = {}
        for sensor_id in HAND_FOOT_CONTACTS:
            self.evidence.summary["active_check"] = contact_check(sensor_id)
            entry = sensors.get(sensor_id)
            require(
                entry is not None
                and entry["state"]["status"] == "available"
                and entry["events"]["status"] == "available",
                sensor_id + " is unavailable in state or events",
            )
            path = entry.get("state_path")
            if not path and entry["state_group"] == "sensors" and entry["state_field"] == "touch":
                path = ["touch", sensor_id]
            require(path, sensor_id + " has no advertised touch state path")
            contact_paths[sensor_id] = path
        self.evidence.summary.pop("active_check", None)
        return contact_paths

    async def verify_hand_foot(self, streams, contact_paths):
        for sensor_id, state_path in contact_paths.items():
            await self.touch(streams, contact_check(sensor_id), sensor_id, state_path=state_path)

    async def start_session(self):
        await self.authority()
        sent = time.monotonic()
        self.session = await self.request(
            "POST",
            "/api/sessions",
            {"name": "hardware-acceptance"},
            status=201,
            schema="Session",
            key=uuid.uuid4().hex,
        )
        self.lease_deadline = self.confirmed_deadline(self.session, sent)
        self.renewal = asyncio.create_task(self.renew())

    async def exercise_hand_foot(self):
        contact_paths = await self.hand_foot_paths()
        await self.ask(
            "This run checks four hand and foot contacts. Press Enter to begin or q to quit."
        )
        await self.start_session()
        first = await self.open_stream(await self.subscription())
        second = await self.open_stream(await self.subscription())
        await self.verify_hand_foot([first, second], contact_paths)
        await self.authority()

    async def sample_window(self, groups):
        subscription = await self.request(
            "POST",
            "/api/events/subscriptions",
            {"samples": [{"groups": list(groups), "rate_hz": 10}], "allow_lower_rate": True},
            status=201,
            schema="Subscription",
        )
        stream = await self.open_stream(subscription, include_samples=True)
        samples = []
        async with asyncio.timeout(TIMING_SECONDS + 10):
            while True:
                frame, received_ms = await stream.event("state.sample", with_receipt_time=True)
                sample = frame["data"]
                self.validate("StateSample", sample)
                state = sample["state"]
                require(
                    state["bridge_instance_id"] == self.robot["bridge_instance_id"]
                    and state["connection_generation"] == self.robot["connection_generation"],
                    "Control identity changed during sampling",
                )
                samples.append(
                    {
                        **sample,
                        "sent_bridge_ms": frame["bridge_time_ms"],
                        "client_received_ms": received_ms,
                    }
                )
                if (
                    state["bridge_time_ms"] - samples[0]["state"]["bridge_time_ms"]
                    >= TIMING_SECONDS * 1000
                ):
                    break
        await stream.close()
        self.streams.remove(stream)
        return samples, subscription["samples"][0]["rate_hz"]

    async def measure_sampling(self, *, with_sonar=False):
        self.evidence.summary["active_check"] = TIMING_CHECK
        await self.start_session()
        groups = TIMING_GROUPS
        if with_sonar:
            observer = await self.request(
                "POST",
                "/api/sensors/observers",
                {"sources": ["sonar"]},
                status=201,
                schema="SensorObserver",
            )

            async def active_sonar():
                status = await self.request(
                    "GET", "/api/sensors/observers/" + observer["id"], schema="SensorObserver"
                )
                require(
                    status["status"] in {"starting", "warming", "active"},
                    f"Sonar could not start for timing: {status['error']}",
                )
                return status["status"] == "active"

            await self.until(active_sonar, timeout=8)
            groups = ("sensors", "motion")
        samples, rate = await self.sample_window(groups)
        timing = sampling_metrics(samples, rate, groups)
        self.evidence.summary["sample_timing"] = timing
        if with_sonar:
            sensor_samples, _ = await self.sample_window(("sensors",))
            timing["sensor_acquisition"] = sensor_acquisition_metrics(sensor_samples)
            require(
                timing["sensor_acquisition"]["distinct_samples"] >= 2,
                "Sensor-only timing window did not contain enough acquisitions",
            )
        await self.authority()
        require(
            timing["all_groups_fresh_frames"] > 0
            and all(row["observed_hz"] is not None for row in timing["groups"].values()),
            "Sampling window did not contain enough fresh observations from all requested groups",
        )
        self.evidence.passed(TIMING_CHECK)
        self.evidence.summary.pop("active_check", None)

    async def check_speech_edges(self, stream, label, *, active_before_stop=True):
        check = "native speech activity: " + label
        problems = []
        if not active_before_stop:
            problems.append("Speech was not observed active before " + label)
        for expected in (True, False):
            edge = "start" if expected else "end"
            try:
                event = await stream.event("speech.activity", timeout=3)
            except TimeoutError:
                problems.append("Missing native speech " + edge)
                break
            self.validate("SpeechActivity", event["data"])
            if event["data"]["active"] is not expected:
                problems.append("Expected native speech " + edge)
                break
        if problems:
            detail = ". ".join(problems)
            self.evidence.mark(check, "failed", detail=detail)
            print(f"FAIL (observation): {check}. {detail}. Continuing.", flush=True)
        else:
            self.evidence.passed(check)

    async def exercise(self, capabilities, *, hand_foot=False):
        for name in ("speech.utterances", "touch.changed"):
            require(capabilities["features"][name]["status"] == "available", name + " unavailable")
        contact_paths = await self.hand_foot_paths() if hand_foot else {}
        await self.ask(
            "This run exercises speech and the robot-wide priority stop.\n"
            "Start with the robot and bridge idle. Press Enter to begin or q to quit."
        )
        await self.start_session()
        activity = capabilities["features"].get("speech.activity", {}).get("status") == "available"
        if not activity:
            self.evidence.mark("native speech activity", "unavailable")
        first_sub = await self.subscription(speech_activity=activity)
        second_sub = await self.subscription()
        first = await self.open_stream(first_sub)
        second = await self.open_stream(second_sub)
        for label, body, question in [
            (
                "default speech",
                {"text": "NAO Bridge hardware check. This phrase should be spoken once."},
                "Did you hear the phrase exactly once, clearly, with no spoken markup?",
            ),
            (
                "configured speech",
                {
                    "text": "This is the quieter and slower speech check.",
                    "volume": 0.25,
                    "rate": 0.8,
                },
                "Was this phrase quieter and slower, with no spoken markup?",
            ),
        ]:
            first.discard_pending()
            await self.wait(await self.speak(body, duplicate=True), "succeeded")
            if activity:
                await self.check_speech_edges(first, label)
            await self.observe(question)
        self.evidence.passed("speech defaults, settings and duplicate-request identity")
        for action in ("cancel", "stop"):
            await self.ask(f"Enter to start the {action} check; listen for speech to stop early.")
            first.discard_pending()
            operation = await self.speak(
                {
                    "text": "This sentence repeats until the speech interruption check stops it. "
                    * 20
                }
            )
            await asyncio.sleep(1)
            current = await self.request("GET", "/api/operations/" + operation["id"])
            require(current["status"] == "running", "Speech was not running before interruption")
            await self.authority()
            if activity:
                diagnostics = await self.request("GET", "/api/robot/diagnostics")
                before_stop = diagnostics["speech_activity"]
            started = time.monotonic()
            path = (
                "/api/operations/" + operation["id"] + "/cancel"
                if action == "cancel"
                else "/api/robot/stop"
            )
            result = await self.request("POST", path, {}, status=202, schema="Operation")
            await self.wait(result, "cancelled" if action == "cancel" else "succeeded", timeout=10)
            await self.wait(operation, "cancelled", timeout=10)
            self.evidence.record(
                "interruption",
                action=action,
                protocol_completion_ms=(time.monotonic() - started) * 1000,
            )
            if activity:
                await self.check_speech_edges(
                    first, action, active_before_stop=bool(before_stop and before_stop["active"])
                )
            await self.observe(
                f"Did {action} physically stop speech early, without later resuming?"
            )
            self.evidence.passed(action + " protocol outcome")
            first.discard_pending()
            await self.wait(
                await self.speak({"text": "Speech is working after the interruption."}), "succeeded"
            )
            if activity:
                await self.check_speech_edges(first, "fresh speech after " + action)
        self.evidence.passed("fresh speech after cancellation and stop")
        for sensor in ("front", "middle", "rear"):
            await self.touch(
                [first, second], "two independent touch subscribers: " + sensor, sensor
            )
        await self.verify_hand_foot([first, second], contact_paths)
        await first.close()
        self.streams.remove(first)
        await self.request("DELETE", "/api/events/subscriptions/" + first_sub["id"], status=204)
        await self.touch([second], "remaining subscriber after deleting the first")
        await second.close()
        self.streams.remove(second)
        async with asyncio.timeout(5):
            while (await self.request("GET", "/api/events/subscriptions/" + second_sub["id"]))[
                "connected"
            ]:
                await asyncio.sleep(0.1)
        second = await self.open_stream(second_sub, reconnect=True)
        await second.event("stream.reset", timeout=10)
        await self.touch([second], "fresh touch after SSE reset")
        await self.authority()
        self.evidence.passed("SSE reconnect explicitly reports reset")
        await asyncio.wait_for(self.renewed.wait(), self.session["lease_seconds"] + 5)
        await self.authority()
        self.evidence.passed("session renewal during guided checks")

    async def cleanup(self):
        errors = []
        for stream in self.streams:
            try:
                await stream.close()
            except Exception as exc:
                errors.append(str(exc))
        if self.renewal:
            self.renewal.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self.renewal
        if self.session:
            try:
                result = await self.request(
                    "POST",
                    "/api/sessions/" + self.session["id"] + "/close",
                    {},
                    status=202,
                    schema="Operation",
                )
                await self.wait(result, "succeeded", timeout=10)
                self.evidence.passed("session cleanup")
            except Exception as exc:
                errors.append(str(exc))
        self.streams.clear()
        self.renewal = None
        self.session = None
        require(not errors, "Cleanup incomplete: " + "; ".join(errors))

    async def until(self, probe, timeout=60):
        async with asyncio.timeout(timeout):
            while True:
                value = await probe()
                if value:
                    return value
                await asyncio.sleep(0.5)

    async def faults(self, container):
        baseline = await self.request("GET", "/api/robot", schema="Robot")
        self.evidence.summary["active_check"] = "network loss"
        await self.ask("Optional network check: disconnect the robot's network, then press Enter.")

        async def disconnected():
            robot = await self.request("GET", "/api/robot", schema="Robot")
            return robot["connection"] != "connected"

        await self.until(disconnected)
        await self.request("GET", "/health/live")
        await self.request("GET", "/health/ready", status=503)
        state = await self.request("GET", "/api/state", schema="State")
        require(state["groups"]["sensors"]["quality"] != "fresh", "Disconnected state looks fresh")
        self.evidence.passed("network loss")
        self.evidence.summary["active_check"] = "network recovery"
        await self.ask("Reconnect the robot's network, then press Enter. I will wait for recovery.")

        async def connected():
            try:
                robot = await self.request("GET", "/api/robot", schema="Robot")
                return robot if robot["connection"] == "connected" else None
            except httpx.TransportError:
                return None

        recovered = await self.until(connected)
        require(
            recovered["bridge_instance_id"] == baseline["bridge_instance_id"],
            "API unexpectedly restarted during robot network loss",
        )
        require(
            recovered["connection_generation"] != baseline["connection_generation"],
            "Connection generation did not change",
        )
        await self.preflight()
        self.evidence.passed("network recovery")
        self.evidence.summary["active_check"] = "bridge restart"
        session = await self.request(
            "POST", "/api/sessions", {"name": "restart-check"}, status=201, schema="Session"
        )
        self.session = session
        await self.cleanup()
        if container:
            await self.ask("Press Enter to restart the bridge container and check recovery.")
            await capture_logs(self.evidence, container)
            result = await asyncio.to_thread(command, ["docker", "restart", container], 30)
            require(result["returncode"] == 0, "Container restart failed: " + result["stderr"])
        else:
            await self.ask(
                "Restart the bridge, then press Enter. I will check recovery automatically."
            )
        restarted = await self.until(connected)
        require(
            restarted["bridge_instance_id"] != recovered["bridge_instance_id"],
            "Bridge instance did not change after restart",
        )
        await self.request(
            "GET", "/api/sessions/" + session["id"], status=404, session_id=session["id"]
        )
        await self.preflight()
        self.session = await self.request(
            "POST", "/api/sessions", {"name": "after-restart"}, status=201, schema="Session"
        )
        await self.cleanup()
        self.evidence.passed("bridge restart")
        self.evidence.summary.pop("active_check", None)


def command(argv, timeout=5):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"returncode": -1, "stdout": "", "stderr": str(exc)}


async def collect_metadata(url, container):
    metadata = {"url": url, "host": platform.platform(), "python": platform.python_version()}
    root = Path(__file__).resolve().parents[1]
    commit = await asyncio.to_thread(command, ["git", "-C", str(root), "rev-parse", "HEAD"])
    metadata["source_commit"] = commit["stdout"].strip() or "unavailable"
    dirty = await asyncio.to_thread(command, ["git", "-C", str(root), "status", "--porcelain"])
    metadata["source_dirty"] = bool(dirty["stdout"]) if dirty["returncode"] == 0 else None
    origin = httpx.URL(url)
    if origin.host not in {"localhost", "127.0.0.1", "::1"}:
        metadata["container_details"] = "Remote bridge: local Docker details are not applicable"
        return metadata, None
    result = await asyncio.to_thread(command, ["docker", "inspect", container])
    try:
        info = json.loads(result["stdout"])[0]
        bindings = info["NetworkSettings"]["Ports"].get("3000/tcp") or []
        require(
            any(int(binding["HostPort"]) == origin.port for binding in bindings),
            "Container's published API port does not match the URL",
        )
        metadata["container"] = container
        metadata["image_id"] = info["Image"]
        version = await asyncio.to_thread(
            command, ["docker", "version", "--format", "{{json .Server}}"]
        )
        metadata["docker_server"] = (
            json.loads(version["stdout"]) if version["returncode"] == 0 else None
        )
        return metadata, container
    except (ValueError, KeyError, IndexError, TypeError, RuntimeError):
        metadata["container_details"] = (
            "Matching local Docker container unavailable; API checks still run"
        )
        return metadata, None


async def capture_logs(evidence, container):
    if container:
        result = await asyncio.to_thread(
            command,
            [
                "docker",
                "logs",
                "--timestamps",
                "--since",
                evidence.summary["started_at"],
                "--tail",
                "10000",
                container,
            ],
        )
        if result["returncode"] == 0:
            (evidence.directory / "container.log").write_text(result["stdout"] + result["stderr"])
            evidence.summary["metadata"]["container_logs"] = (
                "captured (last 10,000 lines since start)"
            )
        else:
            evidence.summary["metadata"]["container_logs"] = "unavailable"


async def execute(args, *, ask=prompt):
    directory = args.output or Path("hardware-results") / (
        datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    )
    metadata, container = await collect_metadata(args.url, args.container)
    metadata.update(
        inspect_only=args.inspect,
        fault_checks=args.faults,
        rehearsal=args.rehearsal,
        hand_foot=args.hand_foot or args.hand_foot_only,
        hand_foot_only=args.hand_foot_only,
        sample_timing=args.sample_timing,
        with_sonar=args.with_sonar,
    )
    evidence = Evidence(directory, metadata)
    print("Results will be saved to " + str(directory.resolve()), flush=True)
    async with httpx.AsyncClient(base_url=args.url, timeout=5, trust_env=False) as http:
        runner = Runner(http, evidence, ask=ask, rehearsal=args.rehearsal)
        try:
            capabilities = await runner.preflight()
            if args.sample_timing:
                await runner.measure_sampling(with_sonar=args.with_sonar)
            elif args.hand_foot_only:
                await runner.exercise_hand_foot()
            elif not args.inspect:
                await runner.exercise(capabilities, hand_foot=args.hand_foot)
                await runner.cleanup()
                if args.faults:
                    await runner.faults(container)
            failed_checks = any(check["result"] == "failed" for check in evidence.summary["checks"])
            evidence.summary["automation"] = "failed" if failed_checks else "passed"
        except ObservationFailed as exc:
            evidence.summary.update(automation="incomplete", error=str(exc))
        except (Exception, asyncio.CancelledError) as exc:
            evidence.summary.update(automation="failed", error=repr(exc))
        finally:
            if "error" in evidence.summary:
                name = evidence.summary.pop("active_check", "run stopped")
                evidence.mark(name, "failed")
            try:
                await runner.cleanup()
            except Exception as exc:
                evidence.summary.update(automation="failed", cleanup_error=str(exc))
                evidence.mark("session cleanup", "failed")
            answers = [item["answer"].lower() for item in evidence.summary["observations"]]
            failed = evidence.summary["automation"] == "failed" or "n" in answers
            complete = evidence.summary["automation"] == "passed" and (
                args.hand_foot_only
                or args.sample_timing
                or (len(answers) == 4 and all(answer == "y" for answer in answers))
            )
            result = "FAIL" if failed else "PASS" if complete else "INCOMPLETE"
            if args.inspect and not failed:
                result = "PREFLIGHT PASS — speech/touch not tested"
            if args.rehearsal:
                result = "REHEARSAL " + result
            evidence.summary["result"] = result
            evidence.summary["hardware_acceptance"] = (
                "rehearsal_not_hardware_evidence"
                if args.rehearsal
                else "failed"
                if failed
                else "passed_for_tested_scope"
                if complete
                else "incomplete"
            )
            await capture_logs(evidence, container)
            evidence.summary["finished_at"] = datetime.now(UTC).isoformat()
            evidence.save()
            evidence.file.close()
    print(result + "\nReport: " + str((directory / "report.md").resolve()), flush=True)
    return 1 if failed else 0 if complete or args.inspect else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "url", nargs="?", default="http://127.0.0.1:3000", help="Bridge HTTP origin"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--inspect", action="store_true", help="Read-only preflight instead of guided tests"
    )
    parser.add_argument(
        "--faults", action="store_true", help="Also guide idle network/restart checks"
    )
    mode.add_argument(
        "--hand-foot",
        action="store_true",
        help="Also verify hand-back and foot-bumper state and events",
    )
    mode.add_argument(
        "--hand-foot-only",
        action="store_true",
        help="Verify only hand-back and foot-bumper state and events",
    )
    mode.add_argument(
        "--sample-timing",
        action="store_true",
        help="Measure shared state sampling over a ten-second SSE window",
    )
    parser.add_argument(
        "--with-sonar",
        action="store_true",
        help="Run the timing check with managed sonar and a separate sensor acquisition window",
    )
    parser.add_argument(
        "--container", default="nao-bridge", help="Local Docker container name for evidence/restart"
    )
    parser.add_argument(
        "--rehearsal", action="store_true", help="Label this as non-hardware evidence"
    )
    parser.add_argument(
        "--output", type=Path, help="Optional new results directory; default is automatic"
    )
    args = parser.parse_args()
    if args.with_sonar and not args.sample_timing:
        parser.error("--with-sonar requires --sample-timing.")
    if args.faults and (args.inspect or args.hand_foot_only or args.sample_timing):
        parser.error("--faults requires the full guided run.")
    origin = httpx.URL(args.url)
    if (
        origin.scheme not in {"http", "https"}
        or not origin.host
        or origin.path not in {"", "/"}
        or origin.query
        or origin.fragment
    ):
        parser.error("url must be an HTTP(S) origin without a path, query or fragment")
    sys.exit(asyncio.run(execute(args)))


if __name__ == "__main__":
    main()
