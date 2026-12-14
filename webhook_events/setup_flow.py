"""Setup flow of the webhook events plugin: where to send the events, and how to sign them."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from music_assistant.models.setup_flow import SetupFlowError

from .constants import CONF_AUTH_HEADER, CONF_SECRET, CONF_URL

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

_ENTRIES = (
    ConfigEntry(key=CONF_URL, type=ConfigEntryType.STRING, required=True),
    ConfigEntry(key=CONF_SECRET, type=ConfigEntryType.SECURE_STRING, required=False),
    ConfigEntry(
        key=CONF_AUTH_HEADER, type=ConfigEntryType.SECURE_STRING, required=False, advanced=True
    ),
)


def is_valid_url(value: object) -> bool:
    """
    Return whether a value is an http(s) url with a host.

    :param value: The value the user entered.
    """
    if not isinstance(value, str):
        return False
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


async def run_setup(session: SetupSession) -> None:
    """Run the setup flow: ask for the webhook url and create the agent."""
    errors: dict[str, str | SetupFlowError] | None = None
    setup_data = dict(session.context.setup_data)
    while True:
        entries = [
            replace(entry, value=setup_data.get(entry.key, entry.value)) for entry in _ENTRIES
        ]
        submitted = await session.form(entries, step_id="user", errors=errors, last_step=True)
        setup_data.update(submitted)
        if not is_valid_url(setup_data.get(CONF_URL)):
            errors = {CONF_URL: "invalid_url"}
            continue
        setup_data[CONF_URL] = str(setup_data[CONF_URL]).strip()
        try:
            await session.finish(setup_data)
        except SetupFlowError as err:
            errors = {"base": err}
        else:
            return
