"""Client for the Aniwaffle API: the workspace's voices and models, and text in, PCM out."""

import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import json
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
MAX_ERROR_BYTES = 8192
MAX_DETAIL_CHARS = 300


class AniwaffleError(Exception):
    """A failure to show to the user."""

    def __init__(self, message: str, status: int | None = None, code: str = "") -> None:
        """Keep the HTTP status and the API's error code next to the message."""
        super().__init__(message)
        self.status = status
        self.code = code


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
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "X-Aniwaffle-Client": f"home-assistant/{version}",
        }

    async def catalog(self) -> Catalog:
        """Return the voices and models the API key can use."""
        voices, models = await asyncio.gather(self._get("voices"), self._get("models"))
        return Catalog(
            voices=_voice_names(voices, models),
            models={model["id"]: model["name"] for model in models},
        )

    async def speak(self, text: str, voice_id: str, model: str) -> tuple[bytes, int]:
        """Return 16-bit PCM at SAMPLE_RATE and its number of channels."""
        audio, headers = await self._request(
            "POST",
            "tts",
            json={
                "text": text,
                "voice_id": voice_id,
                "model": model,
                "output_format": f"pcm_{SAMPLE_RATE}",
                "realtime": True,
            },
            # The same key on every attempt, so a retry is never charged twice.
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        return audio, int(headers.get("X-Audio-Channels", 1))

    async def _get(self, name: str) -> list[dict[str, Any]]:
        body, _ = await self._request("GET", name)
        try:
            return json.loads(body)[name]
        except (KeyError, TypeError, ValueError) as err:
            raise AniwaffleError(f"Unexpected answer for the list of {name}") from err

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, Mapping[str, str]]:
        """Send one request, and again when the API is busy or the connection broke."""
        attempt = 1
        while True:
            wait: float | None
            try:
                async with self._session.request(
                    method,
                    f"{API_URL}/{path}",
                    json=json,
                    headers={**self._headers, **(headers or {})},
                    timeout=aiohttp.ClientTimeout(total=120, connect=10),
                    allow_redirects=False,
                ) as response:
                    if response.status == 200:
                        return await response.read(), response.headers
                    error, wait = await _read_error(response)
            except (aiohttp.ClientError, TimeoutError) as err:
                error = AniwaffleConnectionError(
                    f"Could not reach Aniwaffle ({type(err).__name__})"
                )
                wait = 0.0
            if wait is None or wait > MAX_RETRY_WAIT or attempt == ATTEMPTS:
                raise error
            await _pause(max(wait, 0.5 * attempt))
            attempt += 1


async def async_create_client(hass: HomeAssistant, api_key: str) -> AniwaffleClient:
    """Return a client for this API key."""
    integration = await async_get_integration(hass, DOMAIN)
    return AniwaffleClient(async_get_clientsession(hass), api_key, str(integration.version))


async def _read_error(
    response: aiohttp.ClientResponse,
) -> tuple[AniwaffleError, float | None]:
    """Return the error, and how long to wait before a retry or None if it cannot help."""
    content = b""
    async for chunk in response.content.iter_chunked(MAX_ERROR_BYTES):
        content += chunk
        if len(content) >= MAX_ERROR_BYTES:
            break
    try:
        body = json.loads(content)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        # Not an answer of the API, for example the page of a gateway.
        error = AniwaffleError(f"Aniwaffle returned HTTP {response.status}", response.status)
        return error, 0.0 if response.status >= 500 else None

    code = str(body.get("code") or "")
    message = str(body.get("detail") or f"Aniwaffle returned HTTP {response.status}")
    message = " ".join(message.split())[:MAX_DETAIL_CHARS]
    if request_id := body.get("request_id"):
        message += f" (request {str(request_id)[:60]})"
    kind = AniwaffleAuthError if response.status == 401 else AniwaffleError
    retry_after = response.headers.get("Retry-After", "")
    wait = float(retry_after) if retry_after.isdigit() else 0.0
    can_retry = body.get("retryable") is True or (
        response.status in (409, 429) and bool(retry_after)
    )
    return kind(message, response.status, code), wait if can_retry else None


def _voice_names(voices: list[dict[str, Any]], models: list[dict[str, Any]]) -> dict[str, str]:
    """Return the names of the voices that work with these models, sorted by name.

    A workspace can also list voices of other providers. The API does not mark them, but
    their formats differ from those of every model in the list.
    """
    formats = [set(model["output_formats"]) for model in models]
    usable = [
        voice
        for voice in voices
        if any(wanted <= set(voice["output_formats"]) for wanted in formats)
    ]
    count = Counter(voice["name"] for voice in usable)
    names = {
        voice["id"]: voice["name"]
        if count[voice["name"]] == 1
        else f"{voice['name']} ({voice['id'][-8:]})"
        for voice in usable
    }
    return dict(sorted(names.items(), key=lambda item: item[1].casefold()))
