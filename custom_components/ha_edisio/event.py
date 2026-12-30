"""Boutons des interrupteurs edisio : une entité événement par bouton."""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EdisioConfigEntry
from .const import BUTTON_EVENT_TYPES, KIND_SWITCH
from .entity import device_info
from .hub import DeviceConfig, EdisioHub
from .pyedisio import mode2_role


async def async_setup_entry(
    hass: HomeAssistant, entry: EdisioConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data.hub
    _prune_removed_buttons(hass, entry, hub)
    known: set[tuple[str, int]] = set()
    entities = []
    for device in list(hub.devices.values()):
        if device.kind == KIND_SWITCH:
            for channel in device.channels:
                known.add((device.pid, channel))
                entities.append(EdisioButtonEvent(hub, device, channel))
    async_add_entities(entities)

    @callback
    def _new_channel(pid: str, channel: int) -> None:
        """Appui sur un canal hors de la disposition choisie (mauvais nombre de boutons ?) :
        son entité est créée, mais ce tout premier appui n'est pas rapporté."""
        if (pid, channel) in known:
            return
        known.add((pid, channel))
        async_add_entities([EdisioButtonEvent(hub, hub.devices[pid], channel)])

    entry.async_on_unload(hub.add_channel_listener(_new_channel))


def _prune_removed_buttons(hass: HomeAssistant, entry: EdisioConfigEntry, hub: EdisioHub) -> None:
    """Supprime les entités des boutons qui ne sont plus dans la configuration."""
    wanted = {
        f"{d.pid}_{channel}"
        for d in hub.devices.values()
        if d.kind == KIND_SWITCH
        for channel in d.channels
    }
    registry = er.async_get(hass)
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if item.domain == "event" and item.unique_id not in wanted:
            registry.async_remove(item.entity_id)


class EdisioButtonEvent(EventEntity):
    _attr_has_entity_name = True
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = BUTTON_EVENT_TYPES
    _attr_translation_key = "button"
    _attr_should_poll = False

    def __init__(self, hub: EdisioHub, device: DeviceConfig, channel: int) -> None:
        self._hub = hub
        self._pid = device.pid
        self._channel = channel
        self._attr_unique_id = f"{device.pid}_{channel}"
        self._attr_translation_placeholders = {"channel": str(channel)}
        # rôle du canal si l'interrupteur est en mode on/off : "on", "off" ou None (TOGGLE seul)
        # lumières relues après un appui (la configuration recharge l'intégration si elle change)
        linked = [
            hub.devices[p].name if p in hub.devices else p for p in device.targets_for(channel)
        ]
        self._attr_extra_state_attributes = {
            "channel": channel,
            "mode2_role": mode2_role(channel),
            "linked_lights": linked,
        }
        self._attr_device_info = device_info(device)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._hub.add_button_listener(self._handle_button))

    @callback
    def _handle_button(self, pid: str, channel: int, event_type: str, attributes: dict) -> None:
        if pid != self._pid or channel != self._channel:
            return
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()
