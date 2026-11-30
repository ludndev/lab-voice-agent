"""Tiny OpenAI-compatible fake for the join page end-to-end run (not used by CI).

Only `POST /v1/audio/speech` is implemented: it returns about two seconds of a 440 Hz tone as
MP3, so the real agent worker can speak its greeting and the test can measure audio energy in
the browser. Every other path answers 404 (the LLM and STT are never needed for the greeting).

Run with the backend interpreter, for example `backend/.venv/bin/python <this file> 18080`.
"""

import io
import sys

import av
import numpy as np
from aiohttp import web

RATE = 24000
SECONDS = 2


def make_mp3() -> bytes:
    t = np.arange(RATE * SECONDS) / RATE
    tone = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
    buf = io.BytesIO()
    out = av.open(buf, mode="w", format="mp3")
    stream = out.add_stream("mp3", rate=RATE)
    stream.layout = "mono"  # type: ignore[attr-defined]
    frame = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="s16", layout="mono")
    frame.sample_rate = RATE
    for packet in stream.encode(frame):  # type: ignore[attr-defined]
        out.mux(packet)
    for packet in stream.encode(None):  # type: ignore[attr-defined]
        out.mux(packet)
    out.close()
    return buf.getvalue()


MP3 = make_mp3()


async def speech(request: web.Request) -> web.Response:
    await request.read()
    return web.Response(body=MP3, content_type="audio/mpeg")


async def other(request: web.Request) -> web.Response:
    return web.json_response({"error": "not implemented"}, status=404)


def main() -> None:
    app = web.Application()
    app.router.add_post("/v1/audio/speech", speech)
    app.router.add_route("*", "/{tail:.*}", other)
    web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)


if __name__ == "__main__":
    main()
