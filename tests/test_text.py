"""Cutting text into requests."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from custom_components.aniwaffle.text import TagError, async_requests, split_long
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
        # What the chunks cut in two is read as one.
        (["[laugh", "ing] See [our", " site](https://a.", "b/c)."], ["[laughing] See our site."]),
        (["Press \\", "[Enter]", " or [en", "ter]."], [r"Press \[Enter] or \[enter]."]),
        (["<thi", "nk>Hidden. Very", " hidden.</thi", "nk>Hi."], ["Hi."]),
        (["<th", "ree> Hi."], [r"\<three> Hi."]),
        (["Look: !", "[a cat](cat.png)"], ["Look: a cat"]),
        (["The end ["], [r"The end \["]),
        # Nothing to speak.
        (["", " \n", "---"], []),
        (["<think>Only thinking."], []),
        (["<happy></happy>"], []),
    ],
)
async def test_tags(hass: HomeAssistant, chunks: list[str], expected: list[str]) -> None:
    """Tags reach the API as they were written."""
    assert await _requests(hass, _stream(*chunks)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Thinking at the start is dropped, also nested, repeated and without an end.
        ("<think>plan</think>Hi", "Hi"),
        ("\n<THINKING>plan</Thinking>\nHi", "Hi"),
        ('<think id="x">a<think>b</think>c</think>Hi', "Hi"),
        ("<think>a</think><think>b</think>Hi", "Hi"),
        ("<think>plan", ""),
        # Anywhere else a thinking tag is text.
        ("Hi <think>plan</think>", r"Hi \<think>plan\</think>"),
        ("plan</think>Hi", r"plan\</think>Hi"),
        ("<thinker>Hi", r"\<thinker>Hi"),
        # A link or an image keeps its words.
        ("Read [this](https://a.b/c) now", "Read this now"),
        ('![A cat](cat.png "Cat")', "A cat"),
        ("[a < b](x)", r"a \< b"),
        (r"\[a](b)", r"\[a](b)"),
        ("[[a]](b)", r"\[\[a]](b)"),
        ("[a](see below)", r"\[a](see below)"),
        # Waffle tags and escapes stay.
        ("<happy>Hi</happy> [laughing]", "<happy>Hi</happy> [laughing]"),
        ("<left:near>Hi</left:near>", "<left:near>Hi</left:near>"),
        (r"\[Enter\] \<b\> \\", r"\[Enter\] \<b\> \\"),
        # Everything else is spoken.
        ("Press [enter]", r"Press \[enter]"),
        ("Press [Enter]", r"Press \[Enter]"),
        ("[happy] [笑] [1]", r"\[happy] \[笑] \[1]"),
        ("<b>5 < 6</b> List<I>", r"\<b>5 \< 6\</b> List\<I>"),
        ("<Happy>Hi", r"\<Happy>Hi"),
        (r"C:\temp", r"C:\\temp"),
        ("**Bold** `code`", "Bold `code`"),
    ],
)
async def test_what_is_spoken(hass: HomeAssistant, text: str, expected: str) -> None:
    """No word is lost, no tag is unknown to the API."""
    assert await _requests(hass, _stream(text)) == ([expected] if expected else [])


async def test_chunks_do_not_change_the_text(hass: HomeAssistant) -> None:
    """Read one character at a time, the result is the same."""
    text = (
        '<think>Hm. <think>No.</think></think>Hello <Bob>! See ![a cat](cat.png "Cat"). '
        r"<sad>Press [enter] or \[Esc\]. Bye. </sad>[sighing] C:\temp [ and < at the end \ "
    )
    whole = await _requests(hass, _stream(text))
    assert await _requests(hass, _stream(*text)) == whole
    assert " ".join(whole) == (
        r"Hello \<Bob>! See a cat. <sad>Press \[enter] or \[Esc\]. Bye. </sad>"
        r"[sighing] C:\\temp \[ and \< at the end \\"
    )


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("It is fine. Now " + "<happy>" * 9 + "okay" + "</happy>" * 9, "too_many_tags"),
        ("It is fine. Now <happy>never closed.", "wrong_tag"),
        ("<happy><sad>Wrong order.</happy></sad>", "wrong_tag"),
        ("<happy><sad>Wrong inside.</happy></sad></happy>", "wrong_tag"),
        ("<sad>" + "Never closed. " * 100, "wrong_tag"),
        ("It is fine. " * 200 + "Nothing to close.</sad>", "wrong_tag"),
    ],
)
async def test_tags_that_cannot_be_spoken(hass: HomeAssistant, text: str, key: str) -> None:
    """The message is refused before a part of it is spoken."""
    with pytest.raises(TagError) as error:
        await anext(async_requests(hass, _stream(text)))
    assert error.value.key == key


async def test_long_text_without_a_sentence_end(hass: HomeAssistant) -> None:
    """It is spoken in parts, and no word is cut or lost."""
    text = " ".join(f"word{number}" for number in range(2000))
    for chunks in ([text], [text[i : i + 7] for i in range(0, len(text), 7)]):
        assert " ".join(await _requests(hass, _stream(*chunks))) == text


async def test_stops_reading_when_closed(hass: HomeAssistant) -> None:
    """A message that nobody listens to any more is not read on."""
    closed = asyncio.Event()

    async def reply() -> AsyncGenerator[str]:
        try:
            yield "It is raining. Take"
            await asyncio.Event().wait()
        finally:
            closed.set()

    requests = async_requests(hass, reply())
    assert await anext(requests) == "It is raining."
    await requests.aclose()
    assert closed.is_set()


def test_split_long_prefers_sentences_then_pauses() -> None:
    """The cut is where a speaker would breathe."""
    assert list(split_long("One two. Three four, five six", 20)) == [
        "One two.",
        "Three four, five six",
    ]
    assert list(split_long("あいう、えおかきくけこ", 6)) == ["あいう、", "えおかきくけ", "こ"]
    assert list(split_long("Pay 3,000.50 now please", 14)) == ["Pay 3,000.50", "now please"]


def test_split_long_closes_and_opens_tags() -> None:
    """Every piece is valid on its own and within the limit, counted like the API does."""
    pieces = list(split_long("<happy>" + "とても😀うれしい。" * 100 + "</happy>"))
    assert len(pieces) > 1
    for piece in pieces:
        assert piece.startswith("<happy>") and piece.endswith("</happy>")
        assert len(piece.encode("utf-16-le")) // 2 <= 500
    text = "".join(piece.removeprefix("<happy>").removesuffix("</happy>") for piece in pieces)
    assert text == "とても😀うれしい。" * 100


@pytest.mark.parametrize(
    "text",
    [
        "x" * 499 + "😀" + "y",
        "漢" * 1001,
        "<happy>" * 8 + "とても😀" * 300 + "</happy>" * 8,
        # The limit falls between the last word and its closing tag, and after an opening one.
        "<sad>" + "a" * 490 + " " * 600 + "</sad> b",
        "a" * 480 + "<sad> " + "b" * 50 + "</sad>",
        "a" * 492 + "<sad>b</sad>" * 50,
        ("a" * 90 + r"\[") * 30,
        "[laughing]" * 200,
    ],
)
def test_split_long_keeps_every_character(text: str) -> None:
    """Pieces fit, have words, and together are the text."""
    pieces = list(split_long(text))
    assert len(pieces) > 1

    def words(value: str) -> str:
        return re.sub(r"</?(?:happy|sad)>|\s", "", value)

    assert "".join(map(words, pieces)) == words(text)
    for piece in pieces:
        assert len(piece.encode("utf-16-le")) // 2 <= 500
        assert words(piece)
        assert not re.search(r"<(\w+)>\s*</\1>", piece)
        assert not re.search(r"(?<!\\)\\$", piece)


# In a process of its own: an endless loop would stop this one, and its timeout too.
_WORST_CASES = """
import asyncio, importlib.util, json, sys, time

