"""Deliver payloads to one webhook in order, with signing and retries."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import uuid
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError, ClientTimeout

from .constants import (
    HEADER_DELIVERY,
    HEADER_EVENT,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    MAX_PENDING,
)

if TYPE_CHECKING:
    from aiohttp import ClientSession


class DeliveryError(Exception):
    """A payload could not be delivered."""


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """
    Return the signature of a request body.

    The receiver computes HMAC-SHA256 over ``<timestamp>.<body>`` with the shared secret and
    compares it with the ``X-MA-Signature`` header, which is ``sha256=<hex digest>``.

    :param secret: The shared secret.
    :param timestamp: The value of the ``X-MA-Timestamp`` header.
    :param body: The raw request body.
    """
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"sha256={digest.hexdigest()}"


class WebhookSender:
    """Send payloads to one url, one at a time and in the order they were queued."""

    def __init__(  # noqa: PLR0913
        self,
        session: ClientSession,
        logger: logging.Logger,
        url: str,
        *,
        secret: str | None = None,
        auth_header: str | None = None,
        timeout: float = 5,
        retries: int = 2,
    ) -> None:
        """
        Initialize the sender.

        :param session: The shared HTTP session of the server.
        :param logger: The logger of the provider.
        :param url: The url the payloads are posted to.
        :param secret: The secret to sign the payloads with, if any.
        :param auth_header: The value of the Authorization header, if any.
        :param timeout: Seconds to wait for the receiver.
        :param retries: How often a failed delivery is tried again.
        """
        self._session = session
        self._logger = logger
        self._url = url
        self._secret = secret
        self._auth_header = auth_header
        self._timeout = ClientTimeout(total=timeout)
        self._retries = retries
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(MAX_PENDING)
        self._worker: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start sending what is queued."""
        if self._worker is None:
            self._worker = asyncio.create_task(self._run(), name=f"webhook {self._url}")

    async def stop(self) -> None:
        """Stop sending; what is still queued is dropped."""
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    def enqueue(self, payload: dict[str, Any]) -> None:
        """
        Queue a payload; drop the oldest one when the queue is full.

        :param payload: The JSON payload.
        """
        if self._queue.full():
            dropped = self._queue.get_nowait()
            self._logger.warning("Receiver is behind, dropped a %s event", dropped["event"])
        self._queue.put_nowait(payload)

    async def send(self, payload: dict[str, Any]) -> int:
        """
        Send one payload now, with retries, and return the HTTP status of the receiver.

        :param payload: The JSON payload.
        :raises DeliveryError: When every attempt failed.
        """
        body = json.dumps(payload, separators=(",", ":"), default=str).encode()
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "MusicAssistant-Webhooks/1",
            HEADER_EVENT: payload["event"],
            HEADER_DELIVERY: payload["id"],
            HEADER_TIMESTAMP: str(payload["timestamp"]),
        }
        if self._secret:
            headers[HEADER_SIGNATURE] = sign(self._secret, headers[HEADER_TIMESTAMP], body)
        if self._auth_header:
            headers["Authorization"] = self._auth_header
        last_error = "unknown error"
        for attempt in range(self._retries + 1):
            if attempt:
                await asyncio.sleep(min(2**attempt, 30))
            try:
                async with self._session.post(
                    self._url, data=body, headers=headers, timeout=self._timeout
                ) as resp:
                    if resp.status < 300:
                        return resp.status
                    last_error = f"HTTP {resp.status}"
                    # the receiver refused the request; sending it again changes nothing
                    if 400 <= resp.status < 500 and resp.status not in (408, 429):
                        break
            except (ClientError, TimeoutError) as err:
                last_error = str(err) or type(err).__name__
        raise DeliveryError(last_error)

    async def _run(self) -> None:
        """Send queued payloads until stopped."""
        while True:
            payload = await self._queue.get()
            try:
                await self.send(payload)
            except DeliveryError as err:
                self._logger.warning(
                    "Could not deliver %s event to %s: %s", payload["event"], self._url, err
                )
            except Exception:
                self._logger.exception("Unexpected error delivering a webhook")


def new_delivery_id() -> str:
    """Return a unique id for a delivery, so a receiver can ignore one it already handled."""
    return uuid.uuid4().hex
