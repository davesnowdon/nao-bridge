import asyncio
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "clients" / "python"))

from nao_bridge_client import AsyncNao, Nao, SpeechReadyTimeout  # noqa: E402

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


async def command(*args):
    """Run the installed command the way a shell user would."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "nao_bridge_client",
        *args,
        env={**os.environ, "PYTHONPATH": str(ROOT / "clients" / "python")},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode, stdout.decode(), stderr.decode()


async def set_speech(core, available):
    await core.backend_event("connection", {**core.info, "speech": {"available": available}})


def count_readiness_polls(core, monkeypatch):
    """Count reads of the speech options, so a test can prove a client really waited."""
    polls = []
    original = core.speech_options

    def counted():
        polls.append(core.clock())
        return original()

    monkeypatch.setattr(core, "speech_options", counted)
    return polls


async def until(condition, seconds=15):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


def live_sessions(core):
    return [item for item in core.sessions.values() if item.public["status"] == "active"]


async def test_one_command_speaks_and_leaves_no_session_behind(socket_rig):
    async with socket_rig() as (url, core, backend):
        code, out, err = await command("say", "Hello from the shell", "--bridge", url)

        assert code == 0, err
        assert out.strip().endswith(" succeeded")
        spoken = [item for item in backend.calls if item["action"] == "speech"]
        assert [item["payload"]["text"] for item in spoken] == ["Hello from the shell"]
        assert not live_sessions(core)


async def test_one_command_saves_a_photo_and_clears_the_bridge_copy(socket_rig, tmp_path):
    async with socket_rig(asset_directory=tmp_path / "assets") as (url, core, _):
        photo = tmp_path / "photo.png"

        code, out, err = await command(
            "capture", str(photo), "--resolution", "640x480", "--bridge", url
        )

        assert code == 0, err
        assert out.strip() == str(photo)
        assert photo.read_bytes().startswith(PNG_SIGNATURE)
        assert not core.recordings.assets
        assert not live_sessions(core)

        code, _, err = await command("capture", str(photo), "--bridge", url)
        assert code == 1 and "--overwrite" in err
        assert not core.recordings.assets

        code, _, err = await command(
            "capture", str(photo), "--overwrite", "--keep", "--bridge", url
        )
        assert code == 0, err
        assert len(core.recordings.assets) == 1


async def test_command_failures_name_the_bridge_error_and_exit_one(socket_rig, tmp_path):
    async with socket_rig() as (url, core, backend):
        await set_speech(core, False)

        code, out, err = await command("say", "Hello", "--bridge", url)

        assert code == 1 and out == ""
        assert "unsupported" in err
        assert not [item for item in backend.calls if item["action"] == "speech"]

        code, _, err = await command("capture", str(tmp_path / "photo.png"), "--bridge", url)
        assert code == 1 and err.startswith("nao-bridge-client: ")

    code, _, err = await command("say", "Hello", "--bridge", url, "--timeout", "2")
    assert code == 1 and "transport_error" in err


async def test_say_can_wait_for_speech_that_becomes_available_late(socket_rig, monkeypatch):
    async with socket_rig() as (url, core, backend):
        await set_speech(core, False)
        polls = count_readiness_polls(core, monkeypatch)
        running = asyncio.create_task(
            command("say", "Ready now", "--ready-timeout", "15", "--bridge", url)
        )
        await until(lambda: len(polls) >= 2)
        assert not running.done()
        assert not [item for item in backend.calls if item["action"] == "speech"]
        await set_speech(core, True)

        code, _, err = await running

        assert code == 0, err
        assert [i["payload"]["text"] for i in backend.calls if i["action"] == "speech"] == [
            "Ready now"
        ]


async def test_wait_ready_returns_options_once_speech_is_available(socket_rig, monkeypatch):
    async with socket_rig() as (url, core, _), AsyncNao(url) as nao:
        assert (await nao.speech.wait_ready(timeout=1)).support.status == "available"
        assert nao.session_id is None

        await set_speech(core, False)
        polls = count_readiness_polls(core, monkeypatch)
        waiting = asyncio.create_task(nao.speech.wait_ready(timeout=15, poll_interval=0.05))
        await until(lambda: len(polls) >= 3)
        assert not waiting.done()
        await set_speech(core, True)
        assert (await waiting).support.status == "available"


async def test_wait_ready_times_out_with_the_reason_in_both_clients(socket_rig):
    async with socket_rig() as (url, core, _):
        await set_speech(core, False)
        async with AsyncNao(url) as nao:
            with pytest.raises(SpeechReadyTimeout) as raised:
                await nao.speech.wait_ready(timeout=0.2, poll_interval=0.05)
            assert isinstance(raised.value, TimeoutError)
            assert raised.value.reason == (await nao.speech.options()).support.reason
            with pytest.raises(ValueError):
                await nao.speech.wait_ready(timeout=-1)
            with pytest.raises(ValueError):
                await nao.speech.wait_ready(poll_interval=0)

        timed_out = threading.Event()

        def sync_wait():
            with Nao(url) as nao:
                with pytest.raises(SpeechReadyTimeout):
                    nao.speech.wait_ready(timeout=0.2, poll_interval=0.05)
                timed_out.set()
                return nao.speech.wait_ready(timeout=None, poll_interval=0.05)

        waiting = asyncio.create_task(asyncio.to_thread(sync_wait))
        await until(timed_out.is_set)
        await set_speech(core, True)
        assert (await waiting).support.status == "available"


async def test_a_malformed_bridge_address_is_a_usage_error_without_a_traceback():
    for address in ("localhost:3000", "http://["):
        code, out, err = await command("say", "Hello", "--bridge", address)

        assert code == 2 and out == ""
        assert "Traceback" not in err and "bridge" in err.lower()
