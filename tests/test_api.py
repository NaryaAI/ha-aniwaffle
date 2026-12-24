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

from .conftest import MONO, STEREO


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


def keys_of(waffle: AniwaffleClient) -> list[str]:
    """Return the idempotency key of every call."""
    return [call["headers"]["Idempotency-Key"] for call in waffle._session.calls]


LOST = aiohttp.ClientError()
RUNNING = Response(
    409,
    json.dumps({"code": "idempotency_in_progress", "retryable": True}).encode(),
    {"Retry-After": "2"},
)


class Broken(Response):
    """The connection breaks while the body is read."""

    async def iter_chunked(self, _: int) -> AsyncGenerator[bytes]:
        """Break after the first part."""
        yield self._body
        raise aiohttp.ClientPayloadError


class Endless(Response):
    """The body never ends."""

    async def iter_chunked(self, _: int) -> AsyncGenerator[bytes]:
        """Wait after the first part."""
        yield self._body
        await asyncio.Event().wait()


@pytest.mark.parametrize(
    "answer",
    [
        problem(410, detail="Gone."),
        problem(410, detail="Gone.", retryable=True),
        Response(410, b"<html>", {"Retry-After": "1"}),
        Broken(410, b"{"),
        Endless(410, b"{"),
    ],
)
async def test_lost_result_is_not_paid_twice(
    monkeypatch: pytest.MonkeyPatch, answer: Response
) -> None:
    """After a 410 only the user can start again, and knows what it may cost."""
    monkeypatch.setattr(api, "SPEECH_SECONDS", (60, 0.5))
    waffle = client(LOST, answer, Response(200, b"\0\0", MONO))
    with pytest.raises(
        AniwaffleError, match=r"is gone\. The message may already have been charged"
    ):
        await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    first, second, other = keys_of(waffle)
    assert first == second != other


@pytest.mark.parametrize(
    "answers",
    [
        [LOST] * 3,
        [LOST, RUNNING, RUNNING],
        [RUNNING] * 3,
        [LOST, LOST, problem(429, retryable=False)],
        [Response(502, b"<html>")] * 3,
        [Broken(200, b"\0\0", MONO)] * 3,
    ],
)
async def test_same_line_after_a_lost_answer(answers: list[Response | Exception]) -> None:
    """Asked again, it is the same request for the API: one key, one charge."""
    waffle = client(*answers, Response(200, b"\0\0", MONO))
    with pytest.raises(AniwaffleError):
        await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi!", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    *lost, other_text, again, after_success = keys_of(waffle)
    assert len(lost) == 3 and {*lost} == {again}
    assert len({other_text, again, after_success}) == 3


@pytest.mark.parametrize("lost", [1, 3])
@pytest.mark.parametrize(
    "refusals",
    [
        [problem(402, code="insufficient_credit")],
        [problem(403, code="capability_disabled")],
        [problem(429)],
        [problem(500, code="internal_error")],
        [problem(503, retryable=True)] * 2,
        [Response(200, b"\0" * 9, MONO)],
    ],
)
async def test_refusal_does_not_settle_a_lost_answer(
    monkeypatch: pytest.MonkeyPatch, lost: int, refusals: list[Response]
) -> None:
    """The lost request may be paid, in the same call (1) or in an earlier one (3)."""
    monkeypatch.setattr(api, "MAX_AUDIO_BYTES", 8)
    if lost == 3 and len(refusals) == 2:
        refusals = refusals[:1] * 3
    waffle = client(*[LOST] * lost, *refusals, Response(200, b"\0\0", MONO))
    for _ in range(1 if lost == 1 else 2):
        with pytest.raises(AniwaffleError):
            await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    assert len(keys_of(waffle)) == lost + len(refusals) + 1
    assert len({*keys_of(waffle)}) == 1


@pytest.mark.parametrize("lost", [1, 3])
@pytest.mark.parametrize("answer", [problem(409, code="idempotency_conflict"), problem(410)])
async def test_answer_that_ends_a_lost_key(lost: int, answer: Response) -> None:
    """The key is of no more use, in the same call (1) or in a later one (3)."""
    waffle = client(*[LOST] * lost, answer, Response(200, b"\0\0", MONO))
    for _ in range(1 if lost == 1 else 2):
        with pytest.raises(AniwaffleError):
            await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    *old, other = keys_of(waffle)
    assert len(old) == lost + 1 and len({*old}) == 1 and other not in old


async def test_same_line_after_a_cancel() -> None:
    """The request may have been accepted before the player left."""
    waffle = client(None, Response(200, b"\0\0", MONO))
    speaking = asyncio.create_task(waffle.speak("Hi", "voice", "model"))
    await asyncio.sleep(0)
    speaking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await speaking
    await waffle.speak("Hi", "voice", "model")
    first, second = keys_of(waffle)
    assert first == second


@pytest.mark.parametrize(
    "answer",
    [
        problem(400, code="invalid_voice"),
        problem(402, code="insufficient_credit"),
        problem(409, code="idempotency_conflict"),
        problem(429, code="rate_limited"),
        problem(500, retryable=False),
    ],
)
async def test_refusal_ends_the_key(answer: Response) -> None:
    """The API has answered, so the next request is a new one."""
    waffle = client(answer, Response(200, b"\0\0", MONO))
    with pytest.raises(AniwaffleError):
        await waffle.speak("Hi", "voice", "model")
    await waffle.speak("Hi", "voice", "model")
    assert len({*keys_of(waffle)}) == 2


async def test_open_keys_have_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """In number, and in time: the API would answer 410 to an old one."""
    monkeypatch.setattr(api, "ATTEMPTS", 1)
    waffle = client(LOST)
    for number in range(api.MAX_KEYS + 1):
        with pytest.raises(AniwaffleConnectionError):
            await waffle.speak(str(number), "voice", "model")
    assert len(waffle._open_keys) == api.MAX_KEYS
    assert ("0", "voice", "model") not in waffle._open_keys
    monkeypatch.setattr(api, "KEY_SECONDS", -1)
    with pytest.raises(AniwaffleConnectionError):
        await waffle.speak("1", "voice", "model")
    assert keys_of(waffle)[1] != keys_of(waffle)[-1]


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"", MONO),
        (b"\0\0\0", MONO),
        (b"\0\0", STEREO),
        (b"\0\0", {}),
        (b"\0\0", {**MONO, "X-Audio-Channels": "two"}),
        (b"\0\0", {**MONO, "Content-Type": "audio/pcm", "X-Audio-Channels": "6"}),
        (b"\0\0", {**MONO, "X-Audio-Channels": ""}),
        (b"\0\0", {name: MONO[name] for name in ("Content-Type", "X-Audio-Channels")}),
        (b"\0\0", {name: MONO[name] for name in ("X-Audio-Format", "X-Audio-Channels")}),
        (b"\0\0", {**MONO, "Content-Type": "audio/mpeg"}),
        (b"\0\0", {**MONO, "Content-Type": "audio/pcm; rate=24000; channels=1"}),
        (b"\0\0\0\0", {**MONO, "Content-Type": "audio/pcm;rate=48000;channels=2"}),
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
