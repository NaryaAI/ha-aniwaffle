"""Client for the Aniwaffle API: the workspace's voices and models, and text in, PCM out."""

import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
import time
from typing import Any
import uuid

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.loader import async_get_integration

from .const import DOMAIN

API_URL = "https://aniwaffle.com/v1"
SAMPLE_RATE = 48000

ATTEMPTS = 3
_pause = asyncio.sleep
MAX_RETRY_WAIT = 10.0
# Seconds for one attempt, and for all attempts with the pauses between them.
LIST_SECONDS = (20, 30)
SPEECH_SECONDS = (60, 120)

# The API keeps the result of a request, and its idempotency key, for 24 hours.
KEY_SECONDS = 23 * 60 * 60
MAX_KEYS = 100

MAX_ERROR_BYTES = 64 * 1024
MAX_LIST_BYTES = 4 * 1024 * 1024
# 500 Japanese characters are about two and a half minutes. Stereo takes 11.5 MB a minute.
MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_DETAIL_CHARS = 300

_AUDIO_FORMAT = f"pcm_{SAMPLE_RATE}"
# A voice with both formats is one of Aniwaffle. A workspace can also list voices of other
# suppliers, which these models cannot speak.
_WAFFLE_FORMATS = {"pcm_24000", _AUDIO_FORMAT}
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


