"""Text-to-speech with the voices of Aniwaffle."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
import struct
from typing import Any
from weakref import WeakSet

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

from . import AniwaffleConfigEntry, speech_issue_id
from .api import SAMPLE_RATE, AniwaffleAuthError, AniwaffleError
from .const import CONF_VOICE, DOMAIN, LANGUAGES
from .text import TagError, async_requests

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
        self._issue_id = speech_issue_id(entry)
        self._speeches: WeakSet[_Speech] = WeakSet()
        self._is_removed = False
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
        """Return every voice: all of them speak both languages."""
        return self._voices

    async def async_added_to_hass(self) -> None:
        """Speak again: a new entity ID removes the entity and adds it back."""
        await super().async_added_to_hass()
        self._is_removed = False

    async def async_will_remove_from_hass(self) -> None:
        """Stop speaking, so nothing uses the settings of an entry that is gone or changed."""
        self._is_removed = True
        await asyncio.gather(*(speech.stop() for speech in list(self._speeches)))

    async def async_stream_tts_audio(self, request: TTSAudioRequest) -> TTSAudioResponse:
        """Speak a message that may still be being written."""
        if self._is_removed:
            raise _stopped()
        speech = _Speech(self.hass, self._speak(request))
        self._speeches.add(speech)
        # Wait for the first audio here, so an error is reported before anything plays.
        try:
            start = await speech.next()
        except BaseException:
            await speech.close()
            raise
        if start is None:
            raise HomeAssistantError(
                "The message has no words to speak",
                translation_domain=DOMAIN,
                translation_key="no_text",
            )

        async def data() -> AsyncGenerator[bytes]:
            try:
                yield start
                while (pcm := await speech.next()) is not None:
                    yield pcm
            finally:
                await speech.close()

        return TTSAudioResponse("wav", data())

    async def _speak(self, request: TTSAudioRequest) -> AsyncGenerator[bytes]:
        voice = _id_of(request.options[ATTR_VOICE], self._catalog.voices)
        model = _id_of(request.options[CONF_MODEL], self._catalog.models)
        layout: int | None = None
        try:
            async with aclosing(async_requests(self.hass, request.message_gen)) as texts:
                async for text in texts:
                    pcm, channels = await self._client.speak(text, voice, model)
                    if layout is None:
                        pcm = _wav_header(channels) + pcm
                    elif channels != layout:
                        raise AniwaffleError("Aniwaffle changed between mono and stereo")
                    layout = channels
                    ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
                    yield pcm
        except TagError as err:
            raise HomeAssistantError(
                f"Aniwaffle could not speak this message: {err}",
                translation_domain=DOMAIN,
                translation_key=err.key,
                translation_placeholders=err.placeholders,
            ) from err
        except AniwaffleError as err:
            self._report(err)
            raise HomeAssistantError(
                f"Aniwaffle could not speak this message: {err}",
                translation_domain=DOMAIN,
                translation_key="speech_failed",
                translation_placeholders={"detail": str(err)},
            ) from err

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


class _Speech:
    """The audio of one message. Its entity can stop it at any time."""

    def __init__(self, hass: HomeAssistant, audio: AsyncGenerator[bytes]) -> None:
        self._hass = hass
        self._audio = audio
        self._step: asyncio.Task[bytes | None] | None = None
        self._is_stopped = False
        self._is_closed = False

    async def next(self) -> bytes | None:
        """Return the next audio, or None at the end."""
        if self._is_stopped:
            raise _stopped()
        # A task of our own, because the one that waits here belongs to Home Assistant.
        self._step = self._hass.async_create_background_task(self._advance(), "aniwaffle_speak")
        try:
            return await self._step
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if self._is_stopped and not (task and task.cancelling()):
                raise _stopped() from None
            raise

    async def stop(self) -> None:
        """Cancel the request that is running, and refuse to go on."""
        self._is_stopped = True
        if self._step and not self._step.done():
            self._step.cancel()
            await asyncio.wait([self._step])
        await self.close()

    async def close(self) -> None:
        """Release the message and the connection."""
        if not self._is_closed:
            self._is_closed = True
            await self._audio.aclose()

    async def _advance(self) -> bytes | None:
        return await anext(self._audio, None)


def _stopped() -> HomeAssistantError:
    return HomeAssistantError(
        "Aniwaffle was removed or its settings changed while it was speaking",
        translation_domain=DOMAIN,
        translation_key="stopped",
    )


def _id_of(value: Any, names: dict[str, str]) -> str:
    """Return the ID for an ID or a name, so an automation can say Miharu."""
    if value in names:
        return value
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
