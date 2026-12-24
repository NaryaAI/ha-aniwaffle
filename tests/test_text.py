"""Cutting text into requests."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator

import pytest

from custom_components.aniwaffle.text import async_requests, split_long
from homeassistant.core import HomeAssistant


async def _stream(*chunks: str) -> AsyncGenerator[str]:
    for chunk in chunks:
        yield chunk


async def _requests(hass: HomeAssistant, message: AsyncIterator[str]) -> list[str]:
    return [text async for text in async_requests(hass, message)]


async def test_short_message_is_one_request(hass: HomeAssistant) -> None:
    """A short announcement keeps its natural flow."""
    text = "<happy>おかえり！</happy> お風呂、沸いたよ。"
    assert await _requests(hass, _stream(text)) == [text]


async def test_long_message_starts_short(hass: HomeAssistant) -> None:
    """Nothing is lost, no request is over the limit, and the first ones are small."""
    sentence = "The washing machine in the basement is done now."
    requests = await _requests(hass, _stream(" ".join([sentence] * 40)))
    assert " ".join(requests) == " ".join([sentence] * 40)
    assert [len(text) for text in requests[:3]] == [97, 244, 489]
    assert max(map(len, requests)) <= 500


async def test_speaks_before_the_message_is_complete(hass: HomeAssistant) -> None:
    """The first sentence of a reply does not wait for the rest."""
    more = asyncio.Event()

    async def reply() -> AsyncGenerator[str]:
        yield "It is raining. Take "
        await more.wait()
        yield "an umbrella."

    requests = async_requests(hass, reply())
    assert await asyncio.wait_for(anext(requests), 1) == "It is raining."
    more.set()
    assert [text async for text in requests] == ["Take an umbrella."]


async def test_error_while_reading_is_raised(hass: HomeAssistant) -> None:
    """A broken reply is not taken for a finished one."""

    async def reply() -> AsyncGenerator[str]:
        yield "One. Two."
        raise RuntimeError("lost")

    with pytest.raises(RuntimeError, match="lost"):
        await _requests(hass, reply())


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        # A pair of tags stays in one request, wherever the chunks end.
        (
            ["<whisp", "ering>One. Two.</whis", "pering> Three."],
            ["<whispering>One. Two.</whispering> Three."],
        ),
        (["<sad>また明日ね。</sad>おやすみ。"], ["<sad>また明日ね。</sad> おやすみ。"]),
        # Sound tags are kept, other brackets are text.
        (["[laughing] See [our site](x)."], [r"[laughing] See \[our site](x)."]),
        ([r"Press \[Enter]."], [r"Press \[Enter]."]),
        # Nothing to speak.
        (["", " \n", "---"], []),
    ],
)
async def test_tags(hass: HomeAssistant, chunks: list[str], expected: list[str]) -> None:
    """Tags reach the API as they were written."""
    assert await _requests(hass, _stream(*chunks)) == expected


def test_split_long_prefers_sentences_then_pauses() -> None:
    """The cut is where a speaker would breathe."""
    assert split_long("One two. Three four, five six", 20) == ["One two.", "Three four, five six"]
    assert split_long("あいう、えおかきくけこ", 6) == ["あいう、", "えおかきくけ", "こ"]
    assert split_long("Pay 3,000.50 now please", 14) == ["Pay 3,000.50", "now please"]


def test_split_long_closes_and_opens_tags() -> None:
    """Every piece is valid on its own and within the limit, counted like the API does."""
    pieces = split_long("<happy>" + "とても😀うれしい。" * 100 + "</happy>")
    assert len(pieces) > 1
    for piece in pieces:
        assert piece.startswith("<happy>") and piece.endswith("</happy>")
        assert len(piece.encode("utf-16-le")) // 2 <= 500
    text = "".join(piece.removeprefix("<happy>").removesuffix("</happy>") for piece in pieces)
    assert text == "とても😀うれしい。" * 100
