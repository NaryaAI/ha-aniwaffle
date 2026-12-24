"""Setting up through the UI."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.aniwaffle.api import API_URL
from custom_components.aniwaffle.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

REFUSED = {"code": "unauthorized", "retryable": False, "detail": "Invalid API key or token."}


async def test_setup(hass: HomeAssistant, api: AiohttpClientMocker) -> None:
    """A key, then Kohana and Flash are preselected."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert flow["step_id"] == "user" and not flow["errors"]
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"api_key": " awp_test "}
    )
    assert flow["step_id"] == "speech"
    voices = next(field for name, field in flow["data_schema"].schema.items() if name == "voice")
    assert [option["label"] for option in voices.config["options"]] == [
        "Daigo",
        "Kohana",
        "Mia (00000001)",
        "Mia (00000002)",
    ]
    assert flow["data_schema"]({}) == {
        "voice": "builtin_voice_068",
        "model": "waffle:0.1-flash-preview",
    }
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert flow["data"] == {"api_key": "awp_test"}
    assert flow["options"] == {"voice": "builtin_voice_068", "model": "waffle:0.1-flash-preview"}
    assert hass.states.get("tts.aniwaffle")


@pytest.mark.parametrize(
    ("answer", "errors", "detail"),
    [
        (
            {"status": 401, "json": REFUSED},
            {"api_key": "invalid_auth"},
            "Invalid API key or token.",
        ),
        ({"exc": TimeoutError()}, {"base": "cannot_connect"}, "TimeoutError"),
        (
            {"status": 402, "json": {"detail": "No credits left."}},
            {"base": "api_error"},
            "No credits left.",
        ),
        ({"status": 502, "text": "<html>secret page</html>"}, {"base": "api_error"}, "HTTP 502"),
        ({"json": {"voices": []}}, {"base": "no_voices"}, ""),
        ({"json": {"voices": {"id": "x"}}}, {"base": "api_error"}, "cannot be read"),
        ({"text": "[" * 100000}, {"base": "api_error"}, "cannot be read"),
    ],
)
async def test_errors_and_second_try(
    hass: HomeAssistant, api: AiohttpClientMocker, answer: dict, errors: dict, detail: str
) -> None:
    """The form says what is wrong and lets the user try again."""
    models = api._mocks[1]
    api.clear_requests()
    api.get(f"{API_URL}/voices", **answer)
    api._mocks.append(models)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data={"api_key": "awp_test"}
    )
    assert flow["errors"] == errors
    assert detail in flow["description_placeholders"]["detail"]
    assert "<html>" not in flow["description_placeholders"]["detail"]


async def test_no_models(hass: HomeAssistant, api: AiohttpClientMocker) -> None:
    """The form does not blame the voices."""
    voices = api._mocks[0]
    api.clear_requests()
    api._mocks.append(voices)
    api.get(f"{API_URL}/models", json={"models": [{"id": "a b"}]})
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data={"api_key": "awp_test"}
    )
    assert flow["errors"] == {"base": "no_models"}


@pytest.mark.parametrize("key", ["awp_te st", "awp_te\nst", "awp_キー"])
async def test_key_that_cannot_be_sent(
    hass: HomeAssistant, api: AiohttpClientMocker, key: str
) -> None:
    """It is refused before a request, and appears nowhere."""
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data={"api_key": key}
    )
    assert flow["errors"] == {"api_key": "invalid_auth"}
    assert "awp_" not in str(flow["description_placeholders"])
    assert not api.mock_calls


async def test_key_field_is_hidden(hass: HomeAssistant) -> None:
    """Nobody reads the key over the shoulder."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    (field,) = flow["data_schema"].schema.values()
    assert field.config["type"] == "password"


async def test_second_try(
    hass: HomeAssistant, api: AiohttpClientMocker, entry: MockConfigEntry
) -> None:
    """The same key cannot be added twice, another one can."""
    entry.add_to_hass(hass)
    for key, result in (("awp_test", FlowResultType.ABORT), ("awp_other", FlowResultType.FORM)):
        flow = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}, data={"api_key": key}
        )
        assert flow["type"] is result


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_new_key(
    hass: HomeAssistant, api: AiohttpClientMocker, entry: MockConfigEntry, source: str
) -> None:
    """A new key replaces the old one and keeps the voice."""
    entry.add_to_hass(hass)
    flow = await getattr(entry, f"start_{source}_flow")(hass)
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"api_key": "awp_new"})
    await hass.async_block_till_done()
    assert flow["reason"] == f"{source}_successful"
    assert entry.data == {"api_key": "awp_new"}
    assert entry.options["voice"] == "clone-00000001"


async def test_options(
    hass: HomeAssistant, api: AiohttpClientMocker, entry: MockConfigEntry
) -> None:
    """The current voice is selected, and a new one is used at once."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["data_schema"]({})["voice"] == "clone-00000001"
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {"voice": "builtin_voice_056"}
    )
    await hass.async_block_till_done()
    entity = hass.data["entity_components"]["tts"].get_entity("tts.aniwaffle")
    assert entity.async_get_supported_voices("en")[0].name == "Daigo"
    assert entity.default_options["voice"] == "builtin_voice_056"


async def test_options_with_refused_key(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry
) -> None:
    """Without a working key there is nothing to choose from."""
    entry.add_to_hass(hass)
    for name in ("voices", "models"):
        aioclient_mock.get(f"{API_URL}/{name}", status=401, json=REFUSED)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.ABORT and flow["reason"] == "invalid_auth"
