"""Set up Aniwaffle: an API key, then a model and a voice by name."""

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_MODEL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import AniwaffleConfigEntry
from .api import (
    AniwaffleAuthError,
    AniwaffleConnectionError,
    AniwaffleError,
    Catalog,
    async_create_client,
)
from .const import CONF_VOICE, DEFAULT_MODEL, DEFAULT_VOICE, DOMAIN, KEYS_URL

KEY_SCHEMA = vol.Schema(
    {vol.Required(CONF_API_KEY): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
)


async def _load(hass: HomeAssistant, api_key: str) -> tuple[Catalog | None, dict[str, str], str]:
    """Return the catalog, or the errors of the form and the detail of the API."""
    client = await async_create_client(hass, api_key)
    try:
        catalog = await client.catalog()
    except AniwaffleAuthError as err:
        return None, {CONF_API_KEY: "invalid_auth"}, str(err)
    except AniwaffleConnectionError as err:
        return None, {"base": "cannot_connect"}, str(err)
    except AniwaffleError as err:
        return None, {"base": "api_error"}, str(err)
    if not catalog.voices or not catalog.models:
        return None, {"base": "no_models" if catalog.voices else "no_voices"}, ""
    return catalog, {}, ""


def _speech_schema(catalog: Catalog, options: Mapping[str, Any]) -> vol.Schema:
    """Return the form to choose a model and a voice, with what is chosen now."""

    def select(names: dict[str, str], *preferred: str | None) -> tuple[str, SelectSelector]:
        default = next((id for id in preferred if id in names), next(iter(names)))
        choices = [SelectOptionDict(value=id, label=name) for id, name in names.items()]
        return default, SelectSelector(
            SelectSelectorConfig(options=choices, mode=SelectSelectorMode.DROPDOWN)
        )

    model, models = select(catalog.models, options.get(CONF_MODEL), DEFAULT_MODEL)
    voice, voices = select(catalog.voices, options.get(CONF_VOICE), DEFAULT_VOICE)
    return vol.Schema(
        {
            vol.Required(CONF_VOICE, default=voice): voices,
            vol.Required(CONF_MODEL, default=model): models,
        }
    )


class AniwaffleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add Aniwaffle, or replace its API key."""

    VERSION = 1

    def __init__(self) -> None:
        """Start without a key."""
        self._api_key = ""
        self._catalog: Catalog | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the API key."""
        return await self._async_step_key("user", user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start again after the API key was refused."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        return await self._async_step_key("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the API key."""
        return await self._async_step_key("reconfigure", user_input)

    async def _async_step_key(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            if step_id != "reauth_confirm":
                self._async_abort_entries_match({CONF_API_KEY: api_key})
            catalog, errors, detail = await _load(self.hass, api_key)
            if catalog is not None:
                if step_id == "user":
                    self._api_key = api_key
                    self._catalog = catalog
                    return await self.async_step_speech()
                entry = (
                    self._get_reauth_entry()
                    if self.source == SOURCE_REAUTH
                    else self._get_reconfigure_entry()
                )
                return self.async_update_reload_and_abort(entry, data={CONF_API_KEY: api_key})
        return self.async_show_form(
            step_id=step_id,
            data_schema=KEY_SCHEMA,
            errors=errors,
            description_placeholders={"keys_url": KEYS_URL, "detail": detail},
        )

    async def async_step_speech(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the voice and the model."""
        assert self._catalog is not None
        if user_input is not None:
            return self.async_create_entry(
                title="Aniwaffle",
                data={CONF_API_KEY: self._api_key},
                options=user_input,
            )
        return self.async_show_form(step_id="speech", data_schema=_speech_schema(self._catalog, {}))

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: AniwaffleConfigEntry,
    ) -> AniwaffleOptionsFlow:
        """Return the flow to change the voice and the model."""
        return AniwaffleOptionsFlow()


class AniwaffleOptionsFlow(OptionsFlowWithReload):
    """Change the voice and the model."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the current voices of the workspace, with the chosen one selected."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        entry = self.config_entry
        catalog, errors, detail = await _load(self.hass, entry.data[CONF_API_KEY])
        if catalog is None:
            return self.async_abort(
                reason=next(iter(errors.values())),
                description_placeholders={"detail": detail},
            )
        return self.async_show_form(
            step_id="init", data_schema=_speech_schema(catalog, entry.options)
        )
