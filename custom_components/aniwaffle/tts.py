"""Text-to-speech with the voices of Aniwaffle."""

from collections.abc import AsyncGenerator
import struct
from typing import Any

from homeassistant.components.tts import (
    ATTR_VOICE,
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
    Voice,
)
from homeassistant.const import CONF_MODEL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AniwaffleConfigEntry
from .api import SAMPLE_RATE, AniwaffleAuthError, AniwaffleError
from .const import CONF_VOICE, DOMAIN, LANGUAGES
from .text import async_requests

PARALLEL_UPDATES = 0

# Refusals the user has to act on: credits, access, and a voice that is gone.
_USER_ACTION_STATUS = (402, 403)
_USER_ACTION_CODES = ("invalid_voice",)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AniwaffleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the text-to-speech entity."""
    async_add_entities([AniwaffleTTSEntity(hass, entry)])


class AniwaffleTTSEntity(TextToSpeechEntity):
    """Speaks with the voice chosen in the options, or with one named in the request."""

    _attr_supported_languages = LANGUAGES
    _attr_supported_options = [ATTR_VOICE, CONF_MODEL]
    # The name of an engine is required, and is what the voice assistant's menu shows.
    _attr_name = "Aniwaffle"

    def __init__(self, hass: HomeAssistant, entry: AniwaffleConfigEntry) -> None:
        """Take the voice, the model and the language from the settings."""
        self._entry = entry
        self._client = entry.runtime_data.client
        self._catalog = entry.runtime_data.catalog
        self._issue_id = f"speech_refused_{entry.entry_id}"
        voice = entry.options[CONF_VOICE]
        model = entry.options[CONF_MODEL]

        language = hass.config.language.split("-")[0]
        self._attr_default_language = language if language in LANGUAGES else "en"
        # Part of the cache key, so another voice or model never plays old audio.
        self._attr_default_options = {ATTR_VOICE: voice, CONF_MODEL: model}
        # The Media page and the voice assistant start with the first voice of this list.
        self._voices = sorted(
            (Voice(id, name) for id, name in self._catalog.voices.items()),
            key=lambda item: item.voice_id != voice,
        )
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="Aniwaffle",
            model=self._catalog.models.get(model, model),
            name=entry.title,
        )

    @callback
    def async_get_supported_voices(self, language: str) -> list[Voice]:
        """Return every voice: all of them speak all languages."""
        return self._voices

    async def async_stream_tts_audio(self, request: TTSAudioRequest) -> TTSAudioResponse:
        """Speak a message that may still be being written."""
        audio = self._speak(request)
        # Wait for the first audio here, so an error is reported before anything plays.
        start = await anext(audio, None)
        if start is None:
            raise HomeAssistantError(
                "The message has no words to speak",
                translation_domain=DOMAIN,
                translation_key="no_text",
            )

        async def data() -> AsyncGenerator[bytes]:
            yield start
            async for pcm in audio:
                yield pcm

        return TTSAudioResponse("wav", data())

    async def _speak(self, request: TTSAudioRequest) -> AsyncGenerator[bytes]:
        voice = _id_of(request.options[ATTR_VOICE], self._catalog.voices)
        model = _id_of(request.options[CONF_MODEL], self._catalog.models)
        header = True
        async for text in async_requests(self.hass, request.message_gen):
            try:
                pcm, channels = await self._client.speak(text, voice, model)
            except AniwaffleError as err:
                self._report(err)
                raise HomeAssistantError(
                    f"Aniwaffle could not speak this message: {err}",
                    translation_domain=DOMAIN,
                    translation_key="speech_failed",
                    translation_placeholders={"detail": str(err)},
                ) from err
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
            yield _wav_header(channels) + pcm if header else pcm
            header = False

    @callback
    def _report(self, err: AniwaffleError) -> None:
        """Tell the user about a refusal only they can solve."""
        if isinstance(err, AniwaffleAuthError):
            self._entry.async_start_reauth(self.hass)
        elif err.status in _USER_ACTION_STATUS or err.code in _USER_ACTION_CODES:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="speech_refused",
                translation_placeholders={"detail": str(err)},
            )


def _id_of(value: Any, names: dict[str, str]) -> str:
    """Return the ID for an ID or a name, so an automation can say Miharu."""
    wanted = str(value).casefold()
    return next((id for id, name in names.items() if name.casefold() == wanted), str(value))


def _wav_header(channels: int) -> bytes:
    """Return the header of a WAV stream of unknown length."""
    unknown = 0xFFFFFFFF
    frame = channels * 2
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        *(b"RIFF", unknown, b"WAVE", b"fmt ", 16, 1, channels),
        *(SAMPLE_RATE, SAMPLE_RATE * frame, frame, 16, b"data", unknown),
    )