class AniwaffleError(Exception):
    """A failure to show to the user."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        code: str = "",
        *,
        is_open: bool | None = None,
    ) -> None:
        """Keep the HTTP status and the API's error code next to the message.

        `is_open` is True if the request may have been accepted, False if its idempotency key is
        of no more use, and None if this answer says nothing about earlier attempts.
        """
        super().__init__(message)
        self.status = status
        self.code = code
        self.is_open = is_open


class AniwaffleAuthError(AniwaffleError):
    """The API key was refused."""


class AniwaffleConnectionError(AniwaffleError):
    """Aniwaffle could not be reached."""


@dataclass(frozen=True)
class Catalog:
    """The names of the voices and models of a workspace, by ID."""

    voices: dict[str, str]
    models: dict[str, str]


class AniwaffleClient:
    """The API calls this integration needs."""

    def __init__(self, session: aiohttp.ClientSession, api_key: str, version: str) -> None:
        """Use a session of Home Assistant, and say which integration is calling."""
        self._session = session
        self._api_key = api_key
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "X-Aniwaffle-Client": f"home-assistant/{version}",
        }
        # Idempotency keys of speech whose outcome is unknown, and since when.
        self._open_keys: dict[tuple[str, str, str], tuple[str, float]] = {}

    async def catalog(self) -> Catalog:
        """Return the voices and models the API key can use."""
        voices = await self._list("voices", _WAFFLE_FORMATS)
        models = await self._list("models", {_AUDIO_FORMAT})
        return Catalog(_unique_names(voices), dict(models))

    async def speak(self, text: str, voice_id: str, model: str) -> tuple[bytes, int]:
        """Return 16-bit PCM at SAMPLE_RATE and its number of channels."""
        # The same key on every attempt, and when the user asks again while it is not known what
        # became of the request. The API charges a key once. A request that runs has its key for
        # itself, so the same text in another stream gets another one, and is charged too.
        request = (text, voice_id, model)
        key, since = self._open_keys.pop(request, ("", 0.0))
        was_open = bool(key) and time.monotonic() - since <= KEY_SECONDS
        if not was_open:
            key, since = str(uuid.uuid4()), time.monotonic()
        is_open = True  # Also when the request is cancelled.
        try:
            audio, headers = await self._request(
                "POST",
                "tts",
                MAX_AUDIO_BYTES,
                SPEECH_SECONDS,
                json={
                    "text": text,
                    "voice_id": voice_id,
                    "model": model,
                    "output_format": _AUDIO_FORMAT,
                    "realtime": True,
                },
                headers={"Idempotency-Key": key},
            )
            is_open = False
        except AniwaffleError as err:
            is_open = was_open if err.is_open is None else err.is_open
            raise
        finally:
            if is_open:
                self._open_keys[request] = (key, since)
                if len(self._open_keys) > MAX_KEYS:
                    del self._open_keys[next(iter(self._open_keys))]
        media_type, *rest = headers.get("Content-Type", "").lower().replace(" ", "").split(";")
        parameters = dict(item.partition("=")[::2] for item in rest)
        channels = headers.get("X-Audio-Channels", "")
        if (
            media_type != "audio/pcm"
            or headers.get("X-Audio-Format") != _AUDIO_FORMAT
            or channels not in ("1", "2")
            or parameters.get("rate", str(SAMPLE_RATE)) != str(SAMPLE_RATE)
            or parameters.get("channels", channels) != channels
            or not audio
            or len(audio) % (2 * int(channels))
        ):
            raise AniwaffleError("Aniwaffle returned audio that cannot be played")
        return audio, int(channels)

    async def _list(self, name: str, formats: set[str]) -> list[tuple[str, str]]:
        """Return the ID and the name of every entry that has these audio formats."""
        body, _ = await self._request("GET", name, MAX_LIST_BYTES, LIST_SECONDS)
        try:
            entries = json.loads(body)[name]
        except KeyError, TypeError, ValueError, RecursionError:
            entries = None
        if not isinstance(entries, list):
            raise AniwaffleError(f"Aniwaffle returned a list of {name} that cannot be read")
        found = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            if not _ID.fullmatch(entry["id"]):
                continue
            available = entry.get("output_formats")
            if available is None or (
                isinstance(available, list) and all(item in available for item in formats)
            ):
                found.append((entry["id"], self._tidy(entry.get("name")) or entry["id"]))
        return found

    async def _request(
        self,
        method: str,
        path: str,
        max_bytes: int,
        seconds: tuple[float, float],
        *,
        json: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, Mapping[str, str]]:
        """Send one request, and again when the API is busy or the connection broke."""
        # An HTTP library quotes a header it cannot send, and with it the API key.
        if not re.fullmatch(r"[!-~]+", self._api_key):
            raise AniwaffleAuthError("The API key has a character that no API key has")
        attempt_seconds, all_seconds = seconds
        was_open: bool | None = None
        try:
            async with asyncio.timeout(all_seconds):
                attempt = 1
                while True:
                    wait: float | None
                    try:
                        async with self._session.request(
                            method,
                            f"{API_URL}/{path}",
                            json=json,
                            headers={**self._headers, **(headers or {})},
                            timeout=aiohttp.ClientTimeout(total=attempt_seconds, connect=10),
                            allow_redirects=False,
                        ) as response:
                            if response.status == 200:
                                body = await _read(response, max_bytes)
                                if len(body) <= max_bytes:
                                    return body, response.headers
                                error = AniwaffleError("Aniwaffle returned too much data")
                                wait = None
                            else:
                                error, wait = await self._read_error(response)
                    except (aiohttp.ClientError, TimeoutError) as err:
                        error = AniwaffleConnectionError(
                            f"Could not reach Aniwaffle ({type(err).__name__})", is_open=True
                        )
                        wait = 0.0
                    # A refusal does not tell what became of an earlier attempt.
                    if error.is_open is None:
                        error.is_open = was_open
                    was_open = error.is_open
                    if wait is None or wait > MAX_RETRY_WAIT or attempt == ATTEMPTS:
                        raise error
                    await _pause(max(wait, 0.5 * attempt))
                    attempt += 1
        except TimeoutError:
            raise AniwaffleConnectionError(
                f"Aniwaffle did not answer within {all_seconds} seconds", is_open=True
            ) from None

    async def _read_error(
        self, response: aiohttp.ClientResponse
    ) -> tuple[AniwaffleError, float | None]:
        """Return the error, and how long to wait before a retry or None if it cannot help."""
        status = response.status
        if status == 410:
            # Known without the body. A new key could pay a second time.
            text = "The result of this request is gone. The message may already have been charged."
            return AniwaffleError(f"{text} (HTTP 410)", status, is_open=False), None
        try:
            body = json.loads((await _read(response, MAX_ERROR_BYTES))[:MAX_ERROR_BYTES])
        except ValueError, RecursionError:
            body = None
        if not isinstance(body, dict):
            # Not an answer of the API, for example the page of a gateway.
            error = AniwaffleError(f"Aniwaffle returned HTTP {status}", status, is_open=True)
            return error, 0.0 if status >= 500 else None

        code = self._tidy(body.get("code"), r"[a-z0-9_]{1,64}")
        request_id = self._tidy(body.get("request_id"), r"[A-Za-z0-9_-]{1,64}")
        about = f"HTTP {status}" + (f" {code}" if code else "")
        if request_id:
            about += f", request {request_id}"
        detail = self._tidy(body.get("detail")) or "Aniwaffle refused the request"
        kind = AniwaffleAuthError if status == 401 else AniwaffleError
        retry_after = response.headers.get("Retry-After", "")
        wait = float(retry_after) if re.fullmatch(r"[0-9]{1,6}", retry_after) else None
        can_retry = body.get("retryable") is True or (status in (409, 429) and wait is not None)
        is_open = None
        if code == "idempotency_conflict":
            is_open = False
        elif status == 409 and can_retry:  # Still running.
            is_open = True
        error = kind(f"{detail} ({about})", status, code, is_open=is_open)
        return error, (wait or 0.0) if can_retry else None

    def _tidy(self, value: Any, pattern: str | None = None) -> str:
        """Return a text of the API that is safe to show and to log, or "" if it is not."""
        if not isinstance(value, str):
            return ""
        # Before anything is cut, or a part of the key could stay.
        value = value.replace(self._api_key, "[API key]")
        if pattern:
            return value if re.fullmatch(pattern, value) else ""
        value = "".join(char if char.isprintable() else " " for char in value)
        return " ".join(value.split())[:MAX_DETAIL_CHARS]


async def _read(response: aiohttp.ClientResponse, max_bytes: int) -> bytes:
    """Return the body, or one byte more than allowed when it is longer."""
    body = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        body += chunk[: max_bytes + 1 - len(body)]
        if len(body) > max_bytes:
            break
    return bytes(body)


async def async_create_client(hass: HomeAssistant, api_key: str) -> AniwaffleClient:
    """Return a client for this API key."""
    integration = await async_get_integration(hass, DOMAIN)
    return AniwaffleClient(async_get_clientsession(hass), api_key, str(integration.version))


def _unique_names(voices: list[tuple[str, str]]) -> dict[str, str]:
    """Return the names by ID, sorted. Voices with the same name also show a part of the ID."""
    count = Counter(name for _, name in voices)
    names = {id: name if count[name] == 1 else f"{name} ({id[-8:]})" for id, name in voices}
    return dict(sorted(names.items(), key=lambda item: item[1].casefold()))
