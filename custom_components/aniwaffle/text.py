"""Prepare a message for the API: what is spoken, and the pieces that fit one request."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable, Iterator
import re
from typing import TYPE_CHECKING

from sentence_stream import SentenceBoundaryDetector

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

# Workspaces on the Free plan can send 500 characters per request.
MAX_CHARS = 500

# Speech starts when the first request is finished, so the first ones are short. They grow
# while earlier audio is playing, because longer text sounds more coherent.
REQUEST_CHARS = (100, 250, MAX_CHARS)

# A limit of our own: every open tag is repeated in each piece of a long text. The API allows
# one position around one emotion around one delivery, and refuses the rest itself.
MAX_OPEN_TAGS = 8

# A message is read in steps, so a very long one does not block Home Assistant.
_STEP_CHARS = 1000
# The start of a link or a thinking tag is held back up to this length.
_MAX_HELD_CHARS = 2000

# https://aniwaffle.com/docs/emotion-tags
_SPAN = (
    "happy|sad|angry|afraid|disgusted|surprised|embarrassed|aroused|whispering|shouting"
    "|center|(?:left|right):(?:near|far)"
)
_SOUND = r"\[(?:sighing|gasping|panting|sniffing|laughing|groaning|crying|coughing|licking)\]"
_ESCAPED = r"\\[\[\]<>\\]"
_LINK_WORDS = r"!?\[(?P<words>(?:[^\[\]\\\n]|\\.)*)"
_LINK = rf'{_LINK_WORDS}\]\([^()\s]*(?:\s+"[^"\n]*")?\)'

_PLAIN = rf"{_ESCAPED}|{_LINK}|</?(?:{_SPAN})>|{_SOUND}|(?P<plain>[\[<\\])"
_SPECIAL = re.compile(_PLAIN)
# The same, and at the end of the text something that the next chunk may complete.
_UNFINISHED_LINK = r'!?\[(?:[^\[\]\\\n]|\\.)*(?:\\|\](?:\([^()\s]*(?:\s+(?:"[^"\n]*"?)?)?)?)?'
_SPECIAL_OR_UNFINISHED = re.compile(
    rf"(?P<unfinished>(?:\\|!|</?[a-z:]{{0,11}}|{_UNFINISHED_LINK})\Z)|{_PLAIN}"
)

_THINKING_START = re.compile(r"\s*<think(?:ing)?(?:\s[^<>]*)?>", re.IGNORECASE)
_THINKING_TAG = re.compile(r"<(/?)think(?:ing)?(?:\s[^<>]*)?>", re.IGNORECASE)
_THINKING_NAME = re.compile(r"think(?:ing)?\s[^<>]*", re.IGNORECASE)

_SPAN_TAG = re.compile(rf"{_ESCAPED}|<(?P<closing>/?)(?P<name>{_SPAN})>")
_CLOSING_TAGS = re.compile(rf"\s*(?:</(?:{_SPAN})>\s*)+")
# Tags, sounds and escaped characters are never cut in two.
_TOKEN = re.compile(rf"{_ESCAPED}|</?(?:{_SPAN})>|{_SOUND}|.", re.DOTALL)
_SPACES = re.compile(r"\s{2,}")


class TagError(Exception):
    """The tags of the message cannot be spoken. The key is that of the translation."""

    def __init__(self, key: str, message: str, **placeholders: str) -> None:
        """Keep what the translated message needs."""
        super().__init__(message)
        self.key = key
        self.placeholders = placeholders


async def async_requests(hass: HomeAssistant, message: AsyncIterable[str]) -> AsyncGenerator[str]:
    """Yield the text of each request while the message is still being written."""
    chunks: list[str] = []
    changed = asyncio.Event()

    async def read() -> None:
        try:
            async for chunk in message:
                chunks.append(chunk)
                changed.set()
                if len(chunks) >= _STEP_CHARS:
                    await asyncio.sleep(0)
        finally:
            changed.set()

    reader = hass.async_create_background_task(read(), "aniwaffle_read_message")
    found = _Sentences()
    sentences: deque[str] = deque()
    number = 0
    is_read = False
    try:
        while sentences or not is_read:
            while not (chunks or sentences or reader.done()):
                changed.clear()
                await changed.wait()
            if chunks or (reader.done() and not is_read):
                # All that is ready is checked together, before a part of it costs money.
                is_read = reader.done()
                if is_read:
                    reader.result()  # Raises the error of a message that broke off.
                text = "".join(chunks)
                chunks.clear()
                try:
                    sentences += await found.add(text, is_last=is_read)
                except TagError as err:
                    if not number:
                        raise
                    raise TagError(
                        f"{err.key}_late",
                        f"{err}. The part already sent may have been charged",
                        **err.placeholders,
                    ) from err
                continue
            await asyncio.sleep(0)
            limit = REQUEST_CHARS[min(number, len(REQUEST_CHARS) - 1)]
            parts = [sentences.popleft()]
            size = _size(parts[0])
            while sentences and size + 1 + _size(sentences[0]) <= limit:
                size += 1 + _size(sentences[0])
                parts.append(sentences.popleft())
            text = " ".join(parts)
            if not _has_words(text):  # A Markdown rule or a lone emoji.
                continue
            for piece in split_long(text):
                yield piece
            number += 1
    finally:
        reader.cancel()
        await asyncio.wait([reader])


class _Sentences:
    """Turns a message into sentences for the API.

    The API refuses a text with an unknown tag. So thinking at the start is dropped, a simple
    Markdown link keeps its words, and every `[`, `<` or `\\` that is not a Waffle tag or already
    escaped is escaped, to be spoken.
    """

    def __init__(self) -> None:
        self._thinking = _Thinking()
        self._detector = SentenceBoundaryDetector()
        self._spans = _Spans()
        self._unfinished = ""
        self._word = ""
        self._waiting = 0

    async def add(self, text: str, *, is_last: bool) -> list[str]:
        """Return the sentences that are complete, or raise if one of their tags is wrong."""
        ready = []
        for start in range(0, len(text), _STEP_CHARS):
            step = self._unfinished + self._thinking.feed(text[start : start + _STEP_CHARS])
            step, self._unfinished = _escape(step, more=True)
            ready += self._split(step)
            await asyncio.sleep(0)
        if is_last:
            ready += self._split(_escape(self._unfinished + self._thinking.finish())[0])
            ready += self._spans.add(self._detector.finish() or self._word)
            self._spans.finish()
        for sentence in ready:
            if _size(sentence) > MAX_CHARS:
                for _ in split_long(sentence):  # Raises if there is no place to cut.
                    await asyncio.sleep(0)
        return ready

    def _split(self, text: str) -> list[str]:
        text = self._word + text
        self._word = ""
        found = list(self._detector.add_chunk(text))
        self._waiting = 0 if found else self._waiting + len(text)
        if self._waiting > _STEP_CHARS:
            # No sentence is this long. The detector gets slow when it holds much more.
            self._waiting = 0
            words = self._detector.finish().rsplit(maxsplit=1)
            if len(words) == 2:  # The last word may go on in the next text.
                self._word = words.pop() + (" " if text[-1:].isspace() else "")
            found += words
        return [ready for sentence in found for ready in self._spans.add(sentence)]


def _escape(text: str, *, more: bool = False) -> tuple[str, str]:
    """Return the finished text, and with `more` the end that the next chunk may change."""
    rest = ""

    def replace(match: re.Match[str]) -> str:
        nonlocal rest
        groups = match.groupdict()
        if groups.get("unfinished"):
            rest = match.group()
            return ""
        if groups["words"] is not None:
            return _SPECIAL.sub(replace, groups["words"])
        return f"\\{groups['plain']}" if groups["plain"] else match.group()

    ready = (_SPECIAL_OR_UNFINISHED if more else _SPECIAL).sub(replace, text)
    if len(rest) > _MAX_HELD_CHARS:
        return ready + _escape(rest)[0], ""
    return ready, rest


class _Thinking:
    """Drops the hidden thinking that some language models write before their answer."""

    def __init__(self) -> None:
        self._held = ""
        self._depth = 0
        self._speaking = False

    def feed(self, chunk: str) -> str:
        """Return the part of the message after the thinking, as soon as it is known."""
        if self._speaking:
            return chunk
        self._held += chunk
        end = 0
        while True:
            if self._depth:
                for tag in _THINKING_TAG.finditer(self._held, end):
                    self._depth += -1 if tag.group(1) else 1
                    end = tag.end()
                    if not self._depth:
                        break
                else:
                    # Keep only what may be the first half of a tag.
                    tail = max(self._held.rfind("<"), end)
                    self._held = self._held[tail : tail + _MAX_HELD_CHARS]
                    return ""
            if start := _THINKING_START.match(self._held, end):
                self._depth = 1
                end = start.end()
                continue
            self._held = self._held[end:]
            if len(self._held) <= _MAX_HELD_CHARS and self._may_start():
                return ""
            self._speaking = True
            return self._held

    def finish(self) -> str:
        """Return what was held back. Thinking without an end is never spoken."""
        return "" if self._speaking or self._depth else self._held

    def _may_start(self) -> bool:
        text = self._held.lstrip()
        name = text[1:].lower()
        return not text or (
            text[0] == "<" and ("thinking".startswith(name) or bool(_THINKING_NAME.fullmatch(name)))
        )


class _Spans:
    """Keeps the sentences between an opening and a closing tag together."""

    def __init__(self) -> None:
        self._held: list[str] = []
        self._tags: list[str] = []

    def add(self, sentence: str) -> list[str]:
        """Return the texts that are complete with this sentence."""
        ready = []
        if self._held and (closing := _CLOSING_TAGS.match(sentence)):
            _track(closing.group(), self._tags)
            self._held[-1] += closing.group().strip()
            sentence = sentence[closing.end() :]
            ready += self._take()
        if sentence := sentence.strip():
            _track(sentence, self._tags)
            self._held.append(sentence)
            ready += self._take()
        return ready

    def finish(self) -> None:
        """Refuse a tag that was never closed, before a part of its text is spoken."""
        if self._tags:
            raise _wrong_tag(f"<{self._tags[-1]}>")

    def _take(self) -> list[str]:
        if self._tags:
            return []
        text = " ".join(self._held)
        self._held.clear()
        return [text]


def split_long(text: str, limit: int = MAX_CHARS) -> Iterator[str]:
    """Split text over the limit at a sentence end, a pause or a space, in that order.

    A paired tag around the cut is closed before it and opened again after it. Every piece
    takes at least one character of the text, or the text is refused.
    """
    text = _SPACES.sub(lambda spaces: "\n" if "\n" in spaces.group() else " ", text.strip())
    start = 0
    left = _size(text)
    tags: list[str] = []
    while True:
        opening = "".join(f"<{tag}>" for tag in tags)
        if len(opening) + left <= limit:
            yield opening + text[start:]
            return

        size = 0
        end = start
        previous = ""
        is_empty = False
        open_tags = list(tags)
        # By preference: where to cut, the size up to there, and the tags that are open there.
        cuts: dict[int, tuple[int, int, list[str]]] = {}
        for token in _TOKEN.finditer(text, start):
            _track(token.group(), open_tags)
            size += _size(token.group())
            if len(opening) + size + len(_closing(open_tags)) > limit:
                break
            # A cut between two tags would leave a pair without words, which is refused.
            tag = _SPAN_TAG.fullmatch(token.group())
            if tag is not None and tag["name"] is not None:
                is_empty = not tag["closing"]
            elif not token.group().isspace():
                is_empty = False
            if not is_empty and not _CLOSING_TAGS.match(text, token.end()):
                end = token.end()
                cuts[_cut_rank(previous, token.group())] = (end, size, list(open_tags))
            previous = token.group()
        if not cuts:
            # Only a long run of tags without words between them has no place for a cut.
            raise _wrong_tag(next(tag.group() for tag in _SPAN_TAG.finditer(text, start)))
        # A cut near the start would leave many tiny requests.
        cut, size, tags = next(
            cuts[rank] for rank in sorted(cuts) if cuts[rank][0] - start >= (end - start) // 3
        )
        yield opening + text[start:cut].rstrip() + _closing(tags)
        start = cut
        left -= size
        if text[start].isspace():
            start += 1
            left -= 1


def _cut_rank(previous: str, character: str) -> int:
    """Return how good a cut after this character is, 0 is best."""
    if character in "。！？\n" or (character.isspace() and previous in tuple(".!?…")):
        return 0
    if character in "、，；" or (character.isspace() and previous in tuple(",;:")):
        return 1
    return 2 if character.isspace() else 3


def _size(text: str) -> int:
    """Return the length as the API counts it, in UTF-16 code units."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _closing(tags: list[str]) -> str:
    return "".join(f"</{tag}>" for tag in reversed(tags))


def _track(text: str, tags: list[str]) -> None:
    """Update the list of open tags. Refuse too many, and one that closes nothing."""
    for match in _SPAN_TAG.finditer(text):
        name = match["name"]
        if name is None:  # An escaped character.
            continue
        if not match["closing"]:
            tags.append(name)
        elif tags and tags[-1] == name:
            tags.pop()
        else:
            raise _wrong_tag(match.group())
        if len(tags) > MAX_OPEN_TAGS:
            raise TagError(
                "too_many_tags",
                f"More than {MAX_OPEN_TAGS} tags are open at the same time",
                limit=str(MAX_OPEN_TAGS),
            )


def _wrong_tag(tag: str) -> TagError:
    return TagError(
        "wrong_tag",
        f"Check the tag {tag}: close every tag you open, the last one first, with words between",
        tag=tag,
    )


def _has_words(text: str) -> bool:
    return bool(re.search(rf"\w|{_SOUND}", _SPAN_TAG.sub("", text)))
