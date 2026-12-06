from types import SimpleNamespace

import pytest

from nao_bridge_client import BridgeError, SpeechReadyTimeout, cli


class StubNao:
    """Stands in for the sync client and records what the command asked of it."""

    def __init__(self, url, *, fail=None):
        self.url = url
        self.calls = []
        self.fail = fail or {}
        self.speech = SimpleNamespace(say=self._say, wait_ready=self._wait_ready)
        self.vision = SimpleNamespace(capture=self._capture)
        self.assets = SimpleNamespace(download=self._download, delete=self._delete)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append(("close", {}))
        return False

    def _record(self, name, **arguments):
        self.calls.append((name, arguments))
        if name in self.fail:
            raise self.fail[name]

    def _say(self, text, **options):
        self._record("say", text=text, **options)
        return SimpleNamespace(id="op-speech", status="succeeded")

    def _wait_ready(self, **options):
        self._record("wait_ready", **options)

    def _capture(self, camera=None, **options):
        self._record("capture", camera=camera, **options)
        result = self.fail.get("capture_result", {"asset_id": "a1"})
        return SimpleNamespace(
            id="op-capture", status="succeeded", data=SimpleNamespace(result=result)
        )

    def _download(self, asset_id, destination, **options):
        self._record("download", asset_id=asset_id, destination=destination, **options)

    def _delete(self, asset_id):
        self._record("delete", asset_id=asset_id)


@pytest.fixture
def run(monkeypatch, capsys):
    made = []

    def invoke(*argv, fail=None):
        def factory(url):
            if fail and "connect" in fail:
                raise fail["connect"]
            made.append(StubNao(url, fail=fail))
            return made[-1]

        monkeypatch.setattr(cli, "Nao", factory)
        code = cli.main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out, captured.err, made[-1] if made else None

    return invoke


def names(nao):
    return [name for name, _ in nao.calls]


def test_say_speaks_once_reports_the_operation_and_closes_the_session(run):
    code, out, err, nao = run("say", "Hello there", "--bridge", "http://robot:3000")

    assert code == 0 and err == ""
    assert nao.url == "http://robot:3000"
    assert names(nao) == ["say", "close"]
    assert nao.calls[0][1] == {
        "text": "Hello there",
        "timeout": 30.0,
        "animated": None,
        "voice": None,
        "language": None,
    }
    assert out == "op-speech succeeded\n"


def test_say_uses_the_local_bridge_by_default_and_forwards_speech_options(run):
    code, _, _, nao = run(
        "say",
        "Bonjour",
        "--animated",
        "--voice",
        "claire",
        "--language",
        "French",
        "--timeout",
        "5",
    )

    assert code == 0
    assert nao.url == "http://127.0.0.1:3000"
    assert nao.calls[0][1] == {
        "text": "Bonjour",
        "timeout": 5.0,
        "animated": True,
        "voice": "claire",
        "language": "French",
    }


def test_say_waits_for_speech_readiness_only_when_asked(run):
    _, _, _, nao = run("say", "Hello", "--ready-timeout", "45")

    assert names(nao) == ["wait_ready", "say", "close"]
    assert nao.calls[0][1] == {"timeout": 45.0}


def test_capture_saves_the_photo_then_removes_the_bridge_copy(run, tmp_path):
    photo = tmp_path / "photo.png"

    code, out, err, nao = run(
        "capture", str(photo), "--camera", "bottom", "--resolution", "640x480"
    )

    assert code == 0 and err == ""
    assert names(nao) == ["capture", "download", "delete", "close"]
    assert nao.calls[0][1] == {"camera": "bottom", "resolution": "640x480", "timeout": 30.0}
    assert nao.calls[1][1] == {"asset_id": "a1", "destination": photo, "overwrite": False}
    assert nao.calls[2][1] == {"asset_id": "a1"}
    assert out == f"{photo}\n"


def test_capture_keep_leaves_the_asset_on_the_bridge_and_overwrite_is_forwarded(run, tmp_path):
    _, _, _, nao = run("capture", str(tmp_path / "photo.png"), "--keep", "--overwrite")

    assert names(nao) == ["capture", "download", "close"]
    assert nao.calls[1][1]["overwrite"] is True


def test_capture_still_succeeds_when_the_bridge_copy_cannot_be_removed(run, tmp_path):
    photo = tmp_path / "photo.png"

    code, out, err, _ = run(
        "capture", str(photo), fail={"delete": BridgeError("not_found", "Unknown asset", 404)}
    )

    assert code == 0 and out == f"{photo}\n"
    assert "a1" in err and "not_found" in err


def test_capture_refuses_an_existing_file_before_asking_the_robot_for_anything(run, tmp_path):
    photo = tmp_path / "photo.png"
    photo.write_bytes(b"earlier photo")

    code, out, err, nao = run("capture", str(photo))

    assert code == 1 and out == ""
    assert "--overwrite" in err and str(photo) in err
    assert names(nao) == ["close"]
    assert photo.read_bytes() == b"earlier photo"


def test_capture_that_cannot_be_saved_still_removes_the_bridge_copy(run, tmp_path):
    photo = tmp_path / "photo.png"

    code, out, err, nao = run("capture", str(photo), fail={"download": OSError("disk full")})

    assert code == 1 and out == ""
    assert "disk full" in err
    assert names(nao) == ["capture", "download", "delete", "close"]


@pytest.mark.parametrize("result", [None, {}, {"asset_id": 7}, ["a1"]])
def test_capture_without_a_usable_asset_id_is_a_protocol_error_not_a_traceback(
    run, tmp_path, result
):
    code, out, err, nao = run(
        "capture", str(tmp_path / "photo.png"), fail={"capture_result": result}
    )

    assert code == 1 and out == ""
    assert "protocol_error" in err
    assert names(nao) == ["capture", "close"]


def test_a_malformed_bridge_address_is_a_usage_error(run, capsys):
    reason = "Expected an HTTP(S) bridge URL without query or fragment"

    with pytest.raises(SystemExit) as stopped:
        run("say", "Hello", "--bridge", "localhost:3000", fail={"connect": ValueError(reason)})

    assert stopped.value.code == 2
    assert reason in capsys.readouterr().err


def test_bridge_errors_exit_one_with_the_code_and_details_on_stderr(run):
    error = BridgeError(
        "invalid_request",
        "Request does not match SpeechCreate",
        400,
        details={"field": "text", "constraint": "minLength"},
    )

    code, out, err, nao = run("say", "", fail={"say": error})

    assert code == 1 and out == ""
    assert "invalid_request" in err and "Request does not match SpeechCreate" in err
    assert "field" in err and "minLength" in err
    assert names(nao)[-1] == "close"


def test_timeouts_exit_one_with_the_reason(run):
    code, _, err, _ = run(
        "say",
        "Hello",
        "--ready-timeout",
        "1",
        fail={"wait_ready": SpeechReadyTimeout("native_service_unavailable")},
    )

    assert code == 1
    assert "native_service_unavailable" in err


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["dance"],
        ["say"],
        ["capture"],
        ["say", "Hello", "--timeout", "0"],
        ["say", "Hello", "--timeout", "nan"],
        ["say", "Hello", "--ready-timeout", "-1"],
    ],
)
def test_usage_errors_exit_two_without_contacting_the_bridge(run, argv):
    with pytest.raises(SystemExit) as stopped:
        run(*argv)

    assert stopped.value.code == 2
