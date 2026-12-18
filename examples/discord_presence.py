"""
Show what you play in Music Assistant as your Discord status ("Listening to ...").

Run this on the computer where the Discord app runs, then add a webhook to the Webhook
events plugin in Music Assistant with:

- Webhook URL: http://<this computer>:8765/hook
- Events: track changed, playback state changed, position changed (seek)
- Only for these users: you
- Signing secret: the same value as MA_WEBHOOK_SECRET below (optional)

Requirements: ``pip install aiohttp pypresence``. Create an application at
https://discord.com/developers/applications and put its id in DISCORD_CLIENT_ID; its name is
what Discord shows after "Listening to".

Environment variables:
    DISCORD_CLIENT_ID        the id of your Discord application (required)
    MA_WEBHOOK_SECRET        the signing secret of the webhook (optional)
    MA_USERNAME              only react to this Music Assistant user (optional)
    PORT                     the port to listen on (default 8765)
    DISCORD_ARTWORK_WEBHOOK  a Discord channel webhook URL (optional): artwork that the internet
                             cannot reach, such as that of local files, arrives embedded in
                             ``track.image_data``; Discord only shows images from a public URL,
                             so it is posted to this channel once and its link used instead.
                             Use a private channel of a server of your own.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any

from aiohttp import ClientSession, FormData, web
from pypresence import ActivityType, AioPresence

LOGGER = logging.getLogger("ma-discord")
CLIENT_ID = os.environ["DISCORD_CLIENT_ID"]
SECRET = os.environ.get("MA_WEBHOOK_SECRET", "")
USERNAME = os.environ.get("MA_USERNAME")
PORT = int(os.environ.get("PORT", "8765"))
ARTWORK_WEBHOOK = os.environ.get("DISCORD_ARTWORK_WEBHOOK")
# a signed request older than this is refused, so a captured one cannot be replayed later
MAX_AGE = 300


def _signature_ok(request_headers: Any, body: bytes) -> bool:
    if not SECRET:
        return True
    timestamp = request_headers.get("X-MA-Timestamp", "")
    try:
        if abs(time.time() - float(timestamp)) > MAX_AGE:
            return False
    except ValueError:
        return False
    digest = hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return hmac.compare_digest(
        request_headers.get("X-MA-Signature", ""), f"sha256={digest.hexdigest()}"
    )


def _clip(text: str | None, fallback: str) -> str:
    """Return text that Discord accepts: 2 to 128 characters."""
    text = (text or fallback).strip()
    return (text + "  ")[: max(2, min(len(text), 128))]


class Presence:
    """Keep the Discord status in line with the events of Music Assistant."""

    def __init__(self) -> None:
        """Initialize."""
        self.rpc = AioPresence(CLIENT_ID)
        self.connected = False
        self.session: ClientSession | None = None
        # uploaded artwork by the hash of its data; Discord's attachment links last about a day
        self.artwork: dict[str, tuple[float, str]] = {}

    async def image_url(self, track: dict[str, Any]) -> str | None:
        """Return a public URL of the artwork, uploading embedded artwork when needed."""
        data_url = track.get("image_data")
        if not data_url or not ARTWORK_WEBHOOK:
            url = track.get("image_url")
            # a url of the Music Assistant server itself is useless to Discord
            return url if url and "/imageproxy/" not in url else None
        key = hashlib.sha256(data_url.encode()).hexdigest()
        cached = self.artwork.get(key)
        if cached and time.time() - cached[0] < 12 * 3600:
            return cached[1]
        header, _, encoded = data_url.partition(",")
        mime = header.removeprefix("data:").split(";")[0] or "image/jpeg"
        form = FormData()
        form.add_field(
            "files[0]",
            base64.b64decode(encoded),
            filename=f"{key[:16]}.{mime.split('/')[-1]}",
            content_type=mime,
        )
        self.session = self.session or ClientSession()
        try:
            async with self.session.post(f"{ARTWORK_WEBHOOK}?wait=true", data=form) as resp:
                resp.raise_for_status()
                url = (await resp.json())["attachments"][0]["url"]
        except Exception:
            LOGGER.exception("Could not upload the artwork")
            return None
        if len(self.artwork) > 50:
            self.artwork.pop(next(iter(self.artwork)))
        self.artwork[key] = (time.time(), url)
        return url

    async def connect(self) -> None:
        """Connect to the Discord app, retrying until it runs."""
        while not self.connected:
            try:
                await self.rpc.connect()
                self.connected = True
                LOGGER.info("Connected to Discord")
            except Exception as err:  # noqa: BLE001 - pypresence raises several kinds
                LOGGER.warning("Discord is not reachable (%s); retrying in 15 s", err)
                await asyncio.sleep(15)

    async def handle(self, payload: dict[str, Any]) -> None:
        """Update or clear the status for one event."""
        user = payload.get("user") or {}
        if USERNAME and user.get("username") != USERNAME:
            return
        track = payload.get("track")
        if payload["event"] == "test":
            LOGGER.info("Received the test event of agent %s", payload.get("agent"))
            return
        if not self.connected:
            return
        try:
            if not track or track.get("state") != "playing":
                await self.rpc.clear()
                return
            await self.rpc.update(
                activity_type=ActivityType.LISTENING,
                details=_clip(track.get("name"), "Unknown title"),
                state=_clip(track.get("artist"), "Unknown artist"),
                large_image=await self.image_url(track),
                large_text=_clip(track.get("album"), "Music Assistant"),
                small_text=f"on {(payload.get('player') or {}).get('name', 'Music Assistant')}",
                # Discord takes unix time in milliseconds
                start=int(track["started_at"] * 1000),
                end=int(track["ends_at"] * 1000) if track.get("ends_at") else None,
            )
        except Exception:
            LOGGER.exception("Could not update the Discord status")
            self.connected = False
            asyncio.get_running_loop().create_task(self.connect())


async def main() -> None:
    """Listen for webhooks and keep the Discord status up to date."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    presence = Presence()
    asyncio.get_running_loop().create_task(presence.connect())

    async def hook(request: web.Request) -> web.Response:
        body = await request.read()
        if not _signature_ok(request.headers, body):
            return web.Response(status=401)
        await presence.handle(json.loads(body))
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/hook", hook)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()  # noqa: S104 - reached from the server
    LOGGER.info("Listening on port %s", PORT)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
