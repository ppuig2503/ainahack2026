"""Servidor y página de prueba del protocolo 1 de Descriu."""
import argparse
import asyncio
import io
import json
import math
import struct
import time
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

PAGE = Path(__file__).resolve().parents[1] / "test-page"
LINES = [
    (2, "Una noia obre la porta."),
    (8, "Un home deixa les claus damunt la taula."),
    (14, "La noia assenyala la finestra."),
    (20, "Tots dos miren cap al carrer."),
    (26, "La porta es tanca a poc a poc."),
]
ERRORS = {
    "video_not_allowed": ("Aquest vídeo no està a la llista permesa", False),
    "bad_message": ("El missatge no és vàlid", False),
    "unsupported_protocol": ("La versió del protocol no és compatible", False),
    "video_too_long": ("El vídeo és massa llarg", False),
    "video_unavailable": ("El vídeo no està disponible", True),
    "chunk_failed": ("No s’ha pogut preparar un fragment", True),
    "internal": ("Hi ha hagut un error al servidor", True),
}


def tone(frequency):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"".join(struct.pack("<h", round(2400 * math.sin(i * frequency * math.tau / 8000)))
                                 for i in range(16000)))
    return buf.getvalue()


def create_app(options):
    sounds = {}

    @asynccontextmanager
    async def lifespan(app):
        for index, (start, _) in enumerate(LINES):
            sounds[f"ad-{start:.2f}.wav"] = tone(240 + index * 60)
        yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origin_regex=r"chrome-extension://[a-p]{32}",
                       allow_methods=["GET"])

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/media/mock/{name}")
    async def media(name: str):
        if name not in sounds:
            raise HTTPException(404)
        return Response(sounds[name], media_type="audio/wav")

    @app.websocket("/ws/stream")
    async def stream(ws: WebSocket):
        await ws.accept()
        connection = uuid4().hex
        position = 0

        async def receive():
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = raw
            with options.log.open("a", encoding="utf-8") as file:
                print(json.dumps(dict(time=time.time(), connection=connection, message=msg)), file=file)
            return msg if isinstance(msg, dict) else {}

        async def error(code):
            message, retryable = ERRORS[code]
            await ws.send_json(dict(type="error", code=code, message=message, retryable=retryable,
                                    range=[0, 30] if code == "chunk_failed" else None))

        async def status(done=False):
            await ws.send_json(dict(type="status", state="complete" if done else "processing",
                                    position=position, buffer_ahead=max(0, 40-position) if done else 0,
                                    ready_ranges=[[0, 40]] if done else [],
                                    message="Descripcions a punt" if done else "Preparant les descripcions"))

        async def publish():
            await status()
            delay = options.delay
            while delay > 0:
                await asyncio.sleep(min(delay, 5))
                delay -= 5
                if delay > 0:
                    await status()
            for start, text in LINES:
                key = f"ad-{start:.2f}"
                segment = dict(kind="ad", id=key, start=start, end=start+2, text={"ca": text},
                               audio_url=f"/media/mock/{key}.wav", confidence=1, review=False, mode="duck")
                for _ in range(2 if options.duplicate else 1):
                    await ws.send_json(dict(type="segment", segment=segment))
            await status(True)
            await ws.send_json(dict(type="complete", segments=len(LINES)))

        async def listen():
            nonlocal position
            while True:
                msg = await receive()
                if msg.get("type") == "bye":
                    return
                if msg.get("type") != "position" or not isinstance(msg.get("t"), (int, float)):
                    await error("bad_message")
                    return
                position = msg["t"]

        tasks = []
        try:
            hello = await receive()
            video = hello.get("video") or {}
            if hello.get("type") != "hello" or not isinstance(video, dict) or not video.get("id"):
                await error("bad_message")
                return
            if hello.get("protocol") != 1:
                await error("unsupported_protocol")
                return
            if options.error:
                await error(options.error)
                if options.error != "chunk_failed":
                    return
            position = hello["position"]
            prefix = "yt-" if video["source"] == "youtube" else ""
            await ws.send_json(dict(type="ready", protocol=1, video_id=prefix+video["id"],
                                    duration=40, title="Prova de Descriu", chunk_seconds=30, buffer_target=60))
            receiver = asyncio.create_task(listen())
            sender = asyncio.create_task(publish())
            tasks.extend([receiver, sender])
            stop = [receiver]
            if options.drop_after is not None:
                timer = asyncio.create_task(asyncio.sleep(options.drop_after))
                tasks.append(timer)
                stop.append(timer)
            await asyncio.wait(stop, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):
                pass

    return app


page = FastAPI()


@page.get("/watch")
async def watch():
    return FileResponse(PAGE / "index.html")


@page.get("/clip.mp4")
async def clip():
    return FileResponse(PAGE / "clip.mp4")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delay", type=float, default=0, metavar="SECONDS")
    parser.add_argument("--drop-after", type=float, metavar="SECONDS")
    parser.add_argument("--duplicate", action="store_true")
    parser.add_argument("--error", choices=ERRORS)
    parser.add_argument("--log", type=Path, default=Path(__file__).with_name("messages.jsonl"))
    parser.add_argument("--page", action="store_true", help="Sirve solo la página de prueba")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    uvicorn.run(page if args.page else create_app(args), host="127.0.0.1",
                port=args.port if args.port is not None else (8765 if args.page else 8000))
