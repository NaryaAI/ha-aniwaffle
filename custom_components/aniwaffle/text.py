"""Cut text into pieces that fit one request, at the end of a sentence whenever possible."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
import re

from sentence_stream import SentenceBoundaryDetector

from homeassistant.core import HomeAssistant

# Workspaces on the Free plan can send 500 characters per request.
MAX_CHARS = 500

# Speech starts when the first request is finished, so the first ones are short. They grow
# while earlier audio is playing, because longer text sounds more coherent.
REQUEST_CHARS = (100, 250, MAX_CHARS)

_TAG = r"</?[a-z]+(?::[a-z]+)?>"
_PAIRED_TAG = re.compile(r"<(/?)([a-z]+(?::[a-z]+)?)>")
_CLOSING_TAGS = re.compile(r"\s*(?:</[a-z]+(?::[a-z]+)?>\s*)+")
# Tags, sounds and escaped characters are never cut in two.
_TOKEN = re.compile(rf"\\.|{_TAG}|\[[a-z]+\]|.", re.DOTALL)
# A bracket that cannot be a sound tag, for example of a Markdown link, is plain text.
_PLAIN_BRACKET = re.compile(r"\\.|\[(?![a-z]+\])", re.DOTALL)

_SPEAKABLE = re.compile(r"\w|\[[a-z]+\]")


async def async_requests(hass: HomeAssistant, message: AsyncIterable[str]) -> AsyncGenerator[str]:
    """Yield the text of each request while the message is still being written."""
    sentences: list[str] = []
    changed = asyncio.Event()
    done = False

    async def read() -> None:
        nonlocal done
        try:
            async for sentence in _sentences(message):
                sentences.append(sentence)
                changed.set()
        finally:
            done = True
            changed.set()

    reader = hass.async_create_background_task(read(), "aniwaffle_read_message")
    try:
        number = 0
        while True:
            await changed.wait()
            if not sentences:
                if done:
                    break
                changed.clear()
                continue
            limit = REQUEST_CHARS[min(number, len(REQUEST_CHARS) - 1)]
            text = sentences.pop(0)
            while sentences and _size(text) + 1 + _size(sentences[0]) <= limit:
                text = f"{text} {sentences.pop(0)}"
            if not _SPEAKABLE.search(text):  # A Markdown rule or a lone emoji.
                continue
            for piece in split_long(text):
                yield piece
            number += 1
        await reader
    finally:
        reader.cancel()


async def _sentences(message: AsyncIterable[str]) -> AsyncGenerator[str]:
    """Yield sentences. One that opens a paired tag stays together until the tag closes."""
    detector = SentenceBoundaryDetector()
    held = ""

    def closed(sentence: str) -> list[str]:
        nonlocal held
        ready = []
        if held and (tags := _CLOSING_TAGS.match(sentence)):
            held += tags.group().strip()
            sentence = sentence[tags.end() :]
            if not _open_tags(held):
                ready.append(held)
                held = ""
        held = f"{held} {sentence}".strip()
        if held and not _open_tags(held):
            ready.append(held)
            held = ""
        return ready

    async for chunk in message:
        for sentence in detector.add_chunk(chunk):
            for text in closed(sentence):
                yield _escape(text)
    for text in closed(detector.finish()):
        yield _escape(text)
    if held:  # Never closed: the API explains what is wrong with it.
        yield _escape(held)


def split_long(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split text over the limit at a sentence end, a pause or a space, in that order.

    A paired tag around the cut is closed before it and opened again after it.
    """
    pieces = []
    while _size(text) > limit:
        size = end = 0
        previous = ""
        tags: list[str] = []
        # By preference: where to cut, and the tags that are open there.
        cuts: dict[int, tuple[int, list[str]]] = {}
        for token in _TOKEN.finditer(text):
            _track(token.group(), tags)
            size += _size(token.group())
            if size + sum(len(tag) + 3 for tag in tags) > limit:
                break
            end = token.end()
            cuts[_cut_rank(previous, token.group())] = (end, list(tags))
            previous = token.group()
        # A cut near the start would leave many tiny requests.
        usable = [cuts[rank] for rank in sorted(cuts) if cuts[rank][0] >= end // 3]
        cut, tags = usable[0]
        pieces.append(text[:cut].strip() + "".join(f"</{tag}>" for tag in reversed(tags)))
        text = "".join(f"<{tag}>" for tag in tags) + text[cut:].strip()
    return [*pieces, text]


def _cut_rank(previous: str, character: str) -> int:
    """Return how good a cut after this character is, 0 is best."""
    if character in "。！？\n" or (character.isspace() and previous in tuple(".!?…")):
        return 0
    if character in "、，；" or (character.isspace() and previous in tuple(",;:")):
        return 1
    return 2 if character.isspace() else 3


def _size(text: str) -> int:
    """Return the length as the API counts it, in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _track(token: str, tags: list[str]) -> None:
    """Update the list of open tags."""
    if (match := _PAIRED_TAG.fullmatch(token)) is None:
        return
    closing, name = match.groups()
    if not closing:
        tags.append(name)
    elif tags and tags[-1] == name:
        tags.pop()


def _open_tags(text: str) -> list[str]:
    tags: list[str] = []
    for token in _TOKEN.findall(text):
        _track(token, tags)
    return tags


def _escape(text: str) -> str:
    return _PLAIN_BRACKET.sub(
        lambda match: match.group() if len(match.group()) > 1 else r"\[", text
    )
