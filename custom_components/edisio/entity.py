"""Éléments communs aux entités edisio."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH
from .hub import DeviceConfig

MODELS = {
    KIND_DIMMER: "Micro-module variateur",
    KIND_ON_OFF: "Micro-module on/off",
    KIND_SWITCH: "Interrupteur sans fil",
}


def device_info(device: DeviceConfig) -> DeviceInfo:
    """Identification de l'appareil.

    Le rattachement à la clé USB n'est pas déclaré ici : le paramètre `via_device` est obsolète
    (retiré dans Home Assistant 2027.8). Les appareils sont créés une fois pour toutes dans
    `__init__.py`, avec `via_device_id`, avant que les entités ne les référencent.
    """
    return DeviceInfo(
        identifiers={(DOMAIN, device.pid)},
        name=device.name,
        manufacturer="edisio",
        model=MODELS.get(device.kind),
        serial_number=device.pid,
    )
