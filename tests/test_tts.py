"""Speaking, and what the user sees when it fails."""

import io
import json
from pathlib import Path
import wave

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.aniwaffle.api import API_URL
from custom_components.aniwaffle.const import DOMAIN
from homeassistant.components.tts import async_create_stream
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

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
    api.post(TTS, content=PCM, headers={"X-Audio-Channels": "1"})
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
    api.post(TTS, content=PCM)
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
    assert entity.supported_languages == ["en", "ja", "ko", "zh"]


async def test_voice_and_model_by_name(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """A single message can use another voice, and stereo stays stereo."""
    api.post(TTS, content=PCM, headers={"X-Audio-Channels": "2"})
    audio = await speak(hass, "Hello there.", voice="kohana", model="Stereo")
    body = api.mock_calls[0][2]
    assert (body["voice_id"], body["model"]) == ("builtin_voice_068", "waffle:0.1-stereo-preview")
    assert audio[22] == 2


async def test_long_text_is_one_stream(
    hass: HomeAssistant, api: AiohttpClientMocker, loaded: MockConfigEntry
) -> None:
    """Several requests, one header."""
    api.post(TTS, content=PCM)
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
    with pytest.raises(HomeAssistantError, match=r"Do this. \(request rq_1\)"):
        await speak(hass, "Hello there.")
    await hass.async_block_till_done()
    assert "Do this." in caplog.text and "awp_test" not in caplog.text
    assert len(api.mock_calls) == 1
    issues = ir.async_get(hass).issues
    issue = issues.get((DOMAIN, f"speech_refused_{loaded.entry_id}"))
    assert bool(issue) is creates_issue

    api.clear_requests()
    api.post(TTS, content=PCM)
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


async def test_unload(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """Removing the integration leaves nothing running."""
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert loaded.state is ConfigEntryState.NOT_LOADED
