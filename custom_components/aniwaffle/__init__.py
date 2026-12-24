"""The Aniwaffle text-to-speech integration."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import AniwaffleAuthError, AniwaffleClient, AniwaffleError, Catalog, async_create_client

PLATFORMS = [Platform.TTS]


@dataclass(frozen=True)
class AniwaffleData:
    """What the text-to-speech entity works with."""

    client: AniwaffleClient
    catalog: Catalog


type AniwaffleConfigEntry = ConfigEntry[AniwaffleData]


async def async_setup_entry(hass: HomeAssistant, entry: AniwaffleConfigEntry) -> bool:
    """Set up Aniwaffle from a config entry."""
    client = await async_create_client(hass, entry.data[CONF_API_KEY])
    try:
        catalog = await client.catalog()
    except AniwaffleAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except AniwaffleError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = AniwaffleData(client, catalog)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AniwaffleConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
