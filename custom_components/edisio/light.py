"""Lumières edisio : micro-modules on/off et variateurs."""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EdisioConfigEntry
from .const import DOMAIN, LIGHT_KINDS
from .entity import device_info
from .hub import DeviceConfig, EdisioHub, LightState
from .pyedisio import EdisioError

PARALLEL_UPDATES = 1  # le dongle ne traite qu'une trame à la fois


async def async_setup_entry(
    hass: HomeAssistant, entry: EdisioConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data.hub
    async_add_entities(
        EdisioLight(hub, device)
        for device in hub.devices.values()
        if device.kind in LIGHT_KINDS
    )


class EdisioLight(LightEntity):
    _attr_has_entity_name = True
    _attr_name = None  # le nom de l'entité est celui de l'appareil
    _attr_should_poll = False

    def __init__(self, hub: EdisioHub, device: DeviceConfig) -> None:
        self._hub = hub
        self._pid = device.pid
        self._device_name = device.name
        self._dimmer = device.dimmable  # variateur au mode variateur coupé : allumé/éteint seulement
        self._attr_unique_id = device.pid
        mode = ColorMode.BRIGHTNESS if self._dimmer else ColorMode.ONOFF
        self._attr_supported_color_modes = {mode}
        self._attr_color_mode = mode
        self._attr_device_info = device_info(device)

    @property
    def _light_state(self) -> LightState:
        return self._hub.states[self._pid]

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._hub.add_light_listener(self._pid, self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._hub.connected and self._light_state.available

    @property
    def is_on(self) -> bool | None:
        return self._light_state.is_on

    @property
    def brightness(self) -> int | None:
        if self._dimmer and self._light_state.is_on:
            return self._light_state.brightness
        return None

    async def async_update(self) -> None:
        """Lecture forcée (homeassistant.update_entity) ; pas d'interrogation périodique par HA."""
        await self._hub.async_refresh_one(self._pid)

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS) if self._dimmer else None
        await self._run(self._hub.async_turn_on(self._pid, brightness))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._run(self._hub.async_turn_off(self._pid))

    async def _run(self, command) -> None:
        try:
            await command
        except EdisioError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"name": self._device_name, "error": str(err)},
            ) from err
