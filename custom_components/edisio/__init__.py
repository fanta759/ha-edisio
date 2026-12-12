"""Intégration Home Assistant pour la clé USB edisio."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_DEVICES,
    CONF_PORT,
    CONF_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    TX_GUARD,
)
from .entity import MODELS
from .hub import DeviceConfig, EdisioHub
from .pyedisio import EdisioClient, open_serial

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.LIGHT, Platform.EVENT, Platform.SENSOR]
CONNECT_TIMEOUT = 10  # secondes


@dataclass
class EdisioRuntime:
    hub: EdisioHub
    signature: tuple


type EdisioConfigEntry = ConfigEntry[EdisioRuntime]


def options_signature(options) -> tuple:
    """Ce qui impose de recharger l'intégration : les canaux découverts en cours de route
    n'en font pas partie, le nombre de boutons choisi si."""
    devices = tuple(
        sorted(
            (d["pid"], d["name"], d["kind"], d.get("buttons", 0))
            for d in options.get(CONF_DEVICES, [])
        )
    )
    return (options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL), devices)


async def async_setup_entry(hass: HomeAssistant, entry: EdisioConfigEntry) -> bool:
    port = entry.data[CONF_PORT]
    try:
        reader, writer = await asyncio.wait_for(open_serial(port), CONNECT_TIMEOUT)
    except (OSError, TimeoutError, ImportError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"port": port},
        ) from err

    devices = [DeviceConfig.from_dict(d) for d in entry.options.get(CONF_DEVICES, [])]
    client = EdisioClient(reader, writer, tx_guard=TX_GUARD)
    await client.start()
    hub = EdisioHub(
        client,
        devices,
        poll_interval=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
    )
    # Liaison perdue (clé débranchée) : recharger l'entrée, Home Assistant réessaiera.
    hub.on_connection_lost = lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
    hub.add_channel_listener(
        lambda pid, channel: _persist_channel(hass, entry, pid, channel)
    )

    try:
        _register_devices(hass, entry, devices)
        entry.runtime_data = EdisioRuntime(hub, options_signature(entry.options))
        await hub.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await hub.async_stop()
        await client.close()
        raise

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EdisioConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hub = entry.runtime_data.hub
        await hub.async_stop()
        await hub.client.close()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: EdisioConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Permet de supprimer un appareil depuis l'interface : il sort de la configuration."""
    pids = {ident[1] for ident in device_entry.identifiers if ident[0] == DOMAIN}
    if entry.entry_id in pids:
        return False  # la clé elle-même
    devices = [d for d in entry.options.get(CONF_DEVICES, []) if d["pid"] not in pids]
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_DEVICES: devices})
    return True


async def _async_update_listener(hass: HomeAssistant, entry: EdisioConfigEntry) -> None:
    if options_signature(entry.options) != entry.runtime_data.signature:
        await hass.config_entries.async_reload(entry.entry_id)


def _register_devices(
    hass: HomeAssistant, entry: EdisioConfigEntry, devices: list[DeviceConfig]
) -> None:
    """Crée la clé USB puis les appareils qui en dépendent, et retire les appareils supprimés."""
    registry = dr.async_get(hass)
    dongle = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer="edisio",
        name="Clé USB edisio",
        model="Clé USB",
    )
    for device in devices:
        details = {
            "config_entry_id": entry.entry_id,
            "identifiers": {(DOMAIN, device.pid)},
            "manufacturer": "edisio",
            "name": device.name,
            "model": MODELS.get(device.kind),
            "serial_number": device.pid,
        }
        try:
            registry.async_get_or_create(**details, via_device_id=dongle.id)
        except TypeError:  # Home Assistant ancien : seul le paramètre via_device existe
            registry.async_get_or_create(**details, via_device=(DOMAIN, entry.entry_id))

    keep = {d.pid for d in devices} | {entry.entry_id}
    for device_entry in dr.async_entries_for_config_entry(registry, entry.entry_id):
        owned = {ident[1] for ident in device_entry.identifiers if ident[0] == DOMAIN}
        if owned and not owned & keep:
            registry.async_remove_device(device_entry.id)


@callback
def _persist_channel(hass: HomeAssistant, entry: EdisioConfigEntry, pid: str, channel: int) -> None:
    """Mémorise un nouveau bouton pour retrouver son entité au redémarrage."""
    devices = [dict(d) for d in entry.options.get(CONF_DEVICES, [])]
    for device in devices:
        if device["pid"] == pid and channel not in device.get("channels", []):
            device["channels"] = sorted({*device.get("channels", []), channel})
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_DEVICES: devices}
            )
            return
