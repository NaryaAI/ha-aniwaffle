"""Speaking, and what the user sees when it fails."""

import asyncio
from collections.abc import AsyncGenerator
import io
import json
from pathlib import Path
import wave

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.aniwaffle.api import API_URL
from custom_components.aniwaffle.const import DOMAIN
from custom_components.aniwaffle.tts import AniwaffleTTSEntity, _id_of
from homeassistant.components.tts import TTSAudioRequest, async_create_stream
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .conftest import MONO, STEREO

PCM = b"\x01\x02" * 4800
TTS = f"{API_URL}/tts"


@pytest.fixture
async def loaded(
    hass: HomeAssistant, api: AiohttpClientMocker, entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the integration."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    api.mock_calls.clear()
    return entry


async def speak(hass: HomeAssistant, message: str, **options: str) -> bytes:
    """Speak like tts.speak does, without converting the audio."""
    stream = async_create_stream(
        hass, "tts.aniwaffle", options={"preferred_format": "wav", **options}
    )
    stream.async_set_message(message)
    return b"".join([chunk async for chunk in stream.async_stream_result()])


async def test_speaks_with_the_chosen_voice(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """The request has the settings, and the audio is a playable WAV."""
    api.post(TTS, content=PCM, headers=MONO)
    audio = await speak(hass, "Hello there.")
    ((_, _, body, headers),) = api.mock_calls
    assert body == {
        "text": "Hello there.",
        "voice_id": "clone-00000001",
        "model": "waffle:0.1-flash-preview",
        "output_format": "pcm_48000",
        "realtime": True,
    }
    assert headers["Authorization"] == "Bearer awp_test"
    with wave.open(io.BytesIO(audio)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (48000, 1, 2)
        assert wav.readframes(10**6) == PCM


async def test_every_call_names_the_integration(
    hass: HomeAssistant, api: AiohttpClientMocker, entry: MockConfigEntry
) -> None:
    """The lists and the speech are asked for with the name and version of the manifest."""
    manifest = Path(__file__).parents[1] / "custom_components/aniwaffle/manifest.json"
    version = json.loads(manifest.read_text())["version"]
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    api.post(TTS, content=PCM, headers=MONO)
    await speak(hass, "Hello there.")
    assert [(call[1].name, call[3]["X-Aniwaffle-Client"]) for call in api.mock_calls] == [
        ("voices", f"home-assistant/{version}"),
        ("models", f"home-assistant/{version}"),
        ("tts", f"home-assistant/{version}"),
    ]


async def test_voice_list_starts_with_the_chosen_voice(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """The Media page and the voice assistant take the first one."""
    entity = hass.data["entity_components"]["tts"].get_entity("tts.aniwaffle")
    assert [voice.name for voice in entity.async_get_supported_voices("ja")] == [
        "Mia (00000001)",
        "Daigo",
        "Kohana",
        "Mia (00000002)",
    ]
    assert entity.supported_languages == ["en", "ja"]


@pytest.mark.parametrize(("language", "expected"), [("ja", "ja"), ("en-GB", "en"), ("nl", "en")])
async def test_language_of_home_assistant(
    hass: HomeAssistant, loaded: MockConfigEntry, language: str, expected: str
) -> None:
    """An announcement without a language also works where we do not name the language."""
    hass.config.language = language
    assert AniwaffleTTSEntity(hass, loaded).default_language == expected


async def test_voice_and_model_by_name(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A single message can use another voice, and stereo stays stereo."""
    api.post(TTS, content=PCM, headers=STEREO)
    audio = await speak(hass, "Hello there.", voice="kohana", model="Stereo")
    body = api.mock_calls[0][2]
    assert (body["voice_id"], body["model"]) == ("builtin_voice_068", "waffle:0.1-stereo-preview")
    assert audio[22] == 2


async def test_long_text_is_one_stream(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """Several requests, one header."""
    api.post(TTS, content=PCM, headers=MONO)
    audio = await speak(hass, "The kettle is on and the tea is nearly ready. " * 30)
    texts = [call[2]["text"] for call in api.mock_calls]
    assert len(texts) > 2 and max(map(len, texts)) <= 500
    assert len(audio) == 44 + len(PCM) * len(texts)
    assert audio.count(b"RIFF") == 1


async def test_retries_with_the_same_idempotency_key(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry, no_waiting: list[float]
) -> None:
    """Busy is not an error until the last attempt, and is never charged twice."""
    api.post(
        TTS,
        status=429,
        headers={"Retry-After": "2"},
        json={"code": "rate_limited", "retryable": True, "detail": "Busy."},
    )
    with pytest.raises(HomeAssistantError, match="Busy"):
        await speak(hass, "Hello there.")
    assert len(api.mock_calls) == 3
    assert len({call[3]["Idempotency-Key"] for call in api.mock_calls}) == 1
    assert no_waiting == [2.0, 2.0]


@pytest.mark.parametrize(
    ("status", "code", "creates_issue"),
    [
        (402, "insufficient_credit", True),
        (400, "invalid_voice", True),
        (400, "invalid_request", False),
    ],
)
async def test_refusal_shows_the_reason(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    status: int,
    code: str,
    creates_issue: bool,
) -> None:
    """The reason is in the log, and in Settings if the user has to act. It goes away again."""
    api.post(
        TTS,
        status=status,
        json={"code": code, "retryable": False, "detail": "Do this.", "request_id": "rq_1"},
    )
    with pytest.raises(
        HomeAssistantError, match=rf"Do this. \(HTTP {status} {code}, request rq_1\)"
    ):
        await speak(hass, "Hello there.")
    await hass.async_block_till_done()
    assert "Do this." in caplog.text and "awp_test" not in caplog.text
    assert len(api.mock_calls) == 1
    issues = ir.async_get(hass).issues
    issue = issues.get((DOMAIN, f"speech_refused_{loaded.entry_id}"))
    assert bool(issue) is creates_issue

    api.clear_requests()
    api.post(TTS, content=PCM, headers=MONO)
    await speak(hass, "Hello again.")
    assert (DOMAIN, f"speech_refused_{loaded.entry_id}") not in issues


async def test_refused_key_asks_for_a_new_one(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A key that was revoked while Home Assistant runs."""
    api.post(TTS, status=401, json={"code": "unauthorized", "detail": "Invalid API key or token."})
    with pytest.raises(HomeAssistantError):
        await speak(hass, "Hello there.")
    await hass.async_block_till_done()
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == [
        "reauth"
    ]


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"status": 401, "json": {"detail": "No."}}, ConfigEntryState.SETUP_ERROR),
        ({"exc": TimeoutError()}, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    answer: dict,
    state: ConfigEntryState,
) -> None:
    """A refused key asks for a new one, no network is tried again later."""
    for name in ("voices", "models"):
        aioclient_mock.get(f"{API_URL}/{name}", **answer)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state
    assert bool(hass.config_entries.flow.async_progress()) is (
        state is ConfigEntryState.SETUP_ERROR
    )


async def test_nothing_to_speak(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """No request for a message without words."""
    with pytest.raises(HomeAssistantError, match="no words"):
        await speak(hass, "---")
    assert not api.mock_calls


def entity_of(hass: HomeAssistant) -> AniwaffleTTSEntity:
    """Return the entity."""
    return hass.data["entity_components"]["tts"].get_entity("tts.aniwaffle")


def request_of(entity: AniwaffleTTSEntity, *chunks: str) -> TTSAudioRequest:
    """Return what Home Assistant asks the entity for."""

    async def message() -> AsyncGenerator[str]:
        for chunk in chunks:
            yield chunk

    return TTSAudioRequest("en", dict(entity.default_options), message())


@pytest.mark.parametrize("action", ["async_unload", "async_reload", "async_remove"])
@pytest.mark.parametrize("answered", [0, 1])
async def test_speech_ends_with_its_entry(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    loaded: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    answered: int,
) -> None:
    """A request that is running is cancelled, whether it is the first or a later one."""
    entity = entity_of(hass)
    waiting = asyncio.Event()
    cancelled = asyncio.Event()
    calls = 0

    async def speak_slowly(*_: str) -> tuple[bytes, int]:
        nonlocal calls
        calls += 1
        if calls <= answered:
            return PCM, 1
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError

    monkeypatch.setattr(entity._client, "speak", speak_slowly)
    text = "The kettle is on and the tea is nearly ready. " * 10

    async def listen() -> None:
        audio = await entity.async_stream_tts_audio(request_of(entity, text))
        async for _ in audio.data_gen:
            pass

    listener = asyncio.create_task(listen())
    async with asyncio.timeout(5):
        await waiting.wait()
        await getattr(hass.config_entries, action)(loaded.entry_id)
        assert cancelled.is_set()
        with pytest.raises(HomeAssistantError, match="was removed or its settings changed"):
            await listener
    await hass.async_block_till_done()
    assert calls == answered + 1
    assert not hass.config_entries.flow.async_progress()
    assert not [key for key in ir.async_get(hass).issues if key[0] == DOMAIN]
    async with asyncio.timeout(5):
        with pytest.raises(HomeAssistantError, match="was removed"):
            await entity.async_stream_tts_audio(request_of(entity, "Hello."))


async def test_audio_that_waits_is_not_continued(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """The entry goes away between two requests, while the player still has audio."""
    api.post(TTS, content=PCM, headers=MONO)
    entity = entity_of(hass)
    text = "The kettle is on and the tea is nearly ready. " * 10
    audio = await entity.async_stream_tts_audio(request_of(entity, text))
    assert await anext(audio.data_gen)
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert loaded.state is ConfigEntryState.NOT_LOADED
    with pytest.raises(HomeAssistantError, match="was removed"):
        await anext(audio.data_gen)
    assert len(api.mock_calls) == 1


async def test_listener_that_leaves_ends_the_message(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """The player stops between two requests, while the message is still being written."""
    api.post(TTS, content=PCM, headers=MONO)
    entity = entity_of(hass)
    closed = asyncio.Event()

    async def message() -> AsyncGenerator[str]:
        try:
            yield "It is raining. Take"
            await asyncio.Event().wait()
        finally:
            closed.set()

    request = TTSAudioRequest("en", dict(entity.default_options), message())
    async with asyncio.timeout(5):
        audio = await entity.async_stream_tts_audio(request)
        assert await anext(audio.data_gen)
        assert not closed.is_set()
        await audio.data_gen.aclose()
    assert closed.is_set()


async def test_listener_that_leaves_cancels_the_request(
    hass: HomeAssistant, loaded: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopping the player is not an error of the integration."""
    entity = entity_of(hass)
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def speak_slowly(*_: str) -> tuple[bytes, int]:
        waiting.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError

    monkeypatch.setattr(entity._client, "speak", speak_slowly)
    listener = asyncio.create_task(entity.async_stream_tts_audio(request_of(entity, "Hello.")))
    async with asyncio.timeout(5):
        await waiting.wait()
        listener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listener
    assert cancelled.is_set()


async def test_speaks_after_a_new_entity_id(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """Home Assistant removes and adds the same entity then."""
    api.post(TTS, content=PCM, headers=MONO)
    er.async_get(hass).async_update_entity("tts.aniwaffle", new_entity_id="tts.waffle")
    await hass.async_block_till_done()
    entity = hass.data["entity_components"]["tts"].get_entity("tts.waffle")
    assert (await entity.async_stream_tts_audio(request_of(entity, "Hello."))).extension == "wav"


async def test_deleted_entry_takes_its_repair_along(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """Nobody can solve it any more."""
    api.post(TTS, status=402, json={"detail": "No credits."})
    with pytest.raises(HomeAssistantError):
        await speak(hass, "Hello there.")
    issues = ir.async_get(hass).issues
    assert (DOMAIN, f"speech_refused_{loaded.entry_id}") in issues
    await hass.config_entries.async_remove(loaded.entry_id)
    assert (DOMAIN, f"speech_refused_{loaded.entry_id}") not in issues


async def test_reflected_key_is_not_shown(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An answer that repeats the key does not carry it into the log or a repair."""
    api.post(
        TTS,
        status=402,
        json={
            "code": "awp_test",
            "detail": "x" * 290 + " Bearer awp_test\x1b[31m is out of credits.",
            "request_id": "awp_test",
        },
    )
    with pytest.raises(HomeAssistantError) as error:
        await speak(hass, "Hello there.")
    await hass.async_block_till_done()
    issue = ir.async_get(hass).issues[(DOMAIN, f"speech_refused_{loaded.entry_id}")]
    for text in (str(error.value), str(issue.translation_placeholders), caplog.text):
        assert "HTTP 402" in text
        assert "awp_" not in text and "\x1b[31m is" not in text


@pytest.mark.parametrize(
    ("message", "key"),
    [
        ("<happy>" * 9 + "Hi." + "</happy>" * 9, "too_many_tags"),
        ("<happy>Hi.", "wrong_tag"),
        ("Okay. " * 500 + "<happy>unfinished", "wrong_tag"),
        ("Okay. " * 500 + "Stray.</happy>", "wrong_tag"),
        ("Okay. " * 500 + "<happy><whispering>Wrong.</happy></whispering>", "wrong_tag"),
    ],
)
async def test_tags_that_cannot_be_spoken(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry, message: str, key: str
) -> None:
    """The user reads why, and nothing is sent."""
    with pytest.raises(HomeAssistantError) as error:
        await speak(hass, message)
    assert error.value.translation_key == key
    assert not api.mock_calls


async def test_late_wrong_tag_names_the_charge(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A reply that is still being written was already spoken in part."""
    api.post(TTS, content=PCM, headers=MONO)
    entity = entity_of(hass)
    more = asyncio.Event()

    async def message() -> AsyncGenerator[str]:
        yield "It is raining. Take "
        await more.wait()
        yield "an umbrella.</sad>"

    request = TTSAudioRequest("en", dict(entity.default_options), message())
    async with asyncio.timeout(5):
        audio = await entity.async_stream_tts_audio(request)
        assert await anext(audio.data_gen)
        more.set()
        with pytest.raises(HomeAssistantError, match="may have been charged") as error:
            await anext(audio.data_gen)
    assert error.value.translation_key == "wrong_tag_late"
    assert error.value.translation_placeholders == {"tag": "</sad>"}
    assert len(api.mock_calls) == 1


async def test_change_to_stereo_is_refused(
    hass: HomeAssistant, loaded: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One WAV cannot have both."""
    answers = [(PCM, 1), (PCM, 2)] + [(PCM, 1)] * 9

    async def answer(*_: str) -> tuple[bytes, int]:
        return answers.pop(0)

    monkeypatch.setattr(entity_of(hass)._client, "speak", answer)
    with pytest.raises(HomeAssistantError, match="between mono and stereo"):
        await speak(hass, "The kettle is on and the tea is nearly ready. " * 10)


async def test_audio_keeps_its_order(
    hass: HomeAssistant, loaded: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every part once, as it came."""
    parts = [bytes([number]) * 960 for number in range(1, 9)]
    answers = iter(parts)

    async def answer(*_: str) -> tuple[bytes, int]:
        return next(answers), 1

    monkeypatch.setattr(entity_of(hass)._client, "speak", answer)
    audio = await speak(hass, "The kettle is on and the tea is nearly ready. " * 20)
    spoken = len(parts) - len(list(answers))
    assert spoken > 2
    assert audio[44:] == b"".join(parts[:spoken])


def test_voice_by_id_wins() -> None:
    """A voice can have the ID of another one as its name."""
    names = {"voice-1": "voice-2", "voice-2": "Miharu"}
    assert [_id_of(value, names) for value in ("voice-2", "VOICE-2", "miharu", "new")] == [
        "voice-2",
        "voice-1",
        "voice-2",
        "new",
    ]
