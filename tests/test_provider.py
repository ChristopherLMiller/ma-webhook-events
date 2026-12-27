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
from music_assistant_models.enums import (
    EventType,
    FlowStepType,
    ImageType,
    PlaybackState,
    ProviderTier,
)
from music_assistant_models.errors import InvalidConfigValueError, MusicAssistantError
from music_assistant_models.event import MassEvent
from music_assistant_models.media_items import Album, Artist, MediaItemImage, ProviderMapping, Track
from music_assistant_models.player_queue import PlayerQueue
from music_assistant_models.queue_item import QueueItem
from music_assistant_models.translations import TRANSLATION_RESOLVER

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


async def _add_plugin(mass: MusicAssistant) -> Any:
    """Add the plugin, which asks for nothing, and return the provider."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    return _provider(mass, step.result["instance_id"])


def _provider(mass: MusicAssistant, instance_id: str) -> Any:
    provider = mass.get_provider(instance_id)
    assert provider is not None
    return provider


def _keys(entries: Any, option: str) -> list[str]:
    """Return the keys of an option, one for each webhook."""
    return [entry.key for entry in entries if entry.key.endswith(f"_{option}")]


async def _save(mass: MusicAssistant, instance_id: str, values: dict[str, Any]) -> Any:
    """Save options and return the provider, reloaded with them."""
    await mass.config.save_provider_config(DOMAIN, values, instance_id)
    await mass.config._reload_provider(instance_id)  # noqa: SLF001
    return _provider(mass, instance_id)


async def _add_webhook(mass: MusicAssistant, provider: Any, url: str, **options: Any) -> Any:
    """Add a webhook with the button, save its options and return the reloaded provider."""
    entries = await mass.config.invoke_provider_config_action(provider.instance_id, "add_webhook")
    prefix = _keys(entries, "webhook_url")[-1].removesuffix("webhook_url")
    values = {"webhook_url": url, "signing_secret": SECRET, **options}
    return await _save(
        mass, provider.instance_id, {f"{prefix}{key}": value for key, value in values.items()}
    )


async def _add_agent(mass: MusicAssistant, url: str, **options: Any) -> Any:
    """Add the plugin with one webhook and return the provider."""
    return await _add_webhook(mass, await _add_plugin(mass), url, **options)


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
    (action,) = _keys(await provider.get_config_entries(), "send_test")
    result = await provider.handle_config_action(action)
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
    provider = await _add_agent(mass, url, only_users=["someone"])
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


async def test_several_webhooks(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """Each webhook of one instance has its own url, secret, name, events and artwork options."""
    rec, url = receiver
    provider = await _add_agent(mass, url, webhook_name="First", authorization_header="Bearer 1")
    provider = await _add_webhook(
        mass, provider, url, webhook_name="Second", signing_secret=None, include_image=False
    )
    provider = await _add_webhook(mass, provider, url, webhook_name="Third", events=["seek"])
    assert len(mass.config.get("providers")[provider.instance_id]["values"]["webhooks"]) == 3
    queue = _queue("1", PlaybackState.PLAYING, 0, time.time())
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
    await asyncio.sleep(0.5)
    got = {json.loads(body)["agent"]: (headers, json.loads(body)) for headers, body in rec.requests}
    assert len(rec.requests) == 2
    assert set(got) == {"First", "Second"}
    assert got["First"][0]["Authorization"] == "Bearer 1"
    assert "X-MA-Signature" in got["First"][0]
    assert "Authorization" not in got["Second"][0]
    assert "X-MA-Signature" not in got["Second"][0]
    assert got["First"][1]["track"]["image_url"] == "https://example.com/cover.jpg"
    assert got["Second"][1]["track"]["image_url"] is None
    assert got["First"][1]["id"] != got["Second"][1]["id"]


async def test_remove_webhook(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """A removed webhook gets nothing more and leaves no secrets behind; the others stay."""
    rec, url = receiver
    provider = await _add_agent(mass, url, webhook_name="First")
    provider = await _add_webhook(mass, provider, url, webhook_name="Second")
    first = _keys(await provider.get_config_entries(), "remove_webhook")[0]
    entries = await mass.config.invoke_provider_config_action(provider.instance_id, first)
    assert len(_keys(entries, "webhook_url")) == 1
    prefix = first.removesuffix("remove_webhook")
    stored = mass.config.get(f"providers/{provider.instance_id}/values")
    assert not [key for key in stored if key.startswith(prefix)]
    for reloaded in (False, True):
        if reloaded:
            await mass.config._reload_provider(provider.instance_id)  # noqa: SLF001
            provider = _provider(mass, provider.instance_id)
        rec.requests.clear()
        await provider._on_queue_event(  # noqa: SLF001
            MassEvent(
                EventType.QUEUE_UPDATED,
                object_id="test_player",
                data=_queue("1", PlaybackState.PLAYING, 0, time.time()),
            )
        )
        await asyncio.sleep(0.5)
        assert [json.loads(body)["agent"] for _, body in rec.requests] == ["Second"]


async def test_webhook_without_url(mass: MusicAssistant) -> None:
    """A webhook whose url is not filled in does not block other changes; a wrong url is refused."""
    provider = await _add_plugin(mass)
    entries = await mass.config.invoke_provider_config_action(provider.instance_id, "add_webhook")
    assert isinstance(entries, list)
    # the options page keeps unsaved input only in entries that come without a value
    assert all(entry.value is None for entry in entries if entry.key.startswith("webhook_"))
    (url_key,) = _keys(entries, "webhook_url")
    (test_key,) = _keys(entries, "send_test")
    provider = await _save(mass, provider.instance_id, {"name": "Renamed"})
    with pytest.raises(MusicAssistantError, match="Enter the URL"):
        await provider.handle_config_action(test_key)
    with pytest.raises(InvalidConfigValueError):
        await mass.config.save_provider_config(DOMAIN, {url_key: "not a url"}, provider.instance_id)


async def test_texts_of_webhooks(mass: MusicAssistant) -> None:
    """The options of every webhook have their texts, under a heading with its name or number."""
    provider = await _add_agent(mass, "http://127.0.0.1/hook", webhook_name="Discord")
    await provider.handle_config_action("add_webhook")
    entries = await mass.config.get_provider_config_entries(provider.instance_id)
    token = TRANSLATION_RESOLVER.set(
        lambda key, owner=None, params=None: mass.translations.get_translation(
            key, owner=owner, params=params
        )
    )
    try:
        texts = [entry.to_dict() for entry in entries if "webhook" in entry.key]
    finally:
        TRANSLATION_RESOLVER.reset(token)
    assert all(text["label"] for text in texts)
    # the options page shows the sections in this order, but "generic" always first
    headings = list(dict.fromkeys(text["category_label"] for text in texts))
    assert headings == ["Webhook: Discord", "Webhook: 2", "More webhooks"]
    assert texts[-1]["key"] == "add_webhook"


async def test_only_one_instance(mass: MusicAssistant) -> None:
    """The plugin cannot be added a second time."""
    await _add_plugin(mass)
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.ABORT
    assert step.reason == "already_configured"
    assert len(await mass.config.get_provider_configs(provider_domain=DOMAIN)) == 1


def _artist(name: str, domain: str, *, in_library: bool = True) -> Artist:
    item_id = name.lower()
    return Artist(
        item_id=item_id,
        provider=domain,
        name=name,
        provider_mappings={
            ProviderMapping(
                item_id=item_id,
                provider_domain=domain,
                provider_instance=domain,
                in_library=in_library,
            )
        },
    )


async def test_artist_added(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """An artist new in the library is sent once, and only for the sources of the webhook."""
    rec, url = receiver
    await _add_agent(
        mass, url, events=["artist_added"], only_sources=["ytmusic"], skip_anonymous=True
    )
    added = await mass.music.artists.add_item_to_library(_artist("Wanted", "ytmusic"))
    payload = await rec.next_payload()
    assert payload["event"] == "artist_added"
    assert payload["user"] is None
    assert payload["data"] == {
        "uri": added.uri,
        "name": "Wanted",
        "mbid": None,
        "sources": [{"provider": "ytmusic", "item_id": "wanted"}],
    }
    # known already, from another source, and only stored for something else
    await mass.music.artists.add_item_to_library(_artist("Wanted", "ytmusic"))
    await mass.music.artists.add_item_to_library(_artist("Local", "filesystem_local"))
    await mass.music.artists.add_item_to_library(_artist("Other", "ytmusic", in_library=False))
    await asyncio.sleep(0.5)
    assert len(rec.requests) == 1


async def test_artist_of_added_album(mass: MusicAssistant, receiver: tuple[Receiver, str]) -> None:
    """The artist of an added album was not added itself, so it is not sent."""
    rec, url = receiver
    await _add_agent(mass, url, events=["artist_added"])
    artist = _artist("Album artist", "ytmusic", in_library=False)
    album = Album(
        item_id="album",
        provider="ytmusic",
        name="Album",
        provider_mappings={
            ProviderMapping(
                item_id="album",
                provider_domain="ytmusic",
                provider_instance="ytmusic",
                in_library=True,
            )
        },
    )
    album.artists.append(artist)
    await mass.music.albums.add_item_to_library(album)
    await asyncio.sleep(0.5)
    assert rec.requests == []


async def test_artist_added_with_user_filter(
    mass: MusicAssistant, receiver: tuple[Receiver, str]
) -> None:
    """Without knowing who added an artist, a webhook for some users does not get it."""
    rec, url = receiver
    await _add_agent(mass, url, events=["artist_added"], only_users=["someone"])
    await mass.music.artists.add_item_to_library(_artist("Wanted", "ytmusic"))
    await asyncio.sleep(0.5)
    assert rec.requests == []
