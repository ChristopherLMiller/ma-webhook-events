"""
Webhook events plugin for Music Assistant.

The plugin posts playback and library events as JSON to the webhooks added in its options. Each webhook has
its own url, authentication, events, users and players. Other apps act on the events, such as a
Discord rich presence that shows the track a user plays.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from music_assistant_models.config_entries import (
    ConfigActionResult,
    ConfigEntry,
    ConfigValueOption,
)
from music_assistant_models.enums import ConfigEntryType, EventType, PlaybackState, ProviderType
from music_assistant_models.errors import (
    ActionUnavailable,
    MediaNotFoundError,
    MusicAssistantError,
)
from music_assistant_models.media_items import Artist
from music_assistant_models.player_queue import PlayerQueue

from music_assistant.constants import CONF_PROVIDERS
from music_assistant.helpers.config_entries import PLAYBACK_TARGET_TYPES
from music_assistant.models.plugin import PluginProvider

from .constants import (
    CONF_ACTION_ADD,
    CONF_ACTION_REMOVE,
    CONF_ACTION_TEST,
    CONF_NAME,
    CONF_WEBHOOKS,
    EMBED_CACHE_SIZE,
    EMBED_IMAGE_SIZE,
    SEEK_THRESHOLD,
    WebhookEvent,
)
from .delivery import DeliveryError
from .payloads import envelope, local_image, track_payload
from .webhook import Webhook, config_key, webhook_entries

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.event import MassEvent
    from music_assistant_models.favorite_update import FavoriteUpdate
    from music_assistant_models.media_items import MediaItemImage
    from music_assistant_models.playback_progress_report import MediaItemPlaybackProgressReport
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant.models.player import Player

# volume changes arrive many times a second while a slider moves; send the level it settles on
VOLUME_DEBOUNCE = 0.75


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return WebhookEventsProvider(mass, manifest, config, set())


@dataclass
class _QueueSnapshot:
    """What the plugin last saw of a queue, to tell what changed."""

    track_key: tuple[str, str | None] | None
    state: PlaybackState
    position: float
    position_updated: float
    speed: float
    ended: bool
    # when ``position`` held: the server does not update it on a resume, so while playing it
    # is the later of its own time and the moment playback (re)started
    anchor: float


@dataclass
class _PlayerSnapshot:
    """What the plugin last saw of a player."""

    volume: int | None
    muted: bool | None
    powered: bool | None


class WebhookEventsProvider(PluginProvider):
    """Send Music Assistant events to webhooks."""

    _webhooks: dict[str, Webhook]
    _unsubscribe: list[Callable[[], None]]
    _queues: dict[str, _QueueSnapshot]
    _players: dict[str, _PlayerSnapshot]
    _volume_timers: dict[str, asyncio.TimerHandle]
    _users: dict[str, dict[str, Any] | None]
    _embedded: dict[tuple[str, str], str | None]

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of every webhook, then the button to add one."""
        users = [
            ConfigValueOption(user.user_id, title=user.display_name or user.username)
            for user in await self.mass.webserver.auth.list_users()
            if user.enabled
        ]
        players = [
            ConfigValueOption(player.player_id, title=player.name)
            for player in sorted(
                self.mass.players.iter_players(return_unavailable=True),
                key=lambda player: player.name.lower(),
            )
            if player.type in PLAYBACK_TARGET_TYPES
        ]
        # by domain, so a source that is added again later still matches
        sources = [
            ConfigValueOption(domain, title=title)
            for domain, title in sorted(
                {
                    provider.domain: provider.manifest.name
                    for provider in self.mass.get_providers(ProviderType.MUSIC)
                }.items(),
                key=lambda source: source[1].lower(),
            )
        ]
        # no entry gets a value here: after an action the options page keeps what the user
        # typed but did not save yet in every entry that comes without one
        entries: list[ConfigEntry] = []
        for number, webhook_id in enumerate(self._webhook_ids, 1):
            name = self.config.get_value(config_key(webhook_id, CONF_NAME))
            entries += webhook_entries(webhook_id, str(name or number), users, players, sources)
        # in a section of its own: the options page shows entries without one above all sections
        entries.append(
            ConfigEntry(
                key=CONF_ACTION_ADD,
                type=ConfigEntryType.ACTION,
                action=CONF_ACTION_ADD,
                required=False,
                category="more_webhooks",
            )
        )
        return tuple(entries)

    async def handle_async_init(self) -> None:
        """Create the webhooks."""
        self._unsubscribe = []
        self._queues = {}
        self._players = {}
        self._volume_timers = {}
        self._users = {}
        self._embedded = {}
        self._webhooks = {}
        for webhook_id in self._webhook_ids:
            if webhook := self._load_webhook(webhook_id):
                self._webhooks[webhook_id] = webhook

    async def loaded_in_mass(self) -> None:
        """Start sending and listen to the events the webhooks want."""
        await super().loaded_in_mass()
        if not self._webhooks:
            return
        for webhook in self._webhooks.values():
            webhook.sender.start()
        events = {event for webhook in self._webhooks.values() for event in webhook.events}
        # take the current state as the starting point, so a restart sends no events
        for queue in self.mass.player_queues:
            self._queues[queue.queue_id] = self._snapshot_queue(queue)
        queue_events = {
            WebhookEvent.TRACK_CHANGED,
            WebhookEvent.PLAYBACK_STATE,
            WebhookEvent.SEEK,
            WebhookEvent.QUEUE_ENDED,
        }
        if events & queue_events:
            self._unsubscribe.append(
                self.mass.subscribe(
                    self._on_queue_event, (EventType.QUEUE_UPDATED, EventType.QUEUE_TIME_UPDATED)
                )
            )
        if WebhookEvent.TRACK_PLAYED in events:
            self._unsubscribe.append(
                self.mass.subscribe(self._on_media_item_played, EventType.MEDIA_ITEM_PLAYED)
            )
        if events & {WebhookEvent.VOLUME_CHANGED, WebhookEvent.POWER_CHANGED}:
            for player in self.mass.players.iter_players(return_unavailable=True):
                self._players[player.player_id] = self._snapshot_player(player)
            self._unsubscribe.append(
                self.mass.subscribe(self._on_player_updated, EventType.PLAYER_UPDATED)
            )
        if WebhookEvent.FAVORITE_UPDATED in events:
            self._unsubscribe.append(
                self.mass.subscribe(self._on_favorite_updated, EventType.FAVORITE_UPDATED)
            )
        if WebhookEvent.ARTIST_ADDED in events:
            self._unsubscribe.append(
                self.mass.subscribe(self._on_media_item_added, EventType.MEDIA_ITEM_ADDED)
            )

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002
        """Stop listening and sending."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        for timer in self._volume_timers.values():
            timer.cancel()
        self._volume_timers.clear()
        await asyncio.gather(*(webhook.sender.stop() for webhook in self._webhooks.values()))
        await super().unload(is_removed)

    async def handle_config_action(
        self, action: str
    ) -> tuple[ConfigEntry, ...] | ConfigActionResult | None:
        """
        Add, test or remove a webhook when the user presses the button for it.

        :param action: The action id of the pressed button.
        """
        if action == CONF_ACTION_ADD:
            self._store_webhook_ids([*self._webhook_ids, uuid.uuid4().hex[:8]])
            return await self.get_config_entries()
        for webhook_id in self._webhook_ids:
            if action == config_key(webhook_id, CONF_ACTION_TEST):
                return await self._send_test(webhook_id)
            if action == config_key(webhook_id, CONF_ACTION_REMOVE):
                await self._remove_webhook(webhook_id)
                return await self.get_config_entries()
        raise ActionUnavailable(f"Unknown action: {action}")

    # the webhooks

    @property
    def _webhook_ids(self) -> list[str]:
        stored = self.mass.config.get_raw_provider_config_value(self.instance_id, CONF_WEBHOOKS)
        return cast("list[str]", stored or [])

    def _store_webhook_ids(self, webhook_ids: list[str]) -> None:
        self._update_config_value(CONF_WEBHOOKS, webhook_ids, immediate=True)

    def _load_webhook(self, webhook_id: str) -> Webhook | None:
        """Return a webhook with its saved options, or None while it has no url."""
        return Webhook.from_config(webhook_id, self.config, self.mass.http_session, self.logger)

    async def _remove_webhook(self, webhook_id: str) -> None:
        """Stop a webhook and forget it, its secrets included."""
        self._store_webhook_ids([known for known in self._webhook_ids if known != webhook_id])
        if webhook := self._webhooks.pop(webhook_id, None):
            await webhook.sender.stop()
        for entry in webhook_entries(webhook_id, "", [], [], []):
            self.config.values.pop(entry.key, None)
            self.mass.config.remove(f"{CONF_PROVIDERS}/{self.instance_id}/values/{entry.key}")

    async def _send_test(self, webhook_id: str) -> ConfigActionResult:
        """Send a test event to a webhook, with the options as they are saved now."""
        webhook = self._load_webhook(webhook_id)
        if webhook is None:
            raise MusicAssistantError(
                "Enter the URL of this webhook and save before sending a test event",
                translation_key="webhook_without_url",
            )
        payload = self._payload(
            webhook, WebhookEvent.TEST, data={"message": "Test event from Music Assistant"}
        )
        try:
            status = await webhook.sender.send(payload)
        except DeliveryError as err:
            raise MusicAssistantError(f"The webhook did not accept the test event: {err}") from err
        return ConfigActionResult(
            message=f"The webhook answered with HTTP {status}",
            translation_key="test_sent",
            translation_args=[str(status)],
        )

    # building and sending payloads

    def _payload(  # noqa: PLR0913
        self,
        webhook: Webhook,
        event: WebhookEvent,
        *,
        player_id: str | None = None,
        user: dict[str, Any] | None = None,
        track: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        player = None
        if player_id is not None:
            found = self.mass.players.get_player(player_id)
            player = {"id": player_id, "name": found.name if found else player_id}
        return envelope(
            event.value,
            server_id=self.mass.server_id,
            agent=webhook.name or self.name,
            player=player,
            user=user,
            track=track,
            data=data,
        )

    async def _user(self, user_id: str | None) -> dict[str, Any] | None:
        """Return the public face of a user, looked up once."""
        if user_id is None:
            return None
        if user_id not in self._users:
            found = await self.mass.webserver.auth.get_user(user_id, include_disabled=True)
            self._users[user_id] = (
                {
                    "id": found.user_id,
                    "username": found.username,
                    "display_name": found.display_name or found.username,
                }
                if found
                else {"id": user_id, "username": None, "display_name": None}
            )
        return self._users[user_id]

    async def _image_data(self, image: MediaItemImage) -> str | None:
        """Return a small copy of an image as a data url, made once per image."""
        key = (image.provider, image.path)
        if key not in self._embedded:
            try:
                data = await self.mass.metadata.get_thumbnail(
                    image.path, image.provider, size=EMBED_IMAGE_SIZE, base64=True
                )
            except MediaNotFoundError as err:
                self.logger.debug("Could not embed artwork %s: %s", image.path, err)
                data = None
            if len(self._embedded) >= EMBED_CACHE_SIZE:
                self._embedded.pop(next(iter(self._embedded)))
            self._embedded[key] = data if isinstance(data, str) else None
        return self._embedded[key]

    async def _send(  # noqa: PLR0913
        self,
        event: WebhookEvent,
        *,
        player_id: str | None = None,
        user_id: str | None = None,
        track: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        image: MediaItemImage | None = None,
        sources: set[str] | None = None,
    ) -> None:
        """Queue an event for every webhook that wants it."""
        webhooks = [
            webhook
            for webhook in self._webhooks.values()
            if webhook.wants(event, player_id, user_id, sources)
        ]
        if not webhooks:
            return
        user = await self._user(user_id)
        image_data = None
        if image is not None and any(hook.include_image and hook.embed_image for hook in webhooks):
            image_data = await self._image_data(image)
        for webhook in webhooks:
            webhook_track = track
            if track is not None and not webhook.include_image:
                webhook_track = {**track, "image_url": None}
            elif track is not None and webhook.embed_image:
                webhook_track = {**track, "image_data": image_data}
            webhook.sender.enqueue(
                self._payload(
                    webhook,
                    event,
                    player_id=player_id,
                    user=user,
                    track=webhook_track,
                    data=data,
                )
            )

    # queue events: track changes, playback state, seeks and the end of a queue

    @staticmethod
    def _snapshot_queue(queue: PlayerQueue, before: _QueueSnapshot | None = None) -> _QueueSnapshot:
        item = queue.current_item
        track_key = None
        if item is not None:
            stream = item.streamdetails.stream_metadata if item.streamdetails else None
            track_key = (item.queue_item_id, stream.title if stream else None)
        updated = queue.elapsed_time_last_updated
        anchor = updated
        if before is not None:
            if updated == before.position_updated:
                # no new position from the player
                anchor = before.anchor
            if queue.state == PlaybackState.PLAYING and before.state != PlaybackState.PLAYING:
                # resumed now: the position can still be the one from before the pause
                anchor = max(anchor, time.time())
        return _QueueSnapshot(
            track_key=track_key,
            state=queue.state,
            position=queue.elapsed_time,
            position_updated=updated,
            speed=queue.playback_speed or 1.0,
            ended=queue.ended,
            anchor=anchor,
        )

    async def _on_queue_event(self, event: MassEvent) -> None:
        queue_id = event.object_id
        if queue_id is None:
            return
        queue = event.data if isinstance(event.data, PlayerQueue) else None
        if queue is None:
            queue = self.mass.player_queues.get(queue_id)
        if queue is None:
            return
        before = self._queues.get(queue_id)
        now = self._snapshot_queue(queue, before)
        self._queues[queue_id] = now
        item = queue.current_item
        user_id = item.userid if item else None
        track = track_payload(self.mass, queue, item, anchor=now.anchor) if item else None
        image = local_image(item) if item else None

        if now.track_key != (before.track_key if before else None) and item is not None:
            # a queue seen for the first time only counts once it plays
            if before is not None or now.state == PlaybackState.PLAYING:
                await self._send(
                    WebhookEvent.TRACK_CHANGED,
                    player_id=queue_id,
                    user_id=user_id,
                    track=track,
                    image=image,
                )
        elif before is not None and self._is_seek(before, now):
            await self._send(
                WebhookEvent.SEEK,
                player_id=queue_id,
                user_id=user_id,
                track=track,
                image=image,
                data={"from": round(self._expected_position(before, now), 2), "to": now.position},
            )

        if before is not None and now.state != before.state:
            await self._send(
                WebhookEvent.PLAYBACK_STATE,
                player_id=queue_id,
                user_id=user_id,
                track=track,
                image=image,
                data={"previous": before.state.value, "state": now.state.value},
            )
        if now.ended and not (before and before.ended):
            await self._send(WebhookEvent.QUEUE_ENDED, player_id=queue_id, user_id=user_id)

    @staticmethod
    def _expected_position(before: _QueueSnapshot, now: _QueueSnapshot) -> float:
        """Return where playback would be now without a seek."""
        if before.state != PlaybackState.PLAYING:
            return before.position
        return before.position + (now.anchor - before.anchor) * before.speed

    def _is_seek(self, before: _QueueSnapshot, now: _QueueSnapshot) -> bool:
        if now.track_key != before.track_key or now.state == PlaybackState.IDLE:
            return False
        return abs(now.position - self._expected_position(before, now)) > SEEK_THRESHOLD

    # played reports, player changes, favorites and the library

    async def _on_media_item_played(self, event: MassEvent) -> None:
        report = cast("MediaItemPlaybackProgressReport", event.data)
        await self._send(
            WebhookEvent.TRACK_PLAYED,
            player_id=report.player_id,
            user_id=report.userid,
            data=report.to_dict(),
        )

    @staticmethod
    def _snapshot_player(player: Player) -> _PlayerSnapshot:
        return _PlayerSnapshot(
            volume=player.volume_level, muted=player.volume_muted, powered=player.powered
        )

    def _queue_user(self, player_id: str) -> str | None:
        """Return the user who started what a player plays."""
        queue = self.mass.player_queues.get(player_id)
        item = queue.current_item if queue else None
        return item.userid if item else None

    async def _on_player_updated(self, event: MassEvent) -> None:
        player_id = event.object_id
        player = cast("Player | None", event.data)
        if player_id is None or player is None:
            return
        before = self._players.get(player_id)
        now = self._snapshot_player(player)
        self._players[player_id] = now
        if before is None:
            return
        if now.powered != before.powered and now.powered is not None:
            await self._send(
                WebhookEvent.POWER_CHANGED,
                player_id=player_id,
                user_id=self._queue_user(player_id),
                data={"powered": now.powered},
            )
        if (now.volume, now.muted) != (before.volume, before.muted):
            if timer := self._volume_timers.pop(player_id, None):
                timer.cancel()
            self._volume_timers[player_id] = self.mass.loop.call_later(
                VOLUME_DEBOUNCE, self._send_volume, player_id
            )

    def _send_volume(self, player_id: str) -> None:
        self._volume_timers.pop(player_id, None)
        snapshot = self._players.get(player_id)
        if snapshot is None:
            return
        self.mass.create_task(
            self._send(
                WebhookEvent.VOLUME_CHANGED,
                player_id=player_id,
                user_id=self._queue_user(player_id),
                data={"volume": snapshot.volume, "muted": snapshot.muted},
            )
        )

    async def _on_favorite_updated(self, event: MassEvent) -> None:
        update = cast("FavoriteUpdate", event.data)
        await self._send(
            WebhookEvent.FAVORITE_UPDATED,
            user_id=update.user_id,
            data={
                "uri": update.uri,
                "media_type": update.media_type.value,
                "favorite": update.favorite,
            },
        )

    async def _on_media_item_added(self, event: MassEvent) -> None:
        artist = event.data
        if not isinstance(artist, Artist):
            return
        # the server also stores artists nobody added, such as those of an added album
        added = [mapping for mapping in artist.provider_mappings if mapping.in_library]
        if not added:
            return
        await self._send(
            WebhookEvent.ARTIST_ADDED,
            sources={mapping.provider_domain for mapping in added},
            data={
                "uri": artist.uri,
                "name": artist.name,
                "mbid": artist.mbid,
                "sources": [
                    {"provider": mapping.provider_domain, "item_id": mapping.item_id}
                    for mapping in sorted(added, key=lambda m: (m.provider_domain, m.item_id))
                ],
            },
        )
