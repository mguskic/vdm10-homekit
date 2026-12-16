"""Einrichtungs- und Optionsdialog."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from pyhap.util import generate_pincode

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    CONF_CAMERA_ENTITY,
    CONF_DOORBELL_ENTITY,
    CONF_MAX_FPS,
    CONF_MAX_HEIGHT,
    CONF_MAX_WIDTH,
    CONF_NAME,
    CONF_PIN,
    CONF_PORT,
    CONF_STREAM_ADDRESS,
    CONF_TALK_GATE,
    CONF_TALK_THRESHOLD,
    CONF_VIDEO_MODE,
    DEFAULT_MAX_FPS,
    DEFAULT_MAX_HEIGHT,
    DEFAULT_MAX_WIDTH,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_TALK_GATE,
    DEFAULT_TALK_THRESHOLD,
    DEFAULT_VIDEO_MODE,
    DOMAIN,
    HIKCONNECT_DOMAIN,
    TALK_GATES,
    VIDEO_MODES,
)


def _camera_selector() -> selector.EntitySelector:
    return selector.EntitySelector(
        selector.EntitySelectorConfig(domain="camera", integration=HIKCONNECT_DOMAIN)
    )


def _doorbell_selector() -> selector.EntitySelector:
    return selector.EntitySelector(
        selector.EntitySelectorConfig(domain="event", integration=HIKCONNECT_DOMAIN)
    )


def _dropdown(values: tuple[str, ...], key: str) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=list(values), translation_key=key, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


def _number(minimum: int, maximum: int, step: int = 1) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
        )
    )


class Vdm10ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Einrichtung über die Oberfläche (Einstellungen -> Geräte & Dienste)."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            camera = user_input[CONF_CAMERA_ENTITY]
            registry = er.async_get(self.hass)
            entry = registry.async_get(camera)
            port = int(user_input[CONF_PORT])
            if entry is None or entry.platform != HIKCONNECT_DOMAIN:
                errors[CONF_CAMERA_ENTITY] = "not_hikconnect"
            elif any(
                int(e.data.get(CONF_PORT, 0)) == port for e in self._async_current_entries()
            ):
                errors[CONF_PORT] = "port_in_use"
            else:
                await self.async_set_unique_id(camera)
                self._abort_if_unique_id_configured()
                data = {**user_input, CONF_PORT: port, CONF_PIN: generate_pincode().decode()}
                if not data.get(CONF_DOORBELL_ENTITY):
                    data.pop(CONF_DOORBELL_ENTITY, None)
                return self.async_create_entry(title=user_input[CONF_NAME], data=data)

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                vol.Required(CONF_CAMERA_ENTITY): _camera_selector(),
                vol.Optional(CONF_DOORBELL_ENTITY): _doorbell_selector(),
                vol.Required(CONF_PORT, default=DEFAULT_PORT): _number(1025, 65535),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> Vdm10OptionsFlow:
        return Vdm10OptionsFlow()


class Vdm10OptionsFlow(OptionsFlow):
    """Feineinstellungen. Änderungen laden die Integration neu."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            data = dict(user_input)
            for key in (CONF_DOORBELL_ENTITY, CONF_STREAM_ADDRESS):
                if not data.get(key):
                    data.pop(key, None)
            for key in (CONF_MAX_WIDTH, CONF_MAX_HEIGHT, CONF_MAX_FPS, CONF_TALK_THRESHOLD):
                data[key] = int(data[key])
            return self.async_create_entry(data=data)

        current = {**self.config_entry.data, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Optional(CONF_DOORBELL_ENTITY): _doorbell_selector(),
                vol.Required(CONF_VIDEO_MODE, default=DEFAULT_VIDEO_MODE): _dropdown(
                    VIDEO_MODES, CONF_VIDEO_MODE
                ),
                vol.Required(CONF_MAX_WIDTH, default=DEFAULT_MAX_WIDTH): _number(320, 1920),
                vol.Required(CONF_MAX_HEIGHT, default=DEFAULT_MAX_HEIGHT): _number(180, 1200),
                vol.Required(CONF_MAX_FPS, default=DEFAULT_MAX_FPS): _number(5, 30),
                vol.Optional(CONF_STREAM_ADDRESS): str,
                vol.Required(CONF_TALK_GATE, default=DEFAULT_TALK_GATE): _dropdown(
                    TALK_GATES, CONF_TALK_GATE
                ),
                vol.Required(CONF_TALK_THRESHOLD, default=DEFAULT_TALK_THRESHOLD): _number(
                    50, 5000, 10
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, current),
        )
