"""Intégration Home Assistant pour la clé USB edisio."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_AREA,
    CONF_DEVICES,
    CONF_PORT,
    CONF_POLL_INTERVAL,
    ACK_TIMEOUT,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    TX_GUARD,
)
from .entity import MODELS
from .hub import DeviceConfig, EdisioHub
from .pyedisio import EdisioClient, open_serial
from .migration import CONF_LEGACY_ENTRY, async_migrate_legacy
from .probe import async_probe, estimate_seconds, summary_markdown, variants

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.LIGHT, Platform.EVENT, Platform.SENSOR, Platform.BINARY_SENSOR]
CONNECT_TIMEOUT = 10  # secondes
# Clé figée : relance automatique (rechargement + impulsion DTR/RTS) au plus une fois par période
RECOVERY_MIN_INTERVAL = 1800  # secondes
ISSUE_DONGLE_FROZEN = "dongle_frozen"


@dataclass
class EdisioRuntime:
    hub: EdisioHub
    signature: tuple


type EdisioConfigEntry = ConfigEntry[EdisioRuntime]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_PROBE = "probe_custom"
SERVICE_STOP_PROBE = "stop_probe"
PROBE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional("data_from", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional("data_to", default=255): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional("data_length", default=1): vol.All(vol.Coerce(int), vol.In((0, 1, 2))),
        vol.Optional("second_byte", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional("channel", default=1): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional("repeats", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=5)),
        vol.Optional("wait", default=1.2): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=5)),
        vol.Optional("pause", default=0.3): vol.All(vol.Coerce(float), vol.Range(min=0, max=10)),
        vol.Optional("note", default=""): str,
    }
)
PROBE_NOTIFICATION = "edisio_probe"


SERVICE_REFRESH = "refresh"
REFRESH_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_ids})


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Enregistre les services (une fois pour toute l'intégration)."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_PROBE,
        _async_start_probe,
        schema=PROBE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_STOP_PROBE, _async_stop_probe)
    hass.services.async_register(
        DOMAIN,
        SERVICE_REFRESH,
        _async_refresh,
        schema=REFRESH_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


def _edisio_light(hass: HomeAssistant, entity_id: str):
    """(entrée du registre, hub) d'une lumière edisio chargée, sinon ServiceValidationError."""
    item = er.async_get(hass).async_get(entity_id)
    if item is None or item.platform != DOMAIN or item.domain != "light":
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_an_edisio_light",
            translation_placeholders={"entity_id": entity_id},
        )
    entry = hass.config_entries.async_get_entry(item.config_entry_id)
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_loaded")
    return item, runtime.hub


async def _async_refresh(call: ServiceCall) -> dict:
    """Interroge chaque lumière demandée, l'une après l'autre ; résultat par entité."""
    targets = [_edisio_light(call.hass, entity_id) for entity_id in call.data[ATTR_ENTITY_ID]]
    result = {}
    for item, hub in targets:
        if not hub.connected:
            result[item.entity_id] = {"read": False, "error": "clé déconnectée"}
            continue
        read = await hub.async_refresh_one(item.unique_id)
        state = hub.states[item.unique_id]
        result[item.entity_id] = {
            "read": read,
            "is_on": state.is_on,
            "brightness": state.brightness,
            "available": state.available,
        }
    return result


def _probe_state(hass: HomeAssistant) -> dict:
    return hass.data.setdefault(DOMAIN, {}).setdefault("probe", {"task": None, "stop": False})


