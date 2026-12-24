"""The client: limits, retries and answers that cannot be used."""

import asyncio
from collections.abc import AsyncGenerator
import json
from typing import Any

import aiohttp
import pytest

from custom_components.aniwaffle import api
from custom_components.aniwaffle.api import (
    AniwaffleAuthError,
    AniwaffleClient,
    AniwaffleConnectionError,
    AniwaffleError,
)

MONO = {"X-Audio-Channels": "1"}


class Response:
    """An answer of the API, read in parts."""

    def __init__(
        self, status: int, body: bytes, headers: dict[str, str] | None = None, parts: int = 1
    ) -> None:
        """Send the body this many times."""
        self.status = status
        self.headers = headers or {}
        self.content = self
        self.read = 0
        self._body = body
        self._parts = parts

    async def iter_chunked(self, _: int) -> AsyncGenerator[bytes]:
        """Count what is read."""
        for _part in range(self._parts):
            self.read += len(self._body)
            yield self._body

    async def __aenter__(self) -> Response:
        """Return itself."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Do nothing."""


class Session:
    """Gives one answer after the other, and the last one again and again."""

    def __init__(self, *answers: Response | Exception | None) -> None:
        """None is an answer that never comes."""
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Return the next answer."""
        self.calls.append({"method": method, "url": url, **kwargs})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return Never() if answer is None else answer


class Never:
    """An answer that never comes."""

    async def __aenter__(self) -> None:
        """Wait until somebody gives up."""
        await asyncio.Event().wait()

    async def __aexit__(self, *_: object) -> None:
        """Do nothing."""


def client(*answers: Response | Exception | None, key: str = "awp_test") -> AniwaffleClient:
    """Return a client with these answers."""
    return AniwaffleClient(Session(*answers), key, "0.1.0")  # type: ignore[arg-type]


def problem(status: int, **body: object) -> Response:
    """Return an error of the API."""
    return Response(status, json.dumps(body).encode())


async def test_request_cannot_leave_or_last_forever() -> None:
    """The key goes to one host only, and every wait has an end."""
    waffle = client(Response(200, b"\0\0", MONO))
    assert await waffle.speak("Hi", "voice", "model") == (b"\0\0", 1)
    (call,) = waffle._session.calls
    assert call["url"] == "https://aniwaffle.com/v1/tts"
    assert call["allow_redirects"] is False
    assert call["timeout"].total == 60 and call["timeout"].connect == 10


async def test_redirect_is_an_error() -> None:
    """The key is not sent after it."""
    waffle = client(Response(302, b"", {"Location": "https://example.org"}))
    with pytest.raises(AniwaffleError, match="HTTP 302"):
        await waffle.speak("Hi", "voice", "model")
    assert len(waffle._session.calls) == 1


@pytest.mark.parametrize("answers", [[None], [problem(500, retryable=True), None]])
async def test_all_attempts_together_have_a_limit(
    monkeypatch: pytest.MonkeyPatch, answers: list[Response | None]
) -> None:
    """Also when the first attempt was answered."""
    assert api.SPEECH_SECONDS[1] == 120
    monkeypatch.setattr(api, "SPEECH_SECONDS", (60, 0.05))
    with pytest.raises(AniwaffleConnectionError, match=r"within 0.05 seconds"):
        async with asyncio.timeout(5):
            await client(*answers).speak("Hi", "voice", "model")


async def test_lost_connection_is_tried_again() -> None:
    """A new attempt has the same idempotency key, a new text another one."""
    waffle = client(aiohttp.ClientError("awp_test"), Response(200, b"\0\0", MONO))
    await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    first, second, other = [call["headers"]["Idempotency-Key"] for call in waffle._session.calls]
    assert first == second != other
    with pytest.raises(AniwaffleConnectionError) as error:
        await client(aiohttp.ClientError("awp_test")).speak("Hi", "voice", "model")
    assert str(error.value) == "Could not reach Aniwaffle (ClientError)"


async def test_lost_result_is_not_paid_twice() -> None:
    """After a 410 only the user can start again."""
    waffle = client(
        problem(429, retryable=True, detail="Busy."),
        problem(410, code="idempotency_result_unavailable", retryable=False, detail="Gone."),
    )
    with pytest.raises(AniwaffleError, match=r"Gone\. The message may already have been charged\."):
        await waffle.speak("Hi", "voice", "model")
    first, second = (call["headers"]["Idempotency-Key"] for call in waffle._session.calls)
    assert first == second


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"", MONO),
        (b"\0\0\0", MONO),
        (b"\0\0", {"X-Audio-Channels": "2"}),
        (b"\0\0", {}),
        (b"\0\0", {"X-Audio-Channels": "two"}),
        (b"\0\0", {"X-Audio-Channels": "6"}),
        (b"\0\0", {**MONO, "X-Audio-Format": "pcm_24000"}),
        (b"{}", {**MONO, "Content-Type": "application/json"}),
        (b"<html>", {**MONO, "Content-Type": "text/html"}),
    ],
)
async def test_audio_that_cannot_be_played(body: bytes, headers: dict[str, str]) -> None:
    """Better an error than noise."""
    with pytest.raises(AniwaffleError, match="cannot be played"):
        await client(Response(200, body, headers)).speak("Hi", "voice", "model")


async def test_answers_have_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading ends at the limit, not at the end of the body."""
    monkeypatch.setattr(api, "MAX_AUDIO_BYTES", 10)
    monkeypatch.setattr(api, "MAX_LIST_BYTES", 10)
    for call in (lambda waffle: waffle.speak("Hi", "voice", "model"), lambda w: w.catalog()):
        endless = Response(200, b"\0" * 4, MONO, parts=1000)
        with pytest.raises(AniwaffleError, match="too much data"):
            await call(client(endless))
        assert endless.read == 12

    monkeypatch.setattr(api, "MAX_ERROR_BYTES", 10)
    endless = Response(400, b"{   ", parts=1000)
    with pytest.raises(AniwaffleError, match="Aniwaffle returned HTTP 400"):
        await client(endless).speak("Hi", "voice", "model")
    assert endless.read == 12


async def test_error_says_why() -> None:
    """The status, the code and the detail of the API, without anything unsafe."""
    with pytest.raises(AniwaffleError) as error:
        await client(
            problem(400, code="invalid_request", detail="Do\n\x1bthis. " * 99, request_id="rq_1")
        ).speak("Hi", "voice", "model")
    assert (error.value.status, error.value.code) == (400, "invalid_request")
    assert str(error.value).startswith("Do this. Do this.")
    assert str(error.value).endswith("(HTTP 400 invalid_request, request rq_1)")
    assert len(str(error.value)) < 400

    with pytest.raises(AniwaffleError) as error:
        await client(problem(400, code="<b>", detail=["x"], request_id="r q")).catalog()
    assert str(error.value) == "Aniwaffle refused the request (HTTP 400)"


@pytest.mark.parametrize("key", ["", "awp te", "awp\n", "awp_é"])
async def test_key_that_cannot_be_sent(key: str) -> None:
    """It never reaches the HTTP library, which would quote it."""
    waffle = client(Response(200, b""), key=key)
    with pytest.raises(AniwaffleAuthError) as error:
        await waffle.catalog()
    assert str(error.value) == "The API key has a character that no API key has"
    assert not waffle._session.calls


async def test_refused_voices_end_the_setup() -> None:
    """The models are not asked for any more."""
    waffle = client(problem(401, detail="No."))
    with pytest.raises(AniwaffleAuthError):
        await waffle.catalog()
    assert len(waffle._session.calls) == 1
