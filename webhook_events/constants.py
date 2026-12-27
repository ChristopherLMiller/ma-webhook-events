"""Constants of the webhook events plugin."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

# the ids of the webhooks; kept among the stored values without a config entry of its own
CONF_WEBHOOKS: Final = "webhooks"
CONF_ACTION_ADD: Final = "add_webhook"

# the options of one webhook, stored under webhook_<id>_<option>
CONF_NAME: Final = "webhook_name"
CONF_URL: Final = "webhook_url"
CONF_SECRET: Final = "signing_secret"  # noqa: S105 - config key
CONF_AUTH_HEADER: Final = "authorization_header"
CONF_EVENTS: Final = "events"
CONF_USERS: Final = "only_users"
CONF_PLAYERS: Final = "only_players"
CONF_SOURCES: Final = "only_sources"
CONF_INCLUDE_IMAGE: Final = "include_image"
CONF_EMBED_IMAGE: Final = "embed_image"
CONF_SKIP_ANONYMOUS: Final = "skip_anonymous"
CONF_TIMEOUT: Final = "timeout"
CONF_RETRIES: Final = "retries"
CONF_ACTION_TEST: Final = "send_test"
CONF_ACTION_REMOVE: Final = "remove_webhook"

# headers sent with every request
HEADER_EVENT: Final = "X-MA-Event"
HEADER_DELIVERY: Final = "X-MA-Delivery"
HEADER_TIMESTAMP: Final = "X-MA-Timestamp"
HEADER_SIGNATURE: Final = "X-MA-Signature"

PAYLOAD_VERSION: Final = 1
# a jump of the position larger than this (seconds) beyond what time explains is a seek
SEEK_THRESHOLD: Final = 3.0
# deliveries waiting per webhook; the oldest is dropped when a receiver is down for long
MAX_PENDING: Final = 200
# the size (pixels) of artwork embedded in a payload, and how many embedded images are kept
EMBED_IMAGE_SIZE: Final = 300
EMBED_CACHE_SIZE: Final = 20


class WebhookEvent(StrEnum):
    """The events a webhook can receive."""

    TRACK_CHANGED = "track_changed"
    PLAYBACK_STATE = "playback_state_changed"
    SEEK = "seek"
    QUEUE_ENDED = "queue_ended"
    TRACK_PLAYED = "track_played"
    VOLUME_CHANGED = "volume_changed"
    POWER_CHANGED = "power_changed"
    FAVORITE_UPDATED = "favorite_updated"
    ARTIST_ADDED = "artist_added"
    TEST = "test"


DEFAULT_EVENTS: Final = [
    WebhookEvent.TRACK_CHANGED.value,
    WebhookEvent.PLAYBACK_STATE.value,
    WebhookEvent.SEEK.value,
]
SELECTABLE_EVENTS: Final = [event for event in WebhookEvent if event != WebhookEvent.TEST]
