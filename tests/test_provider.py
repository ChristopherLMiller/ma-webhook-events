"""Tests of the provider, loaded by a real server."""

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from music_assistant_models.enums import EventType, ImageType, PlaybackState, ProviderTier
from music_assistant_models.event import MassEvent
from music_assistant_models.media_items import MediaItemImage, ProviderMapping, Track
from music_assistant_models.player_queue import PlayerQueue
from music_assistant_models.queue_item import QueueItem

from music_assistant.mass import MusicAssistant
from tests import DOMAIN

SECRET = "s3cret"  # noqa: S105 - a test value


class Receiver:
    """A local webhook that records what it receives."""

    def __init__(self) -> None:
        """Initialize."""
        self.requests: list[tuple[dict[str, str], bytes]] = []
        self.received = asyncio.Event()
        self.status = 204

    async def handle(self, request: web.Request) -> web.Response:
        """Record a request."""
        self.requests.append((dict(request.headers), await request.read()))
        self.received.set()
        return web.Response(status=self.status)

    async def next_payload(self) -> dict[str, Any]:
        """Wait for the next request and return its payload."""
        await asyncio.wait_for(self.received.wait(), 5)
        self.received.clear()
        payload: dict[str, Any] = json.loads(self.requests[-1][1])
        return payload

    def events(self) -> list[str]:
        """Return the events received so far."""
        return [json.loads(body)["event"] for _, body in self.requests]


