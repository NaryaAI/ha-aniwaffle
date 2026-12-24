"""Fixtures: Aniwaffle's answers, and a config entry."""

from pathlib import Path

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.aniwaffle.api import API_URL
from custom_components.aniwaffle.const import DOMAIN

WAFFLE = ["pcm_24000", "pcm_44100", "pcm_48000", "aac_44100_128"]
VOICES = [
    {"id": "other_provider", "name": "Brad", "output_formats": ["pcm_44100", "opus_48000_64"]},
    {"id": "other_provider_2", "name": "Bella", "output_formats": ["pcm_24000", "pcm_44100"]},
    {"name": "No ID"},
    {"id": "", "name": "Empty ID"},
    {"id": "a b", "name": "Space"},
    {"id": "x" * 201, "name": "Long ID"},
    {"id": "builtin_voice_056", "name": "Daigo", "output_formats": WAFFLE},
    {"id": "clone-00000001", "name": "Mia", "output_formats": WAFFLE},
    {"id": "clone-00000002", "name": "Mia", "output_formats": WAFFLE},
    {"id": "builtin_voice_068", "name": "Kohana", "output_formats": WAFFLE},
]
MONO = {
    "Content-Type": "audio/pcm;rate=48000;channels=1",
    "X-Audio-Format": "pcm_48000",
    "X-Audio-Channels": "1",
}
STEREO = {**MONO, "Content-Type": "audio/pcm;rate=48000;channels=2", "X-Audio-Channels": "2"}
MODELS = [
    {"id": "waffle:0.1-preview", "name": "Mono", "output_formats": WAFFLE},
    {"id": "waffle:0.1-flash-preview", "name": "Flash", "output_formats": WAFFLE},
    {"id": "waffle:0.1-stereo-preview", "name": "Stereo", "output_formats": WAFFLE[:3]},
]


@pytest.fixture(autouse=True)
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the audio cache of one test away from the next."""
    monkeypatch.setattr(
        "homeassistant.components.tts._init_tts_cache_dir", lambda *_: str(tmp_path)
    )


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Skip the pauses between attempts and record them."""
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr("custom_components.aniwaffle.api._pause", sleep)
    return pauses


@pytest.fixture
def api(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Answer the lists of voices and models."""
    aioclient_mock.get(f"{API_URL}/voices", json={"voices": VOICES})
    aioclient_mock.get(f"{API_URL}/models", json={"models": MODELS})
    return aioclient_mock


@pytest.fixture
def entry() -> MockConfigEntry:
    """Return a finished setup with the voice Mia."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Aniwaffle",
        data={"api_key": "awp_test"},
        options={"voice": "clone-00000001", "model": "waffle:0.1-flash-preview"},
    )