spec = importlib.util.spec_from_file_location("text", sys.argv[1])
text = importlib.util.module_from_spec(spec)
spec.loader.exec_module(text)

class Hass:
    def async_create_background_task(self, target, name):
        return asyncio.create_task(target)

async def stream(*chunks):
    for chunk in chunks:
        yield chunk

async def run(*chunks):
    # The time of this process, so that a busy machine does not count.
    start = last = time.process_time()
    longest = 0

    async def heartbeat():
        nonlocal last, longest
        while True:
            await asyncio.sleep(0)
            now = time.process_time()
            longest = max(longest, now - last)
            last = now

    beat = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    try:
        pieces = [piece async for piece in text.async_requests(Hass(), stream(*chunks))]
        result = max(map(len, pieces), default=0)
    except text.TagError as err:
        result = err.key
    await asyncio.sleep(0)
    beat.cancel()
    return result, time.process_time() - start, longest

async def main():
    tags = "<happy>" * 34 + "okay" + "</happy>" * 34
    cases = [[tags], ["okay" + "</sad>" * 200], ["[" + "a" * 500 + "]"], ["x" * 100000]]
    units = ["<think>", "</think>", "<think ", "<think></think>", "<", "[", "![", "[a](", "[a](b ",
             '[a](b "', "\\\\", "\\\\[", " ", "a. ", "<sad>a</sad>"]
    cases += [[(unit * 65536)[:65536]] for unit in units]
    cases += [["<think>"] + [unit] * 20000 for unit in ("a", "<", "< ")]
    cases += [["["] + ["a"] * 20000, ["*" * 50000], ["Okay. " + "*" * 50000]]
    cases += [["Okay. " * 50000]]
    print(json.dumps([await run(*case) for case in cases]))

asyncio.run(main())
"""


def test_worst_cases_end() -> None:
    """No message can stop Home Assistant."""
    module = Path(__file__).parents[1] / "custom_components/aniwaffle/text.py"
    child = subprocess.run(
        [sys.executable, "-c", _WORST_CASES, str(module)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert child.returncode == 0, child.stderr
    results = json.loads(child.stdout)
    assert [result for result, *_ in results[:3]] == ["too_many_tags", "wrong_tag", 500]
    assert all(isinstance(result, str) or result <= 500 for result, *_ in results)
    assert max(seconds for _, seconds, _ in results) < 5
    # Everything else in Home Assistant waits that long.
    assert max(longest for *_, longest in results) < 0.1
