"""Éléments communs aux entités edisio."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH
from .hub import DeviceConfig

_MODELS = {
    KIND_DIMMER: "Micro-module variateur",
    KIND_ON_OFF: "Micro-module on/off",
    KIND_SWITCH: "Interrupteur sans fil",
}


def device_info(entry_id: str, device: DeviceConfig) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, device.pid)},
        name=device.name,
        manufacturer="edisio",
        model=_MODELS.get(device.kind),
        serial_number=device.pid,
        via_device=(DOMAIN, entry_id),
    )