@pytest.fixture
async def receiver() -> AsyncGenerator[tuple[Receiver, str]]:
    """Start a local webhook."""
    rec = Receiver()
    app = web.Application()
    app.router.add_post("/hook", rec.handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield rec, str(server.make_url("/hook"))
    await server.close()


async def _add_agent(mass: MusicAssistant, url: str) -> Any:
    """Add an agent through its setup flow and return the provider."""
    step = await mass.config.setup_provider(DOMAIN)
    step = await mass.config.submit_setup_flow(step.flow_id, {"webhook_url": "not a url"})
    assert step.result is None, "an invalid url was accepted"
    step = await mass.config.submit_setup_flow(
        step.flow_id, {"webhook_url": url, "signing_secret": SECRET}
    )
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert provider is not None
    return provider


def _queue(item_id: str, state: PlaybackState, position: float, updated: float) -> PlayerQueue:
    item = QueueItem(
        queue_id="test_player",
        queue_item_id=item_id,
        name=f"Artist - Song {item_id}",
        duration=200,
        userid=None,
    )
    return PlayerQueue(
        queue_id="test_player",
        active=True,
        display_name="Test player",
        available=True,
        items=2,
        state=state,
        current_item=item,
        elapsed_time=position,
        elapsed_time_last_updated=updated,
    )


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_test_event_is_signed(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """The test button posts a signed event."""
    rec, url = receiver
    provider = await _add_agent(mass, url)
    result = await provider.handle_config_action("send_test")
    assert "204" in result.message
    headers, body = rec.requests[-1]
    payload = json.loads(body)
    assert payload["event"] == "test"
    assert headers["X-MA-Event"] == "test"
    expected = hmac.new(
        SECRET.encode(), headers["X-MA-Timestamp"].encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    assert headers["X-MA-Signature"] == f"sha256={expected}"


async def test_queue_events(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """Track changes, seeks and state changes of a queue reach the webhook."""
    rec, url = receiver
    provider = await _add_agent(mass, url)
    now = time.time()

    def fire(queue: PlayerQueue) -> Any:
        return provider._on_queue_event(  # noqa: SLF001
            MassEvent(EventType.QUEUE_UPDATED, object_id=queue.queue_id, data=queue)
        )

    await fire(_queue("1", PlaybackState.PLAYING, 0, now))
    payload = await rec.next_payload()
    assert payload["event"] == "track_changed"
    assert payload["track"]["name"] == "Artist - Song 1"
    assert payload["track"]["ends_at"] == pytest.approx(now + 200, abs=0.01)
    assert payload["player"]["id"] == "test_player"

    # ten seconds later at 10 s: no seek; at 60 s: a seek
    await fire(_queue("1", PlaybackState.PLAYING, 10, now + 10))
    await fire(_queue("1", PlaybackState.PLAYING, 60, now + 11))
    payload = await rec.next_payload()
    assert payload["event"] == "seek"
    assert payload["data"]["to"] == 60

    await fire(_queue("1", PlaybackState.PAUSED, 61, now + 12))
    payload = await rec.next_payload()
    assert payload["event"] == "playback_state_changed"
    assert payload["data"] == {"previous": "playing", "state": "paused"}

    await fire(_queue("2", PlaybackState.PLAYING, 0, now + 13))
    await asyncio.sleep(0.5)
    assert rec.events()[-2:] == ["track_changed", "playback_state_changed"]
    assert rec.events().count("seek") == 1


async def test_resume_and_preview_length(
    mass: MusicAssistant, receiver: tuple[Receiver, str]
) -> None:
    """A resume counts from the moment it resumes, and a measured preview does not cut the length."""
    rec, url = receiver
    provider = await _add_agent(mass, url)
    now = time.time()

    def fire(queue: PlayerQueue) -> Any:
        return provider._on_queue_event(  # noqa: SLF001
            MassEvent(EventType.QUEUE_UPDATED, object_id=queue.queue_id, data=queue)
        )

    queue = _queue("1", PlaybackState.PLAYING, 0, now - 60)
    assert queue.current_item is not None
    # the catalog says 271 s; the server measured a 30 s stream
    queue.current_item.media_item = Track(
        item_id="1",
        provider="test",
        name="Song 1",
        duration=271,
        provider_mappings={
            ProviderMapping(item_id="1", provider_domain="test", provider_instance="test")
        },
    )
    queue.current_item.duration = 30
    await fire(queue)
    payload = await rec.next_payload()
    assert payload["track"]["duration"] == 271

    # paused at 40 s, 20 s ago; resumed now, with the position still from the pause
    queue.state = PlaybackState.PAUSED
    queue.elapsed_time, queue.elapsed_time_last_updated = 40, now - 20
    await fire(queue)
    await rec.next_payload()
    queue.state = PlaybackState.PLAYING
    await fire(queue)
    payload = await rec.next_payload()
    assert payload["data"]["state"] == "playing"
    assert payload["track"]["position"] == pytest.approx(40, abs=0.5)
    assert payload["track"]["started_at"] == pytest.approx(time.time() - 40, abs=0.5)

    # the player's next report, 5 s on, is no seek
    queue.elapsed_time, queue.elapsed_time_last_updated = 45, time.time() + 5
    await fire(queue)
    await asyncio.sleep(0.3)
    assert "seek" not in rec.events()


async def test_user_filter(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """An agent for some users sends nothing for playback without a user."""
    rec, url = receiver
    provider = await _add_agent(mass, url)
    provider.config.values["only_users"].value = ["someone"]
    await provider._on_queue_event(  # noqa: SLF001
        MassEvent(
            EventType.QUEUE_UPDATED,
            object_id="test_player",
            data=_queue("1", PlaybackState.PLAYING, 0, time.time()),
        )
    )
    await asyncio.sleep(0.5)
    assert rec.requests == []


async def test_local_artwork_is_embedded(
    mass: MusicAssistant, receiver: tuple[Receiver, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Artwork only this server can serve is sent along as a data url; public artwork is not."""
    rec, url = receiver
    provider = await _add_agent(mass, url)
    calls: list[str] = []

    async def thumbnail(path: str, *_args: Any, **_kwargs: Any) -> str:
        calls.append(path)
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(mass.metadata, "get_thumbnail", thumbnail)
    queue = _queue("1", PlaybackState.PLAYING, 0, time.time())
    assert queue.current_item is not None
    queue.current_item.image = MediaItemImage(
        type=ImageType.THUMB, path="/music/cover.jpg", provider="filesystem--x"
    )
    await provider._on_queue_event(  # noqa: SLF001
        MassEvent(EventType.QUEUE_UPDATED, object_id=queue.queue_id, data=queue)
    )
    payload = await rec.next_payload()
    assert payload["track"]["image_data"] == "data:image/jpeg;base64,AAAA"
    assert payload["track"]["image_url"]

    queue = _queue("2", PlaybackState.PLAYING, 0, time.time())
    assert queue.current_item is not None
    queue.current_item.image = MediaItemImage(
        type=ImageType.THUMB,
        path="https://example.com/cover.jpg",
        provider="spotify",
        remotely_accessible=True,
    )
    await provider._on_queue_event(  # noqa: SLF001
        MassEvent(EventType.QUEUE_UPDATED, object_id=queue.queue_id, data=queue)
    )
    payload = await rec.next_payload()
    assert payload["track"]["image_data"] is None
    assert payload["track"]["image_url"] == "https://example.com/cover.jpg"
    assert calls == ["/music/cover.jpg"]
