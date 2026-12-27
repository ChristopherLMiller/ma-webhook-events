"""One webhook of the plugin: its options, what it wants to receive and its sender."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType

from .constants import (
    CONF_ACTION_REMOVE,
    CONF_ACTION_TEST,
    CONF_AUTH_HEADER,
    CONF_EMBED_IMAGE,
    CONF_EVENTS,
    CONF_INCLUDE_IMAGE,
    CONF_NAME,
    CONF_PLAYERS,
    CONF_RETRIES,
    CONF_SECRET,
    CONF_SKIP_ANONYMOUS,
    CONF_SOURCES,
    CONF_TIMEOUT,
    CONF_URL,
    CONF_USERS,
    DEFAULT_EVENTS,
    SELECTABLE_EVENTS,
    WebhookEvent,
)
from .delivery import WebhookSender

if TYPE_CHECKING:
    import logging

    from aiohttp import ClientSession
    from music_assistant_models.config_entries import ProviderConfig


def config_key(webhook_id: str, option: str) -> str:
    """
    Return the config key of an option of one webhook.

    :param webhook_id: The id of the webhook.
    :param option: The option, one of the CONF_ constants.
    """
    return f"webhook_{webhook_id}_{option}"


def is_valid_url(value: object) -> bool:
    """
    Return whether a value is an http(s) url with a host.

    :param value: The value the user entered.
    """
    if not isinstance(value, str):
        return False
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def webhook_entries(
    webhook_id: str,
    title: str,
    users: list[ConfigValueOption],
    players: list[ConfigValueOption],
    sources: list[ConfigValueOption],
) -> list[ConfigEntry]:
    """
    Return the options of one webhook, shown as a section of its own.

    :param webhook_id: The id of the webhook.
    :param title: What the heading of the section calls the webhook.
    :param users: The users to choose from.
    :param players: The players to choose from.
    :param sources: The music sources to choose from.
    """

    def entry(option: str, entry_type: ConfigEntryType, **kwargs: Any) -> ConfigEntry:
        key = config_key(webhook_id, option)
        return ConfigEntry(
            key=key,
            type=entry_type,
            required=False,
            action=key if entry_type == ConfigEntryType.ACTION else None,
            translation_key=option,
            category=f"webhook_{webhook_id}",
            category_translation_key="webhook",
            category_translation_params=[title],
            **kwargs,
        )

    return [
        entry(CONF_NAME, ConfigEntryType.STRING),
        # not required: a webhook without a url sends nothing, and must not block saving the rest
        entry(
            CONF_URL,
            ConfigEntryType.STRING,
            validate=lambda value: value == "" or is_valid_url(value),
        ),
        entry(CONF_SECRET, ConfigEntryType.SECURE_STRING),
        entry(CONF_AUTH_HEADER, ConfigEntryType.SECURE_STRING),
        entry(
            CONF_EVENTS,
            ConfigEntryType.STRING,
            multi_value=True,
            default_value=list(DEFAULT_EVENTS),
            options=[ConfigValueOption(event.value) for event in SELECTABLE_EVENTS],
        ),
        entry(
            CONF_USERS,
            ConfigEntryType.STRING,
            multi_value=True,
            default_value=[],
            options=users,
        ),
        entry(
            CONF_PLAYERS,
            ConfigEntryType.STRING,
            multi_value=True,
            default_value=[],
            options=players,
        ),
        entry(
            CONF_SOURCES,
            ConfigEntryType.STRING,
            multi_value=True,
            default_value=[],
            options=sources,
        ),
        entry(CONF_SKIP_ANONYMOUS, ConfigEntryType.BOOLEAN, default_value=False),
        entry(CONF_INCLUDE_IMAGE, ConfigEntryType.BOOLEAN, default_value=True),
        entry(
            CONF_EMBED_IMAGE,
            ConfigEntryType.BOOLEAN,
            default_value=True,
            depends_on=config_key(webhook_id, CONF_INCLUDE_IMAGE),
        ),
        entry(CONF_TIMEOUT, ConfigEntryType.INTEGER, default_value=5, range=(1, 30), advanced=True),
        entry(CONF_RETRIES, ConfigEntryType.INTEGER, default_value=2, range=(0, 5), advanced=True),
        entry(CONF_ACTION_TEST, ConfigEntryType.ACTION),
        entry(CONF_ACTION_REMOVE, ConfigEntryType.ACTION, destructive=True),
    ]


@dataclass(kw_only=True)
class Webhook:
    """A webhook with the options it was loaded with."""

    name: str | None
    events: set[WebhookEvent]
    users: list[str]
    players: list[str]
    sources: list[str]
    skip_anonymous: bool
    include_image: bool
    embed_image: bool
    sender: WebhookSender

    @classmethod
    def from_config(
        cls,
        webhook_id: str,
        config: ProviderConfig,
        session: ClientSession,
        logger: logging.Logger,
    ) -> Webhook | None:
        """
        Return the webhook as it is configured, or None while it has no url.

        :param webhook_id: The id of the webhook.
        :param config: The config of the provider.
        :param session: The shared HTTP session of the server.
        :param logger: The logger of the provider.
        """

        def value(option: str, default: Any = None) -> Any:
            found = config.get_value(config_key(webhook_id, option))
            return default if found is None else found

        url = cast("str", value(CONF_URL, "")).strip()
        if not url:
            return None
        return cls(
            name=value(CONF_NAME, "").strip() or None,
            events={
                WebhookEvent(event)
                for event in value(CONF_EVENTS, DEFAULT_EVENTS)
                if event in WebhookEvent
            },
            users=value(CONF_USERS, []),
            players=value(CONF_PLAYERS, []),
            sources=value(CONF_SOURCES, []),
            skip_anonymous=value(CONF_SKIP_ANONYMOUS, default=False),
            include_image=value(CONF_INCLUDE_IMAGE, default=True),
            embed_image=value(CONF_EMBED_IMAGE, default=True),
            sender=WebhookSender(
                session,
                logger,
                url,
                secret=value(CONF_SECRET) or None,
                auth_header=value(CONF_AUTH_HEADER) or None,
                timeout=float(value(CONF_TIMEOUT, 5)),
                retries=value(CONF_RETRIES, 2),
            ),
        )

    def wants(
        self,
        event: WebhookEvent,
        player_id: str | None,
        user_id: str | None,
        sources: set[str] | None = None,
    ) -> bool:
        """
        Return whether this webhook receives an event for a player and a user.

        :param event: The event.
        :param player_id: The player the event is about, if any.
        :param user_id: The user the event is about, if any.
        :param sources: The domains of the music sources the event is about, if any.
        """
        if event not in self.events:
            return False
        if self.players and player_id is not None and player_id not in self.players:
            return False
        if self.sources and sources is not None and sources.isdisjoint(self.sources):
            return False
        if event == WebhookEvent.ARTIST_ADDED:
            # the server does not tell who added it; this is no anonymous playback either
            return not self.users
        if user_id is None:
            # without a user filter, anonymous playback (such as from a speaker's own app) counts
            return not self.users and not self.skip_anonymous
        return not self.users or user_id in self.users