async def _async_start_probe(call: ServiceCall) -> dict:
    """Lance la sonde READ_CUSTOM en arrière-plan (plusieurs minutes) ; le compte rendu arrive
    par une notification persistante, le journal et un fichier JSON dans le dossier de config."""
    hass = call.hass
    item, hub = _edisio_light(hass, call.data[ATTR_ENTITY_ID])
    state = _probe_state(hass)
    if state["task"] is not None and not state["task"].done():
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="probe_running")
    data = call.data
    try:
        count = len(variants(data["data_from"], data["data_to"], data["data_length"], data["second_byte"]))
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_probe",
            translation_placeholders={"error": str(err)},
        ) from err
    estimate = estimate_seconds(count, data["repeats"], data["wait"], data["pause"])
    state["stop"] = False

    async def run() -> None:
        try:
            report = await async_probe(
                hub,
                item.unique_id,
                data_from=data["data_from"],
                data_to=data["data_to"],
                length=data["data_length"],
                second_byte=data["second_byte"],
                channel=data["channel"],
                repeats=data["repeats"],
                wait=data["wait"],
                pause=data["pause"],
                note=data["note"],
                should_stop=lambda: state["stop"],
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("sonde edisio en erreur")
            return
        report["entity_id"] = item.entity_id
        path = await hass.async_add_executor_job(_save_report, hass, report)
        _LOGGER.info("sonde edisio terminée (%s) : %s", path, json.dumps(report["summary"]))
        message = summary_markdown(report) + (f"\n\nCompte rendu complet : `{path}`" if path else "")
        persistent_notification.async_create(
            hass, message, title="Sonde des paramètres edisio", notification_id=PROBE_NOTIFICATION
        )

    state["task"] = hass.async_create_background_task(run(), "edisio_probe")
    return {"started": True, "sends": count * data["repeats"], "estimated_minutes": round(estimate / 60, 1)}


async def _async_stop_probe(call: ServiceCall) -> None:
    _probe_state(call.hass)["stop"] = True


def _save_report(hass: HomeAssistant, report: dict) -> str | None:
    """Écrit le compte rendu dans le dossier de configuration ; None si impossible."""
    try:
        path = hass.config.path(f"edisio_probe_{time.strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "w", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("compte rendu de sonde non enregistré")
        return None
    return path


def options_signature(options) -> tuple:
    """Ce qui impose de recharger l'intégration : les canaux découverts en cours de route
    n'en font pas partie, le nombre de boutons choisi si."""
    devices = tuple(
        sorted(
            (d["pid"], d["name"], d["kind"], d.get("buttons", 0), c.links, c.dimming, c.timer)
            for d in options.get(CONF_DEVICES, [])
            for c in (DeviceConfig.from_dict(d),)
        )
    )
    return (options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL), devices)


async def async_setup_entry(hass: HomeAssistant, entry: EdisioConfigEntry) -> bool:
    legacy_id = entry.data.get(CONF_LEGACY_ENTRY)
    if legacy_id:
        # reprise de l'ancienne version, avant d'ouvrir le port qu'elle occupait peut-être
        await async_migrate_legacy(hass, entry, legacy_id)
        hass.config_entries.async_update_entry(
            entry, data={k: v for k, v in entry.data.items() if k != CONF_LEGACY_ENTRY}
        )
    port = entry.data[CONF_PORT]
    recovery = _recovery_data(hass)
    pulse = entry.entry_id in recovery["pulse"]
    recovery["pulse"].discard(entry.entry_id)
    if pulse:
        _LOGGER.warning("relance de la clé edisio : réouverture du port avec impulsion DTR/RTS")
    try:
        reader, writer = await asyncio.wait_for(
            open_serial(port, pulse_lines=pulse), CONNECT_TIMEOUT
        )
    except (OSError, TimeoutError, ImportError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"port": port},
        ) from err

    devices = [DeviceConfig.from_dict(d) for d in entry.options.get(CONF_DEVICES, [])]
    client = EdisioClient(reader, writer, ack_timeout=ACK_TIMEOUT, tx_guard=TX_GUARD)
    await client.start()
    hub = EdisioHub(
        client,
        devices,
        poll_interval=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
    )
    # Liaison perdue (clé débranchée) : recharger l'entrée, Home Assistant réessaiera.
    hub.on_connection_lost = lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
    hub.add_dongle_listener(lambda ok: _dongle_state_changed(hass, entry, ok))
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

    _apply_new_device_areas(hass, entry, registry)

    keep = {d.pid for d in devices} | {entry.entry_id}
    for device_entry in dr.async_entries_for_config_entry(registry, entry.entry_id):
        owned = {ident[1] for ident in device_entry.identifiers if ident[0] == DOMAIN}
        if owned and not owned & keep:
            registry.async_remove_device(device_entry.id)


def _recovery_data(hass: HomeAssistant) -> dict:
    data = hass.data.setdefault(DOMAIN, {})
    return data.setdefault("recovery", {"last": {}, "pulse": set()})


@callback
def _dongle_state_changed(hass: HomeAssistant, entry: EdisioConfigEntry, ok: bool) -> None:
    """Clé figée : alerte dans Réparations et, au plus une fois par période, relance."""
    issue_id = f"{ISSUE_DONGLE_FROZEN}_{entry.entry_id}"
    if ok:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_DONGLE_FROZEN,
        translation_placeholders={"port": entry.data[CONF_PORT]},
    )
    recovery = _recovery_data(hass)
    now = time.monotonic()
    last = recovery["last"].get(entry.entry_id)
    if last is not None and now - last < RECOVERY_MIN_INTERVAL:
        _LOGGER.warning(
            "clé edisio toujours figée après une relance : débranchez-la puis rebranchez-la"
        )
        return
    recovery["last"][entry.entry_id] = now
    recovery["pulse"].add(entry.entry_id)
    hass.config_entries.async_schedule_reload(entry.entry_id)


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


def _apply_new_device_areas(
    hass: HomeAssistant, entry: EdisioConfigEntry, registry: dr.DeviceRegistry
) -> None:
    """Place dans leur pièce les appareils qui viennent d'être ajoutés, une seule fois :
    la pièce est ensuite retirée de la configuration, et un changement fait dans Home
    Assistant n'est jamais écrasé."""
    pending = {
        d["pid"]: d[CONF_AREA] for d in entry.options.get(CONF_DEVICES, []) if d.get(CONF_AREA)
    }
    if not pending:
        return
    areas = ar.async_get(hass)
    for pid, area_id in pending.items():
        device_entry = registry.async_get_device(identifiers={(DOMAIN, pid)})
        if device_entry is None:
            continue
        if areas.async_get_area(area_id) is None:
            _LOGGER.warning("pièce choisie pour %s introuvable : appareil laissé sans pièce", pid)
            continue
        registry.async_update_device(device_entry.id, area_id=area_id)
    devices = [
        {k: v for k, v in d.items() if k != CONF_AREA} for d in entry.options.get(CONF_DEVICES, [])
    ]
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_DEVICES: devices})
