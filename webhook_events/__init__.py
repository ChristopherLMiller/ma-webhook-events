"""
Webhook events plugin for Music Assistant.

Each instance of this plugin is one agent: it posts the playback events chosen in its options,
for the users and players chosen there, as JSON to one webhook url. Other apps act on them,
such as a Discord rich presence that shows the track a user plays.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from music_assistant_models.config_entries import (
    ConfigActionResult,
    ConfigEntry,
    ConfigValueOption,
)
from music_assistant_models.enums import ConfigEntryType, EventType, PlaybackState
from music_assistant_models.errors import (
    ActionUnavailable,
    MediaNotFoundError,
    MusicAssistantError,
)
from music_assistant_models.player_queue import PlayerQueue

from music_assistant.helpers.config_entries import PLAYBACK_TARGET_TYPES
from music_assistant.models.plugin import PluginProvider

from .constants import (
    CONF_ACTION_TEST,
    CONF_AUTH_HEADER,
    CONF_EMBED_IMAGE,
    CONF_EVENTS,
    CONF_INCLUDE_IMAGE,
    CONF_PLAYERS,
    CONF_RETRIES,
    CONF_SECRET,
    CONF_SKIP_ANONYMOUS,
    CONF_TIMEOUT,
    CONF_URL,
    CONF_USERS,
    DEFAULT_EVENTS,
    EMBED_CACHE_SIZE,
    EMBED_IMAGE_SIZE,
    SEEK_THRESHOLD,
    SELECTABLE_EVENTS,
    WebhookEvent,
)
from .delivery import DeliveryError, WebhookSender
from .payloads import envelope, local_image, track_payload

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
    """Send Music Assistant events to a webhook."""

    _sender: WebhookSender | None = None
    _unsubscribe: list[Callable[[], None]]
    _queues: dict[str, _QueueSnapshot]
    _players: dict[str, _PlayerSnapshot]
    _volume_timers: dict[str, asyncio.TimerHandle]
    _users: dict[str, dict[str, Any] | None]
    _embedded: dict[tuple[str, str], str | None]

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this agent: which events, for which users and players."""
        users = [user for user in await self.mass.webserver.auth.list_users() if user.enabled]
        players = sorted(
            (
                player
                for player in self.mass.players.iter_players(return_unavailable=True)
                if player.type in PLAYBACK_TARGET_TYPES
            ),
            key=lambda player: player.name.lower(),
        )
        return (
            ConfigEntry(
                key=CONF_EVENTS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                required=True,
                default_value=list(DEFAULT_EVENTS),
                options=[ConfigValueOption(event.value) for event in SELECTABLE_EVENTS],
            ),
            ConfigEntry(
                key=CONF_USERS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                required=False,
                default_value=[],
                options=[
                    ConfigValueOption(user.user_id, title=user.display_name or user.username)
                    for user in users
                ],
            ),
            ConfigEntry(
                key=CONF_PLAYERS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                required=False,
                default_value=[],
                options=[
                    ConfigValueOption(player.player_id, title=player.name) for player in players
                ],
            ),
            ConfigEntry(
                key=CONF_SKIP_ANONYMOUS,
                type=ConfigEntryType.BOOLEAN,
                default_value=False,
                required=False,
            ),
            ConfigEntry(
                key=CONF_INCLUDE_IMAGE,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
            ),
            ConfigEntry(
                key=CONF_EMBED_IMAGE,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                depends_on=CONF_INCLUDE_IMAGE,
            ),
            ConfigEntry(
                key=CONF_TIMEOUT,
                type=ConfigEntryType.INTEGER,
                default_value=5,
                range=(1, 30),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_RETRIES,
                type=ConfigEntryType.INTEGER,
                default_value=2,
                range=(0, 5),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_ACTION_TEST,
                type=ConfigEntryType.ACTION,
                action=CONF_ACTION_TEST,
                required=False,
            ),
        )

    async def handle_async_init(self) -> None:
        """Create the sender for the webhook."""
        self._unsubscribe = []
        self._queues = {}
        self._players = {}
        self._volume_timers = {}
        self._users = {}
        self._embedded = {}
        url = self.get_setup_value(CONF_URL)
        if not url:
            self.logger.warning("No webhook url set; reconfigure this plugin to add one")
            return
        self._sender = WebhookSender(
            self.mass.http_session,
            self.logger,
            str(url),
            secret=cast("str | None", self.get_setup_value(CONF_SECRET)) or None,
            auth_header=cast("str | None", self.get_setup_value(CONF_AUTH_HEADER)) or None,
            timeout=float(self.get_config_value(CONF_TIMEOUT, 5, return_type=int)),
            retries=self.get_config_value(CONF_RETRIES, 2, return_type=int),
        )

    async def loaded_in_mass(self) -> None:
        """Start sending and listen to the events this agent sends."""
        await super().loaded_in_mass()
        if self._sender is None:
            return
        self._sender.start()
        events = self._events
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

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002
        """Stop listening and sending."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        for timer in self._volume_timers.values():
            timer.cancel()
        self._volume_timers.clear()
        if self._sender is not None:
            await self._sender.stop()
        await super().unload(is_removed)

    async def handle_config_action(
        self, action: str
    ) -> tuple[ConfigEntry, ...] | ConfigActionResult | None:
        """Send a test event when the user presses the button for it."""
        if action != CONF_ACTION_TEST:
            raise ActionUnavailable(f"Unknown action: {action}")
        if self._sender is None:
            raise MusicAssistantError("No webhook url set; reconfigure this plugin to add one")
        payload = self._payload(
            WebhookEvent.TEST, data={"message": "Test event from Music Assistant"}
        )
        try:
            status = await self._sender.send(payload)
        except DeliveryError as err:
            raise MusicAssistantError(f"The webhook did not accept the test event: {err}") from err
        return ConfigActionResult(
            message=f"The webhook answered with HTTP {status}",
            translation_key="test_sent",
            translation_args=[str(status)],
        )

    # the options this agent was loaded with

    @property
    def _events(self) -> set[WebhookEvent]:
        values = cast("list[str]", self.config.get_value(CONF_EVENTS, DEFAULT_EVENTS) or [])
        return {WebhookEvent(value) for value in values if value in WebhookEvent}

    def _wants(self, event: WebhookEvent, player_id: str | None, user_id: str | None) -> bool:
        """Return whether this agent sends an event for a player and a user."""
        if event not in self._events:
            return False
        players = cast("list[str]", self.config.get_value(CONF_PLAYERS, []) or [])
        if players and player_id is not None and player_id not in players:
            return False
        users = cast("list[str]", self.config.get_value(CONF_USERS, []) or [])
        if user_id is None:
            # without a user filter, anonymous playback (such as from a speaker's own app) counts
            return not users and not self.config.get_value(CONF_SKIP_ANONYMOUS, default=False)
        return not users or user_id in users

    # building and sending payloads

    def _payload(
        self,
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
            agent=self.name,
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
    ) -> None:
        if self._sender is None or not self._wants(event, player_id, user_id):
            return
        if (
            track is not None
            and image is not None
            and self.config.get_value(CONF_INCLUDE_IMAGE, default=True)
            and self.config.get_value(CONF_EMBED_IMAGE, default=True)
        ):
            track = {**track, "image_data": await self._image_data(image)}
        payload = self._payload(
            event, player_id=player_id, user=await self._user(user_id), track=track, data=data
        )
        self._sender.enqueue(payload)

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
        include_image = bool(self.config.get_value(CONF_INCLUDE_IMAGE, default=True))
        track = (
            track_payload(self.mass, queue, item, anchor=now.anchor, include_image=include_image)
            if item
            else None
        )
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

    # played reports, player changes and favorites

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
