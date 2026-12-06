"""Speech options, utterances, vocabulary listeners and WAV playback."""

import copy
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import Response

from ..core import Core
from .support import body, created, query, session


def register(app: FastAPI, core: Core) -> None:
    @app.get("/api/speech/options")
    async def speech_options(request: Request) -> dict[str, Any]:
        query(request, set())
        return core.speech_options()

    @app.post("/api/speech/utterances")
    async def speech(request: Request) -> Response:
        value = await body(request, "SpeechCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /speech/utterances",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.utterance(item, value),
        )
        return created(result, "operations", 202)

    @app.post("/api/speech/listeners")
    async def create_listener(request: Request) -> Response:
        query(request, set())
        value = await body(request, "ListenerCreate")
        owner = session(request)
        result = await core.idempotent(
            owner.public["id"],
            "POST /speech/listeners",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.listeners.create(owner, value),
        )
        return created(result, "speech/listeners", 201)

    @app.get("/api/speech/listeners/{listener_id}")
    async def get_listener(request: Request, listener_id: str) -> dict[str, Any]:
        query(request, set())
        return copy.deepcopy(
            core.listeners.get(listener_id, session(request, False).public["id"]).public
        )

    @app.patch("/api/speech/listeners/{listener_id}")
    async def configure_listener(request: Request, listener_id: str) -> Response:
        query(request, set())
        value = await body(request, "ListenerConfigure")
        item = core.listeners.get(listener_id, session(request).public["id"])
        return created(core.listeners.configure(item, value), "speech/listeners", 202)

    @app.post("/api/speech/listeners/{listener_id}/stop")
    async def stop_listener(request: Request, listener_id: str) -> Response:
        query(request, set())
        value = await body(request, "EmptyRequest")
        owner = session(request)
        item = core.listeners.get(listener_id, owner.public["id"])
        result = await core.idempotent(
            owner.public["id"],
            "POST /speech/listeners/" + listener_id + "/stop",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.listeners.stop(item),
        )
        return created(result, "speech/listeners", 202)

    @app.post("/api/audio/playbacks")
    async def play_audio(request: Request) -> Response:
        query(request, set())
        value = await body(request, "AudioPlaybackCreate")
        item = session(request)
        result = await core.idempotent(
            item.public["id"],
            "POST /audio/playbacks",
            request.headers.get("idempotency-key"),
            value,
            lambda: core.audio_playback(item, value),
        )
        return created(result, "operations", 202)
