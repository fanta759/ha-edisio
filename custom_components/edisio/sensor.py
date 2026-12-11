"""Tension de la pile des interrupteurs (estimation, désactivée par défaut)."""
from __future__ import annotations

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfElectricPotential
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EdisioConfigEntry
from .const import KIND_SWITCH
from .entity import device_info
from .hub import DeviceConfig, EdisioHub


async def async_setup_entry(
    hass: HomeAssistant, entry: EdisioConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data.hub
    async_add_entities(
        EdisioBatteryVoltage(hub, entry.entry_id, device)
        for device in hub.devices.values()
        if device.kind == KIND_SWITCH
    )


class EdisioBatteryVoltage(RestoreSensor):
    """L'octet BL de la première trame d'un appui vaut ~30 : lu comme des dixièmes de volt.

    Cette interprétation n'est pas confirmée, d'où l'entité désactivée par défaut.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_suggested_display_precision = 1
    _attr_translation_key = "battery_voltage"

    def __init__(self, hub: EdisioHub, entry_id: str, device: DeviceConfig) -> None:
        self._hub = hub
        self._pid = device.pid
        self._attr_unique_id = f"{device.pid}_battery_voltage"
        self._attr_device_info = device_info(entry_id, device)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None:
            self._attr_native_value = last.native_value
        raw = self._hub.battery_raw.get(self._pid)
        if raw is not None:
            self._attr_native_value = round(raw / 10, 1)
        self.async_on_remove(self._hub.add_battery_listener(self._pid, self._handle_battery))

    @callback
    def _handle_battery(self, raw: int) -> None:
        self._attr_native_value = round(raw / 10, 1)
        self.async_write_ha_state()
