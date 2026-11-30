"""Publishes `lk.transcription` text streams the way the agent worker does (join page e2e).

A stand-in for the agent when the real worker is not running: it joins the room with the token
given in `LK_TOKEN`, then sends

- an agent segment (one open stream, grown in three chunks, closed with `lk.transcription_final`),
- a user segment sent on behalf of the user's identity (`sender_identity`), as the agent does
  for the transcript of what the person said,
- a segment whose text is HTML, to check it is shown as text.

Usage: `backend/.venv/bin/python scripts/e2e_join_captions.py <livekit_url> <user_identity>`
with `LK_TOKEN` in the environment. Exits after publishing, once `LK_HOLD_S` seconds have passed.
"""

import asyncio
import os
import sys

from livekit import rtc

TOPIC = "lk.transcription"


async def send(
    room: rtc.Room,
    segment: str,
    chunks: list[str],
    *,
    sender_identity: str | None = None,
    track: bool = True,
) -> None:
    attributes = {"lk.segment_id": segment, "lk.transcription_final": "false"}
    if track:
        attributes["lk.transcribed_track_id"] = "TR_fake"
    writer = await room.local_participant.stream_text(
        topic=TOPIC, attributes=attributes, sender_identity=sender_identity
    )
    for chunk in chunks:
        await writer.write(chunk)
        await asyncio.sleep(0.3)
    await writer.aclose(attributes={"lk.transcription_final": "true"})


async def main(url: str, user_identity: str) -> None:
    room = rtc.Room()
    await room.connect(url, os.environ["LK_TOKEN"])
    await asyncio.sleep(1.5)  # the page has registered its handler once it is connected
    await send(room, "SG_agent", ["Bonjour, ", "je suis ", "l'assistant."])
    await send(room, "SG_user", ["Salut, ça va ?"], sender_identity=user_identity)
    await send(room, "SG_html", ["<b>gras</b><img src=x onerror=alert(1)>"])
    await asyncio.sleep(float(os.environ.get("LK_HOLD_S", "4")))
    await room.disconnect()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
