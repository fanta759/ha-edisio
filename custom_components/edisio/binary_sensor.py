"""État de la clé USB : « problème » quand elle n'acquitte plus rien (clé figée)."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EdisioConfigEntry
from .const import DOMAIN
from .hub import EdisioHub


async def async_setup_entry(
    hass: HomeAssistant, entry: EdisioConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([EdisioDongleProblem(entry.runtime_data.hub, entry.entry_id)])


class EdisioDongleProblem(BinarySensorEntity):
    """Activé quand la clé ne répond plus ; sert aussi de déclencheur d'automatisation
    (par exemple couper puis rétablir l'alimentation du port USB)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "dongle_problem"

    def __init__(self, hub: EdisioHub, entry_id: str) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry_id}_dongle_problem"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry_id)})

    @property
    def is_on(self) -> bool | None:
        if self._hub.dongle_ok is None:
            return None  # pas encore d'échange avec la clé
        return not self._hub.dongle_ok

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._hub.add_dongle_listener(self._handle_dongle))

    @callback
    def _handle_dongle(self, ok: bool) -> None:
        self.async_write_ha_state()
