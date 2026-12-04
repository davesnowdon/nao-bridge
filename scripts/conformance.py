"""SDK-independent core contract checks, restricted to robot-free backends."""

import argparse
import hashlib
import http.client
import io
import json
import time
import wave
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from jsonschema import Draft202012Validator, FormatChecker


class Probe:
    def __init__(self, url):
        self.origin = urlsplit(url)
        self.schemas = None
        self.session = None

    def connection(self, timeout=5):
        cls = (
            http.client.HTTPSConnection
            if self.origin.scheme == "https"
            else http.client.HTTPConnection
        )
        return cls(self.origin.hostname, self.origin.port, timeout=timeout)

    def request(self, method, path, body=None, *, status=200, schema=None, headers=None):
        conn = self.connection()
        fields = {}
        if self.session:
            fields["X-Session-ID"] = self.session
        if headers:
            fields.update(headers)
        raw = json.dumps(body).encode() if body is not None else None
        if raw is not None:
            fields["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=raw, headers=fields)
            response = conn.getresponse()
            content = response.read()
            expected = (status,) if isinstance(status, int) else status
            assert response.status in expected, (method, path, response.status, content)
            value = json.loads(content) if content else None
            if schema:
                self.validate(schema, value)
            return value
        finally:
            conn.close()

    def validate(self, name, value):
        Draft202012Validator(
            {"$defs": self.schemas["$defs"], "$ref": "#/$defs/" + name},
            format_checker=FormatChecker(),
        ).validate(value)

    def sensor_observers(self):
        first = self.request(
            "POST",
            "/api/sensors/observers",
            {"sources": ["sonar"]},
            status=201,
            schema="SensorObserver",
        )
        second = self.request(
            "POST",
            "/api/sensors/observers",
            {"sources": ["sonar"]},
            status=201,
            schema="SensorObserver",
        )

        def wait(item, expected):
            deadline = time.monotonic() + 5
            while True:
                value = self.request(
                    "GET", "/api/sensors/observers/" + item["id"], schema="SensorObserver"
                )
                if value["status"] == expected:
                    return value
                assert time.monotonic() < deadline and value["status"] not in {
                    "unknown",
                    "failed",
                }, value
                time.sleep(0.02)

        wait(first, "active")
        wait(second, "active")
        deadline = time.monotonic() + 5
        while True:
            state = self.request(
                "GET", "/api/state?include=sensors&wait_for_fresh_ms=1000", schema="State"
            )
            values = state["groups"]["sensors"]["value"]
            if values and all(
                values["readings"][name]["value"] is not None
                for name in ("sonar.left", "sonar.right")
            ):
                break
            assert time.monotonic() < deadline, state
            time.sleep(0.02)
        self.validate("SensorStateValue", values)
        assert "_sonar" not in values
        assert values["readings"]["sonar.left"]["quality"] == "measured"
        assert values["readings"]["sonar.right"]["quality"] == "estimated"
        self.request("POST", "/api/sensors/observers/" + first["id"] + "/stop", {}, status=202)
        wait(first, "stopped")
        wait(second, "active")
        self.request("POST", "/api/sensors/observers/" + second["id"] + "/stop", {}, status=202)
        wait(second, "stopped")
        state = self.request("GET", "/api/state?include=sensors", schema="State")
        assert state["groups"]["sensors"]["value"]["readings"]["sonar.left"]["value"] is None

    def threshold_subscription(self):
        rule = {"sensor": "sonar.left", "direction": "below", "enter": 0.35, "exit": 0.55}
        sub = self.request(
            "POST",
            "/api/events/subscriptions",
            {"thresholds": [rule]},
            status=201,
            schema="Subscription",
        )
        assert "sensor.threshold_changed" in sub["events"]
        accepted = sub["thresholds"][0]
        assert accepted == {"id": accepted["id"], **rule}
        assert "sensor.threshold_changed" not in self.stream(sub)
        state = self.request("GET", "/api/state?include=sensors", schema="State")
        assert state["groups"]["sensors"]["value"]["readings"]["sonar.left"]["value"] is None
        self.request("DELETE", "/api/events/subscriptions/" + sub["id"], status=204)

    def sample_recording(self):
        assert self.request("GET", "/api/robot")["backend"] in {"fake", "native-fixture"}
        recording = self.request(
            "POST",
            "/api/recordings",
            {
                "source": {"kind": "samples", "groups": ["joints", "sensors"], "rate_hz": 5},
                "duration": 0.8,
                "max_bytes": 262144,
            },
            status=201,
            schema="Recording",
        )
        outcome = self.wait({"id": recording["operation_id"]})
        assert outcome["status"] in {"succeeded", "failed"}, outcome
        current = self.request("GET", "/api/recordings/" + recording["id"], schema="Recording")
        asset = self.request("GET", "/api/assets/" + current["asset_id"], schema="Asset")
        if outcome["status"] == "failed":
            assert outcome["error"]["code"] == "recording_gaps" and asset["status"] == "partial", (
                outcome
            )
        path = "/api/assets/" + asset["id"] + "/content"
        conn = self.connection()
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            raw = response.read()
            assert response.status == 200 and len(raw) == asset["size_bytes"]
            assert hashlib.sha256(raw).hexdigest() == asset["sha256"]
            etag = response.getheader("ETag")
            assert etag == '"' + asset["sha256"] + '"'
            rows = [json.loads(row) for row in raw.splitlines()]
            for row in rows:
                self.validate("RecordingLine", row)
            assert rows[0]["type"] == "metadata" and rows[-1]["type"] == "end"
            samples = [row["state"] for row in rows if row["type"] == "sample"]
            assert len(samples) >= 2
            assert any(sample["groups"]["joints"]["quality"] == "fresh" for sample in samples)
            assert all(
                sample["connection_generation"] == recording["connection_generation"]
                for sample in samples
            )
            conn.request("GET", path, headers={"Range": "bytes=0-31", "If-Range": etag})
            response = conn.getresponse()
            assert response.status == 206 and response.read() == raw[:32]
            assert response.getheader("Content-Range") == "bytes 0-31/" + str(len(raw))
        finally:
            conn.close()
        return asset["id"]

    def camera_recording(self):
        result = self.request(
            "POST",
            "/api/recordings",
            {"source": {"kind": "camera", "frame_rate": 5}, "duration": 1.2, "max_bytes": 262144},
            status=201,
            schema="Recording",
        )
        assert result["source"]["format"] == "mjpeg-avi"
        operation = self.wait({"id": result["operation_id"]})
        assert operation["kind"] == "recording.camera"
        assert operation["status"] in {"succeeded", "failed"}, operation
        if operation["status"] == "failed":
            assert operation["error"]["code"] == "recording_gaps", operation
        asset = self.request(
            "GET", "/api/assets/" + operation["result"]["asset_id"], schema="Asset"
        )
        assert asset["kind"] == "camera.video" and asset["content_type"] == "video/x-msvideo"
        assert asset["metadata"]["frame_count"] >= 2
        path = "/api/assets/" + asset["id"] + "/content"
        conn = self.connection()
        try:
            conn.request("GET", path)
            result = conn.getresponse()
            video = result.read()
            assert result.status == 200 and hashlib.sha256(video).hexdigest() == asset["sha256"]
            assert (
                len(video) == asset["size_bytes"]
                and video[:4] == b"RIFF"
                and video[8:12] == b"AVI "
            )
            conn.request("GET", path, headers={"Range": "bytes=0-11"})
            result = conn.getresponse()
            assert result.status == 206 and result.read() == video[:12]
        finally:
            conn.close()

    def microphone_recording(self):
        recording = self.request(
            "POST",
            "/api/recordings",
            {"source": {"kind": "microphone"}, "duration": 0.6},
            status=201,
            schema="Recording",
        )
        assert recording["source"] == {
            "kind": "microphone",
            "format": "pcm-wav",
            "channels": 1,
            "sample_rate_hz": 16000,
        }
        operation = self.wait({"id": recording["operation_id"]})
        assert operation["kind"] == "recording.microphone" and operation["status"] == "succeeded", (
            operation
        )
        asset = self.request(
            "GET", "/api/assets/" + operation["result"]["asset_id"], schema="Asset"
        )
        assert asset["kind"] == "microphone.audio" and asset["content_type"] == "audio/wav"
        path = "/api/assets/" + asset["id"] + "/content"
        conn = self.connection()
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            content = response.read()
            assert response.status == 200 and response.getheader("Content-Type") == "audio/wav"
            assert response.getheader("Content-Disposition").endswith('.wav"')
            assert len(content) == asset["size_bytes"]
            assert hashlib.sha256(content).hexdigest() == asset["sha256"]
            with wave.open(io.BytesIO(content)) as audio:
                assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (
                    1,
                    2,
                    16000,
                )
                assert audio.getnframes() == asset["metadata"]["frame_count"] > 0
            conn.request("GET", path, headers={"Range": "bytes=0-43"})
            response = conn.getresponse()
            assert response.status == 206 and response.read() == content[:44]
        finally:
            conn.close()

    def upload_audio(self):
        data = io.BytesIO()
        with wave.open(data, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(b"\x10\x00\xf0\xff" * 80)
        content = data.getvalue()
        headers = {
            "X-Session-ID": self.session,
            "Content-Type": "audio/wav",
            "Idempotency-Key": "fixture-wav-upload",
        }
        conn = self.connection()
        try:
            assets = []
            for _ in range(2):
                conn.request("POST", "/api/assets", body=content, headers=headers)
                response = conn.getresponse()
                assert response.status == 201
                asset = json.loads(response.read())
                self.validate("Asset", asset)
                assets.append(asset)
            assert assets[0] == assets[1] and asset["kind"] == "audio.upload"
            assert asset["sha256"] == hashlib.sha256(content).hexdigest()
            conn.request("GET", "/api/assets/" + asset["id"] + "/content")
            response = conn.getresponse()
            assert response.status == 200 and response.read() == content
            return asset["id"]
        finally:
            conn.close()

    def wait(self, operation, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = self.request("GET", "/api/operations/" + operation["id"], schema="Operation")
            if value["status"] in {"succeeded", "failed", "cancelled", "unknown"}:
                return value
            time.sleep(0.02)
        raise AssertionError("Operation did not finish within fixture deadline")

    def recorder_trajectory(self):
        """Capture measured keyframes and submit a portable document through raw HTTP."""
        catalog = self.request("GET", "/api/motion/joints", schema="Joints")
        selected = {"HeadYaw", "LHand"}
        assert selected <= {joint["name"] for joint in catalog["items"]}
        poses = []
        for index, (yaw, openness) in enumerate(((0.2, 0.3), (-0.2, 0.6), (0, 0.5)), start=1):
            target = {"HeadYaw": yaw, "LHand": openness}
            command = self.request(
                "POST",
                "/api/motion/joint_moves",
                {"positions": target, "duration": 0.1},
                status=202,
                schema="Operation",
            )
            assert self.wait(command)["status"] == "succeeded"
            deadline = time.monotonic() + 2
            while True:
                state = self.request(
                    "GET", "/api/state?include=joints&wait_for_fresh_ms=500", schema="State"
                )
                group = state["groups"]["joints"]
                measured = group["value"]["measured"] if group["quality"] == "fresh" else {}
                if all(
                    name in measured and abs(measured[name] - goal) < 0.001
                    for name, goal in target.items()
                ):
                    poses.append(
                        {
                            "time": index * 0.3,
                            "positions": {name: measured[name] for name in target},
                        }
                    )
                    break
                assert time.monotonic() < deadline, (target, group)
                time.sleep(0.025)
        document = {"schema_version": "1.0", "interpolation": "native", "keyframes": poses}
        self.validate("Trajectory", document)
        saved = json.dumps(document)
        playback = self.request(
            "POST",
            "/api/motion/trajectory_runs",
            {"trajectory": json.loads(saved)},
            status=202,
            schema="Operation",
        )
        assert set(playback["resources"]) == {"joint." + name for name in selected}
        outcome = self.wait(playback)
        assert outcome["status"] == "succeeded", outcome

    def camera_capture(self):
        catalog = self.request("GET", "/api/vision/cameras", schema="Cameras")
        assert [camera["id"] for camera in catalog["items"]] == ["top", "bottom"]
        operation = self.wait(
            self.request(
                "POST",
                "/api/vision/captures",
                {"camera": "bottom", "resolution": "640x480"},
                status=202,
                schema="Operation",
                headers={"Idempotency-Key": "camera-capture"},
            )
        )
        assert operation["status"] == "succeeded", operation
        result = operation["result"]
        self.validate("CameraCaptureResult", result)
        capture = result["capture"]
        assert capture["frame"] == "camera.bottom"
        assert capture["connection_generation"] == catalog["connection_generation"]
        window = capture["acquisition"]
        assert 0 <= window["started_bridge_time_ms"] <= window["finished_bridge_time_ms"]
        path = "/api/assets/" + result["asset_id"]
        asset = self.request("GET", path, schema="Asset")
        assert asset["content_type"] == "image/png" and asset["metadata"] == capture
        conn = self.connection()
        try:
            conn.request("GET", path + "/content")
            response = conn.getresponse()
            assert response.status == 200 and response.getheader("Content-Type") == "image/png"
            data = response.read()
            assert len(data) == asset["size_bytes"]
            assert hashlib.sha256(data).hexdigest() == asset["sha256"]
            assert data[:8] == b"\x89PNG\r\n\x1a\n"
            assert int.from_bytes(data[16:20], "big") == capture["width"] == 640
            assert int.from_bytes(data[20:24], "big") == capture["height"] == 480
        finally:
            conn.close()
        deadline = time.monotonic() + 2
        while error := self.request("DELETE", path, status=(204, 409)):
            assert error["error"]["code"] == "resource_busy" and time.monotonic() < deadline, error
            time.sleep(0.02)

    def camera_previews(self, captures):
        collection = "/api/vision/previews"
        config = {"camera": "bottom", "resolution": "640x480", "frame_rate": 5}
        first = self.request("POST", collection, config, status=201, schema="CameraPreview")
        second = self.request("POST", collection, config, status=201, schema="CameraPreview")
        assert first["id"] != second["id"]
        conflict = self.request("POST", collection, {"camera": "top"}, status=409, schema="Error")
        assert conflict["error"]["code"] == "resource_busy"

        def part(response):
            assert response.readline(256) == b"--nao-camera\r\n"
            fields = {}
            for line in iter(lambda: response.readline(256), b"\r\n"):
                name, delimiter, value = line.partition(b":")
                assert delimiter and name not in fields, line
                fields[name] = value.strip()
            assert fields[b"Content-Type"] == b"image/jpeg"
            size = int(fields[b"Content-Length"])
            assert 4 <= size <= 1048576
            jpeg = response.read(size)
            assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
            assert response.read(2) == b"\r\n"
            return int(fields[b"X-Frame-Sequence"])

        conn = self.connection(timeout=5)
        try:
            conn.request("GET", second["content_url"], headers={"X-Session-ID": self.session})
            response = conn.getresponse()
            assert response.status == 200
            assert (
                response.getheader("Content-Type")
                == "multipart/x-mixed-replace; boundary=nao-camera"
            )
            sequence = part(response)
            self.request("POST", f"{collection}/{first['id']}/stop", {}, status=202)
            assert part(response) > sequence
            if captures:
                operation = self.wait(
                    self.request(
                        "POST",
                        "/api/vision/captures",
                        {"camera": "bottom", "resolution": "640x480"},
                        status=202,
                        schema="Operation",
                    )
                )
                assert operation["status"] == "succeeded", operation
                assert operation["result"]["capture"]["frame"] == "camera.bottom"
                self.request("DELETE", "/api/assets/" + operation["result"]["asset_id"], status=204)
            path = collection + "/" + second["id"]
            self.request("POST", path + "/stop", {}, status=202)
            deadline = time.monotonic() + 5
            while True:
                preview = self.request("GET", path, schema="CameraPreview")
                if preview["status"] == "stopped":
                    break
                assert preview["status"] == "stopping" and time.monotonic() < deadline, preview
                time.sleep(0.02)
        finally:
            conn.close()

    def vision_observers(self, kind="faces"):
        collection = "/api/vision/observers"
        observers = [
            self.request(
                "POST",
                collection,
                {kind: True, "rate_hz": 5},
                status=201,
                schema="VisionObserver",
                headers={"Idempotency-Key": key},
            )
            for key in (kind + "-first", kind + "-second")
        ]

        def wait(item, status):
            deadline = time.monotonic() + 5
            path = collection + "/" + item["id"]
            while True:
                latest = self.request("GET", path, schema="VisionObserver")
                if latest["status"] == status:
                    return latest
                assert time.monotonic() < deadline and latest["status"] not in {
                    "unknown",
                    "failed",
                }, latest
                time.sleep(0.02)

        def stop(item):
            self.request("POST", collection + "/" + item["id"] + "/stop", {}, status=202)
            return wait(item, "stopped")

        for item in observers:
            assert wait(item, "active")["configuration"] == {
                kind: True,
                "camera": None if kind == "people" else "top",
                "rate_hz": 5,
            }
        stop(observers[0])
        sub = self.request(
            "POST",
            "/api/events/subscriptions",
            {"events": ["vision.detections"]},
            status=201,
            schema="Subscription",
        )
        try:
            self.stream(
                sub,
                observations=[
                    (
                        "stream.ready",
                        "StreamReady",
                        lambda data: data["source_readiness"]["vision." + kind] == "ready",
                    ),
                    (
                        "vision.detections",
                        "VisionDetections",
                        lambda data: (
                            data["observer_id"] == observers[1]["id"]
                            and data["frame"] == "camera.top"
                            and bool(data[kind])
                        ),
                    ),
                ],
            )
        finally:
            self.request("DELETE", "/api/events/subscriptions/" + sub["id"], status=204)
        stop(observers[1])

    def face_tracker(self):
        collection = "/api/vision/trackers"
        headers = {"Idempotency-Key": "fixture-face-tracker"}
        tracker = self.request(
            "POST", collection, {}, status=201, schema="VisionTracker", headers=headers
        )
        replay = self.request(
            "POST", collection, {}, status=201, schema="VisionTracker", headers=headers
        )
        assert tracker["id"] == replay["id"] and tracker["mode"] == "head"
        path = collection + "/" + tracker["id"]
        deadline = time.monotonic() + 5
        while True:
            view = self.request("GET", path, schema="VisionTracker")
            if view["status"] in {"tracking", "lost"}:
                break
            assert time.monotonic() < deadline and view["status"] in {"starting", "searching"}, view
            time.sleep(0.03)
        self.request("POST", path + "/stop", {}, status=202, schema="VisionTracker")
        operation = self.wait({"id": tracker["id"]})
        assert operation["status"] == "cancelled" and set(operation["resources"]) == {
            "joint.HeadYaw",
            "joint.HeadPitch",
        }
        view = self.request("GET", path, schema="VisionTracker")
        assert view["status"] == "stopped" and view["head_hold"]["confirmed"]

    def light_transitions(self):
        catalog = self.request("GET", "/api/lights", schema="LightCatalog")
        groups = {group["id"]: group for group in catalog["items"]}
        assert groups["eyes.left"]["mode"] == "rgb"
        assert groups["ears.left"]["mode"] == "mono"
        assert set(groups["eyes.left"]["resources"]) < set(groups["eyes"]["resources"])
        path = "/api/lights/transitions"
        payload = {"group": "eyes.left", "color": "#0000ff", "brightness": 0.5}
        key = {"Idempotency-Key": "raw-light"}
        action = self.request("POST", path, payload, status=202, schema="Operation", headers=key)
        duplicate = self.request("POST", path, payload, status=202, headers=key)
        assert action["id"] == duplicate["id"] and action["kind"] == "lights.transition"
        assert self.wait(action)["status"] == "succeeded"
        invalid = self.request(
            "POST", path, {"group": "ears.left", "color": "#ff0000"}, status=422, schema="Error"
        )
        assert invalid["error"]["code"] == "unsupported"
        mono = self.request(
            "POST", path, {"group": "ears.left", "brightness": 0.375, "duration": 0.05}, status=202
        )
        assert self.wait(mono)["status"] == "succeeded"
        deadline = time.monotonic() + 3
        while True:
            state = self.request("GET", "/api/state?include=lights&wait_for_fresh_ms=1000")
            values = state["groups"]["lights"]["value"]
            if values and values["groups"]["ears.left"]["channels"]["intensity"] == 0.375:
                break
            assert time.monotonic() < deadline, state
            time.sleep(0.02)
        self.validate("LightStateValue", values)
        observed = values["groups"]
        assert observed["eyes.left"] == {
            "quality": "observed",
            "channels": {"red": 0, "green": 0, "blue": 0.5},
        }
        assert (
            observed["eyes"]["quality"] == "mixed" and observed["eyes"]["channels"]["blue"] is None
        )
        sub = self.request(
            "POST",
            "/api/events/subscriptions",
            {"samples": [{"groups": ["lights"], "rate_hz": 5}]},
            status=201,
            schema="Subscription",
        )
        try:
            self.stream(
                sub,
                observations=[
                    (
                        "state.sample",
                        "StateSample",
                        lambda data: data["state"]["groups"]["lights"]["value"] == values,
                    )
                ],
            )
        finally:
            self.request("DELETE", "/api/events/subscriptions/" + sub["id"], status=204)

    def behaviors(self):
        first = self.request("GET", "/api/behaviors?limit=1", schema="BehaviorPage")
        assert first["support"]["status"] == "available"
        assert first["items"] == [{"name": "fixture/greet"}]
        path = "/api/behaviors?" + urlencode({"cursor": first["next_cursor"], "limit": 1})
        last = self.request("GET", path, schema="BehaviorPage")
        assert last["items"] == [{"name": "fixture/long"}] and last["next_cursor"] is None
        for name, installed in [("fixture/greet", True), ("fixture/missing", False)]:
            step = {"type": "behavior", "arguments": {"name": name}}
            plan = self.request(
                "POST",
                "/api/sequences/validate",
                {"schema_version": "1.0", "root": {"type": "sequence", "steps": [step]}},
                schema="SequenceValidation",
            )
            assert plan["valid"] is installed, plan
            if not installed:
                assert name in plan["diagnostics"][0]["message"], plan
        path = "/api/behaviors/runs"
        greeting = self.request(
            "POST", path, {"name": "fixture/greet"}, status=202, schema="Operation"
        )
        assert greeting["kind"] == "behavior.run"
        assert {"speech.output", "locomotion", "behaviors.execution"} <= set(greeting["resources"])
        outcome = self.wait(greeting)
        assert outcome["status"] == "succeeded" and outcome["result"]["name"] == "fixture/greet"
        sub = self.request(
            "POST",
            "/api/events/subscriptions",
            {"events": ["behavior.changed"]},
            status=201,
            schema="Subscription",
        )

        def run_and_cancel():
            activity = self.request("POST", path, {"name": "fixture/long"}, status=202)
            deadline = time.monotonic() + 3
            while self.request("GET", "/api/behaviors")["running"] != ["fixture/long"]:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            self.request("POST", "/api/operations/" + activity["id"] + "/cancel", {}, status=202)
            outcome = self.wait(activity)
            assert outcome["status"] == "cancelled" and outcome["result"]["stop_confirmed"], outcome
            assert outcome["result"]["name"] == "fixture/long"

        try:
            self.stream(
                sub,
                on_ready=run_and_cancel,
                observations=[
                    ("behavior.changed", "BehaviorChanged", {"running": ["fixture/long"]}),
                    ("behavior.changed", "BehaviorChanged", {"running": []}),
                ],
            )
        finally:
            self.request("DELETE", "/api/events/subscriptions/" + sub["id"], status=204)

    def autonomy_profiles(self):
        catalog = self.request("GET", "/api/autonomy/profiles", schema="AutonomyProfileCatalog")
        assert {item["name"] for item in catalog["items"]} == {
            "manual",
            "presentation",
            "interactive",
        }
        sub = self.request(
            "POST",
            "/api/events/subscriptions",
            {"events": ["autonomy.changed"]},
            status=201,
            schema="Subscription",
        )

        def apply_profile(name):
            request = self.request(
                "POST",
                "/api/autonomy/profile_runs",
                {"profile": name},
                status=202,
                schema="Operation",
            )
            outcome = self.wait(request)
            assert outcome["kind"] == "autonomy.transition"
            assert outcome["status"] == "succeeded", outcome
            profile = next(item for item in catalog["items"] if item["name"] == name)
            assert not profile["unavailable_settings"], profile
            assert {
                item["setting"]: item["observed"] for item in outcome["result"]["settings"]
            } == profile["settings"]

        try:
            self.stream(
                sub,
                on_ready=lambda: apply_profile("interactive"),
                observations=[
                    (
                        "autonomy.changed",
                        "AutonomyStateValue",
                        lambda data: (
                            data["settings"]["life_state"] == "solitary"
                            and data["settings"]["basic_awareness"] is True
                        ),
                    ),
                ],
            )
        finally:
            self.request("DELETE", "/api/events/subscriptions/" + sub["id"], status=204)
        apply_profile("presentation")

    def gestures(self):
        catalog = self.request("GET", "/api/motion/gestures", schema="GestureCatalog")
        wave = next(item for item in catalog["items"] if item["name"] == "wave")
        assert wave["required_posture"] == "StandInit"
        right = next(item for item in wave["variants"] if item["side"] == "right")
        assert right["support"]["status"] == "available"
        assert right["resources"] == [
            "joint.RElbowRoll",
            "joint.RElbowYaw",
            "joint.RShoulderPitch",
            "joint.RShoulderRoll",
        ]
        action = self.request(
            "POST", "/api/motion/gesture_runs", {"name": "wave"}, status=202, schema="Operation"
        )
        assert action["kind"] == "motion.gesture_run" and action["resources"] == right["resources"]
        speech = self.request(
            "POST", "/api/speech/utterances", {"text": "Waving with the bridge fixture"}, status=202
        )
        light = self.request(
            "POST", "/api/lights/transitions", {"group": "eyes", "color": "#0080ff"}, status=202
        )
        assert self.wait(speech)["status"] == "succeeded"
        assert self.wait(light)["status"] == "succeeded"
        result = self.wait(action)
        assert (
            result["status"] == "succeeded"
            and 2.5 <= result["result"]["planned_duration_seconds"] <= 12
        )
        point = next(item for item in catalog["items"] if item["name"] == "point")
        assert point["required_posture"] == "StandInit"
        assert next(item for item in point["variants"] if item["side"] == "right") == right
        action = self.request(
            "POST", "/api/motion/gesture_runs", {"name": "point"}, status=202, schema="Operation"
        )
        assert action["resources"] == right["resources"]
        assert self.wait(action)["status"] == "succeeded"
        action = self.request(
            "POST",
            "/api/motion/gesture_runs",
            {"name": "wave", "side": "left", "repetitions": 3},
            status=202,
        )
        path = "/api/operations/" + action["id"]
        deadline = time.monotonic() + 2
        while self.request("GET", path)["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        time.sleep(0.15)
        self.request("POST", path + "/cancel", {}, status=202)
        cancelled = self.wait(action)
        assert cancelled["status"] == "cancelled" and cancelled["result"]["stop_confirmed"]

    def presentation_sequence(self):
        script_file = Path(__file__).with_name("presentation-sequence.json")
        if not script_file.is_file():
            script_file = (
                script_file.parent.parent / "contracts/fixtures/presentation-sequence.json"
            )
        script = json.loads(script_file.read_text())
        schema = self.request("GET", "/api/sequences/schema")
        Draft202012Validator(schema).validate(script)
        validated = self.request(
            "POST", "/api/sequences/validate", script, schema="SequenceValidation"
        )
        assert validated["valid"] and validated["maximum_parallel_commands"] == 3
        assert validated["estimated_duration_seconds"] is None
        assert len(validated["timeline"]) == 7
        start = self.request("POST", "/api/sequences/runs", script, status=202, schema="Operation")
        assert start["kind"] == "sequence.run" and len(start["child_operation_ids"]) == 7
        end = self.wait(start, timeout=10)
        assert end["status"] == "succeeded", end
        self.validate("SequenceResult", end["result"])
        children = self.request(
            "GET",
            "/api/operations?" + urlencode({"parent_id": start["id"], "limit": 100}),
            schema="OperationPage",
        )
        assert {child["id"] for child in children["items"]} == set(start["child_operation_ids"])
        assert all(child["status"] == "succeeded" for child in children["items"])
        assert [child["sequence_path"] for child in children["items"]] == [
            [0],
            [1],
            [2, 0],
            [2, 1],
            [2, 2],
            [3],
            [4],
        ]
        parallel_children = [
            child for child in children["items"] if child["sequence_path"][:1] == [2]
        ]
        assert max(child["started_at"] for child in parallel_children) < min(
            child["finished_at"] for child in parallel_children
        )
        motion = self.request("GET", "/api/state?include=motion&wait_for_fresh_ms=1000")
        value = motion["groups"]["motion"]["value"]
        self.validate("MotionStateValue", value)
        assert value["awake"] is False
        assert (value["posture"], value["posture_family"]) == ("Crouch", "Crouching")
        for route, body in (
            ("wake", {}),
            ("posture_changes", {"name": "StandInit"}),
            ("stiffness_changes", {"targets": {"Body": 0.5}, "duration": 0.1}),
        ):
            ready = self.request("POST", "/api/motion/" + route, body, status=202)
            assert self.wait(ready)["status"] == "succeeded"

    def velocity_control(self):
        path = "/api/motion/velocity"
        self.request(
            "GET", "/api/state?include=joints,motion&wait_for_fresh_ms=1000", schema="State"
        )
        payload = {"control_id": "raw-velocity", "sequence": 0, "x": 0.05, "ttl": 0.75}
        first = self.request("PUT", path, payload, status=202, schema="Operation")
        assert first["kind"] == "motion.velocity_control" and "locomotion" in first["resources"]
        update = {**payload, "sequence": 1, "x": 0.06, "y": -0.02}
        accepted = self.request("PUT", path, update, status=202, schema="Operation")
        duplicate = self.request("PUT", path, update, status=202, schema="Operation")
        assert accepted["id"] == duplicate["id"] == first["id"]
        assert accepted["control"]["expires_at"] == duplicate["control"]["expires_at"]
        old = self.request("PUT", path, payload, status=409, schema="Error")
        assert old["error"]["code"] == "stale_sequence"
        ended = self.wait(first)
        assert ended["status"] == "succeeded", ended
        result = ended["result"]
        assert result["reason"] == "velocity_expired" and result["stop"]["confirmed"]
        assert result["dispatched_sequence"] == 1
        rejected = self.request("PUT", path, {**update, "sequence": 2}, status=409, schema="Error")
        assert rejected["error"]["code"] == "control_ended"

    def stream(
        self,
        subscription,
        *,
        reconnect=False,
        touch=False,
        contacts=(),
        observations=(),
        on_ready=None,
    ):
        conn = self.connection(timeout=3)
        headers = {
            "X-Session-ID": self.session,
        }
        if reconnect:
            headers["Last-Event-ID"] = "deliberately-not-a-replay-cursor"
        conn.request("GET", subscription["stream_url"], headers=headers)
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type").startswith("text/event-stream")
        wanted = {"stream.ready", "state.sample"}
        if reconnect:
            wanted.add("stream.reset")
        if touch:
            wanted.add("touch.changed")
        seen, fields, ids = set(), {}, set()
        expected_contacts = {(sensor, level) for sensor in contacts for level in (False, True)}
        edges, levels = set(), set()
        pending_observations = list(observations)
        deadline = time.monotonic() + (16 if contacts else 5)
        try:
            while (
                wanted - seen
                or expected_contacts - edges
                or expected_contacts - levels
                or pending_observations
            ) and time.monotonic() < deadline:
                raw = response.readline(262145)
                assert raw and len(raw) <= 262144, "Unexpected EOF or oversized frame"
                line = raw.decode("utf-8").rstrip("\r\n")
                if line.startswith(":"):
                    continue
                if not line:
                    if "data" not in fields:
                        continue
                    event = json.loads(fields["data"])
                    self.validate("Event", event)
                    assert fields["id"] == event["id"] and fields["event"] == event["type"]
                    assert event["id"] not in ids
                    ids.add(event["id"])
                    seen.add(event["type"])
                    if event["type"] == "stream.ready" and on_ready:
                        on_ready()
                    for expected in pending_observations[:]:
                        kind, schema, data = expected
                        if event["type"] == kind and (
                            data(event["data"]) if callable(data) else event["data"] == data
                        ):
                            self.validate(schema, event["data"])
                            pending_observations.remove(expected)
                    if event["type"] == "touch.changed":
                        edges.add((event["data"]["sensor"], event["data"]["pressed"]))
                    elif event["type"] == "state.sample":
                        group = event["data"]["state"]["groups"].get("sensors", {})
                        value = group.get("value") or {}
                        if group.get("quality") == "fresh":
                            levels.update(value.get("touch", {}).items())
                    fields = {}
                else:
                    key, _, value = line.partition(":")
                    fields[key] = value.removeprefix(" ")
            assert wanted <= seen, (wanted, seen)
            assert not pending_observations, ("missing observations", pending_observations)
            assert expected_contacts <= edges, ("missing contact edges", expected_contacts - edges)
            assert expected_contacts <= levels, (
                "missing contact levels",
                expected_contacts - levels,
            )
        finally:
            response.close()
            conn.close()
        return seen


def run(url):
    probe = Probe(url)
    probe.schemas = probe.request("GET", "/api/schemas.json")
    robot = probe.request("GET", "/api/robot", schema="Robot")
    assert robot["backend"] in {"fake", "native-fixture"}, "Conformance dispatch is robot-free only"
    deadline = time.monotonic() + 10
    while robot["connection"] != "connected":
        assert time.monotonic() < deadline, robot
        time.sleep(0.1)
        robot = probe.request("GET", "/api/robot", schema="Robot")
    capabilities = probe.request("GET", "/api/robot/capabilities", schema="Capabilities")
    captures = capabilities["features"]["vision.captures"]["status"] == "available"
    previews = capabilities["features"]["vision.previews"]["status"] == "available"
    video = capabilities["features"]["recordings.camera"]["status"] == "available"
    microphone = capabilities["features"]["recordings.microphone"]["status"] == "available"
    audio_upload = capabilities["features"]["assets.audio_upload"]["status"] == "available"
    audio_playback = capabilities["features"]["audio.playback"]["status"] == "available"
    if robot["backend"] == "native-fixture":
        assert previews, "Native container preview must use the pinned FFmpeg encoder"
    faces = capabilities["features"]["vision.faces"]["status"] == "available"
    landmarks = capabilities["features"]["vision.landmarks"]["status"] == "available"
    people = capabilities["features"]["vision.people"]["status"] == "available"
    tracker = capabilities["features"]["vision.face_tracking"]["status"] == "available"
    velocity = capabilities["features"]["motion.velocity"]["status"] == "available"
    behaviors = capabilities["features"]["behaviors.runs"]["status"] == "available"
    gestures = capabilities["features"]["motion.gestures"]["status"] == "available"
    sensor_state = probe.request(
        "GET", "/api/state?include=sensors&wait_for_fresh_ms=1000", schema="State"
    )
    sensor_value = sensor_state["groups"]["sensors"]["value"]
    probe.validate("SensorStateValue", sensor_value)
    sensors = probe.request("GET", "/api/sensors", schema="Sensors")
    assert {"touch.hand.left.back", "touch.hand.right.back", "bumper.left", "bumper.right"} <= {
        item["id"] for item in sensors["items"]
    }
    for item in sensors["items"]:
        value = sensor_value
        for key in item["state_path"]:
            value = value[key]
        assert value is not None or item.get("producer") == "sonar", item
    assert sensor_value["readings"]["inertial.angle.x"] == {"value": 0.0, "reason": None}
    assert sensor_value["readings"]["foot.contact"] == {"value": True, "reason": None}
    assert sensor_value["readings"]["joint.HeadYaw.temperature"] == {"value": 35.0, "reason": None}
    joints = probe.request("GET", "/api/motion/joints", schema="Joints")
    assert joints["availability"]["status"] == "available"
    assert joints["chains"]["Head"] == ["HeadYaw", "HeadPitch"]
    assert next(item for item in joints["items"] if item["name"] == "LHand")["unit"] == "ratio"
    probe.request("GET", "/api/motion/postures", schema="Postures")
    state = probe.request(
        "GET", "/api/state?include=joints,motion&wait_for_fresh_ms=1000", schema="State"
    )
    assert state["groups"]["motion"]["quality"] == "fresh"
    stale = probe.request("GET", "/api/state?include=motion,sensors&max_age_ms=0", schema="State")
    for group in stale["groups"].values():
        assert group["quality"] == "stale" and group["reason"] == "sample_too_old"
    probe.validate("JointStateValue", state["groups"]["joints"]["value"])
    probe.validate("MotionStateValue", state["groups"]["motion"]["value"])
    assert state["groups"]["joints"]["value"]["measured"]["HeadYaw"] == 0.1
    assert state["groups"]["joints"]["value"]["commanded"]["HeadYaw"] == 0.2
    session = probe.request(
        "POST",
        "/api/sessions",
        {"name": "raw-http-conformance"},
        status=201,
        schema="Session",
        headers={"Idempotency-Key": "session"},
    )
    again = probe.request(
        "POST",
        "/api/sessions",
        {"name": "raw-http-conformance"},
        status=201,
        headers={"Idempotency-Key": "session"},
    )
    assert again["id"] == session["id"]
    probe.session = session["id"]
    try:
        probe.sensor_observers()
        probe.threshold_subscription()
        if velocity:
            probe.velocity_control()
        if captures:
            probe.camera_capture()
        if previews:
            probe.camera_previews(captures)
        if faces:
            probe.vision_observers()
        if landmarks:
            probe.vision_observers("landmarks")
        if people:
            probe.vision_observers("people")
        if tracker:
            probe.face_tracker()
        if behaviors:
            probe.behaviors()
        lights = probe.request("GET", "/api/lights", schema="LightCatalog")["support"]["status"]
        if lights == "available":
            probe.light_transitions()
        operation = probe.request(
            "POST",
            "/api/speech/utterances",
            {"text": "Contract check"},
            status=202,
            schema="Operation",
            headers={"Idempotency-Key": "speech"},
        )
        again = probe.request(
            "POST",
            "/api/speech/utterances",
            {"text": "Contract check"},
            status=202,
            headers={"Idempotency-Key": "speech"},
        )
        assert again["id"] == operation["id"]
        probe.request(
            "POST",
            "/api/speech/utterances",
            {"text": "Changed content"},
            status=409,
            schema="Error",
            headers={"Idempotency-Key": "speech"},
        )
        assert probe.wait(operation)["status"] == "succeeded"
        speech_options = probe.request("GET", "/api/speech/options", schema="SpeechOptions")
        assert speech_options["support"]["status"] == "available"
        assert speech_options["default_language"] in speech_options["languages"]
        assert speech_options["volume"] == {"minimum": 0, "maximum": 1, "default": 0.5}
        assert speech_options["rate"] == {"minimum": 0.5, "maximum": 2, "default": 1}
        animated = speech_options["animated"]["status"] == "available"
        if animated:
            utterance = probe.request(
                "POST",
                "/api/speech/utterances",
                {"text": "The animated speech fixture is ready.", "animated": True},
                status=202,
                schema="Operation",
            )
            assert utterance["kind"] == "speech.animated_utterance"
            assert {"speech.output", "locomotion", "joint.HeadYaw"} <= set(utterance["resources"])
            outcome = probe.wait(utterance)
            assert outcome["status"] == "succeeded" and outcome["result"]["animated"] is True
        autonomy = probe.request(
            "POST",
            "/api/autonomy/transitions",
            {"settings": {"life_state": "disabled", "basic_awareness": False, "breathing": False}},
            status=202,
            schema="Operation",
        )
        autonomy_result = probe.wait(autonomy)
        assert autonomy_result["status"] == "succeeded", autonomy_result
        assert all(
            item["status"] in {"applied", "unchanged"}
            for item in autonomy_result["result"]["settings"]
        )
        state = probe.request(
            "GET", "/api/state?include=autonomy&wait_for_fresh_ms=1000", schema="State"
        )
        probe.validate("AutonomyStateValue", state["groups"]["autonomy"]["value"])
        assert state["groups"]["autonomy"]["value"]["settings"]["life_state"] == "disabled"
        probe.autonomy_profiles()
        previous = probe.request(
            "POST",
            "/api/motion/joint_moves",
            {"positions": {"HeadYaw": 0.1}, "duration": 2},
            status=202,
            schema="Operation",
        )
        replacement = probe.request(
            "POST",
            "/api/motion/joint_moves",
            {"positions": {"HeadYaw": 0}, "duration": 0.1, "replace_operation_id": previous["id"]},
            status=202,
            schema="Operation",
        )
        assert replacement["replaces_operation_id"] == previous["id"]
        assert probe.wait(replacement)["status"] == "succeeded"
        assert probe.wait(previous)["status"] in {"cancelled", "succeeded"}
        probe.recorder_trajectory()
        for route, body in [
            ("stiffness_changes", {"targets": {"Head": 0.7}, "duration": 0.1}),
            ("rest", {}),
            ("wake", {}),
            ("posture_changes", {"name": "StandInit"}),
            ("stiffness_changes", {"targets": {"Body": 0.5}, "duration": 0.1}),
        ]:
            configured = probe.request(
                "POST", "/api/motion/" + route, body, status=202, schema="Operation"
            )
            result = probe.wait(configured)
            assert result["status"] == "succeeded" and result["result"]["state_refreshed"]
        owners = probe.request("GET", "/api/robot/diagnostics")["configuration_owners"]
        assert owners["joint.HeadYaw"] == session["id"]
        if gestures:
            probe.gestures()
        probe.request(
            "POST",
            "/api/speech/utterances",
            {"text": "bad", "volume": "1"},
            status=400,
            schema="Error",
        )
        if (
            probe.request("GET", "/api/robot/capabilities")["features"]["recordings"]["status"]
            == "available"
        ):
            probe.sample_recording()
        if video:
            probe.camera_recording()
        if microphone:
            probe.microphone_recording()
        if audio_upload:
            audio_asset = probe.upload_audio()
            if audio_playback:
                played = probe.wait(
                    probe.request(
                        "POST",
                        "/api/audio/playbacks",
                        {"asset_id": audio_asset, "volume": 0.5},
                        status=202,
                        schema="Operation",
                    )
                )
                assert played["status"] == "succeeded" and played["kind"] == "audio.playback", (
                    played
                )
                assert played["result"]["asset_id"] == audio_asset
                assert played["result"]["frames_submitted"] > 0
        subscription = probe.request(
            "POST",
            "/api/events/subscriptions",
            {
                "events": ["touch.changed"],
                "samples": [{"groups": ["sensors"], "rate_hz": 5}],
            },
            status=201,
            schema="Subscription",
        )
        probe.stream(subscription, touch=robot["backend"] == "native-fixture")
        deadline = time.monotonic() + 3
        while probe.request("GET", "/api/events/subscriptions/" + subscription["id"])["connected"]:
            assert time.monotonic() < deadline, "Socket detach did not release stream slot"
            time.sleep(0.05)
        probe.stream(subscription, reconnect=True)
        probe.request("DELETE", "/api/events/subscriptions/" + subscription["id"], status=204)
        if gestures:
            probe.presentation_sequence()
        restore_probe = probe.request(
            "POST",
            "/api/autonomy/profile_runs",
            {"profile": "interactive", "restore_on_close": True},
            status=202,
            schema="Operation",
        )
        assert probe.wait(restore_probe)["status"] == "succeeded"
    finally:
        cleanup = probe.request(
            "POST",
            "/api/sessions/" + session["id"] + "/close",
            {},
            status=202,
            schema="Operation",
        )
        cleanup_result = probe.wait(cleanup)
        assert cleanup_result["status"] == "succeeded", cleanup_result
        assert (
            session["id"]
            not in probe.request("GET", "/api/robot/diagnostics")["configuration_owners"].values()
        )
    restored = cleanup_result["result"]["autonomy_restoration"]
    probe.validate("AutonomyRestoration", restored)
    assert restored["status"] == "restored", restored
    assert any(
        item["setting"] == "life_state" and item["observed"] == "disabled"
        for item in restored["settings"]
    )
    return {
        "backend": robot["backend"],
        "contract_version": robot["contract_version"],
        "checks": [
            "discovery",
            "state",
            "observation_freshness",
            "shared_sonar_observers",
            "passive_threshold_subscription",
            "session",
            "idempotency",
            "speech",
            "speech_options",
            "joint_discovery_and_trajectory",
            "motion_configuration_and_ownership",
            "autonomy_profiles_and_observed_changes",
            "guarded_autonomy_restoration_on_close",
            "validation",
            "sse",
            "reconnect_without_replay",
            "cleanup",
        ]
        + (["camera_capture_and_download"] if captures else [])
        + (["shared_camera_previews_and_still_capture"] if previews else [])
        + (["camera_recording_asset"] if video else [])
        + (["microphone_recording_asset"] if microphone else [])
        + (["wav_upload_asset_and_retry"] if audio_upload else [])
        + (["wav_audio_playback"] if audio_upload and audio_playback else [])
        + (["vision_observer_sharing_and_detections"] if faces else [])
        + (["landmark_observer_sharing_and_detections"] if landmarks else [])
        + (["people_observer_sharing_and_detections"] if people else [])
        + (["head_only_face_tracker_and_scoped_stop"] if tracker else [])
        + (["ordered_velocity_expiry"] if velocity else [])
        + (["light_transitions_and_readback"] if lights == "available" else [])
        + (["animated_speech"] if animated else [])
        + (["installed_behavior_run_and_stop"] if behaviors else [])
        + (
            [
                "parallel_wave_speech_and_lights",
                "point_gesture",
                "server_side_presentation_sequence",
            ]
            if gestures
            else []
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    args = parser.parse_args()
    print(json.dumps(run(args.url), indent=2))
