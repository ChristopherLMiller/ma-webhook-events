"""Build the JSON payloads the webhooks receive."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import PlaybackState

from .constants import PAYLOAD_VERSION
from .delivery import new_delivery_id

if TYPE_CHECKING:
    from music_assistant_models.media_items import MediaItemImage
    from music_assistant_models.player_queue import PlayerQueue
    from music_assistant_models.queue_item import QueueItem

    from music_assistant.mass import MusicAssistant


def envelope(  # noqa: PLR0913
    event: str,
    *,
    server_id: str,
    agent: str,
    player: dict[str, Any] | None = None,
    user: dict[str, Any] | None = None,
    track: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Return the payload of one event.

    :param event: The name of the event.
    :param server_id: The id of the Music Assistant server.
    :param agent: The name of the agent (the provider instance) that sends it.
    :param player: The player the event is about, if any.
    :param user: The user the event is about, if any.
    :param track: What the player is playing, if relevant.
    :param data: Data specific to the event.
    """
    return {
        "version": PAYLOAD_VERSION,
        "id": new_delivery_id(),
        "event": event,
        "timestamp": round(time.time(), 3),
        "server_id": server_id,
        "agent": agent,
        "player": player,
        "user": user,
        "track": track,
        "data": data or {},
    }


def track_payload(
    mass: MusicAssistant,
    queue: PlayerQueue,
    item: QueueItem,
    *,
    anchor: float,
    include_image: bool,
) -> dict[str, Any]:
    """
    Return what a queue is playing, with timestamps a receiver can show progress from.

    ``position`` is the position at the time of the event. ``started_at`` and ``ends_at`` are
    unix timestamps derived from it, which is what a Discord rich presence needs; they are only
    valid while ``state`` is ``playing``.

    :param mass: The server.
    :param queue: The queue that plays the item.
    :param item: The item of the queue.
    :param anchor: The unix time at which the queue's ``elapsed_time`` held.
    :param include_image: Include the url of the artwork.
    """
    media = item.media_item
    album = getattr(media, "album", None)
    artists = [artist.name for artist in getattr(media, "artists", None) or []]
    stream = item.streamdetails.stream_metadata if item.streamdetails else None
    # the server can replace the item's length with the length of audio a stream delivered,
    # such as a 30 s preview, so the longer of it and the catalog's length wins
    lengths = [length for length in (getattr(media, "duration", None), item.duration) if length]
    duration = max(lengths) if lengths else (stream.duration if stream else None)
    speed = queue.playback_speed or 1.0
    now = time.time()
    position = queue.elapsed_time
    if queue.state == PlaybackState.PLAYING:
        position += max(now - anchor, 0) * speed
    started_at = now - position / speed
    image_url: str | None = None
    if include_image:
        if stream and stream.image_url:
            image_url = stream.image_url
        elif item.image:
            # prefer_proxy=False gives the provider's own url where one exists, which a
            # receiver outside the network (such as Discord) can fetch
            image_url = mass.metadata.get_image_url(item.image, prefer_proxy=False)
    payload: dict[str, Any] = {
        "queue_item_id": item.queue_item_id,
        "uri": item.uri,
        "media_type": item.media_type.value,
        "name": media.name if media else item.name,
        "version": getattr(media, "version", None) or None,
        "artist": getattr(media, "artist_str", None) or (artists[0] if artists else None),
        "artists": artists,
        "album": album.name if album else None,
        "provider": media.provider if media else None,
        "duration": duration,
        "image_url": image_url,
        "image_data": None,
        "state": queue.state.value,
        "position": round(position, 2),
        "started_at": round(started_at, 3),
        "ends_at": round(started_at + duration, 3) if duration else None,
        "added_by_autoplay": item.added_by_autoplay,
    }
    if stream:
        # a radio station or another live stream: what it plays right now
        payload["stream"] = {
            "title": stream.title,
            "artist": stream.artist,
            "album": stream.album,
            "station": payload["name"],
        }
        payload["name"] = stream.title
        payload["artist"] = stream.artist or payload["artist"]
        payload["album"] = stream.album or payload["album"]
    return payload


def local_image(item: QueueItem) -> MediaItemImage | None:
    """
    Return the artwork of a queue item when only this server can serve it, such as a local file's.

    Its url points at the server, which a receiver outside the network cannot fetch.

    :param item: The item of the queue.
    """
    stream = item.streamdetails.stream_metadata if item.streamdetails else None
    if stream and stream.image_url:
        return None
    if item.image is None or item.image.remotely_accessible:
        return None
    return item.image
