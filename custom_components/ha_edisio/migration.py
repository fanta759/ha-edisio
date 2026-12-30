"""Reprise de la configuration de l'ancien domaine `edisio` (versions 0.1.x jusqu'à 0.1.11).

En ajoutant l'intégration `ha_edisio`, l'ancienne entrée de configuration (restée dans Home
Assistant, « intégration introuvable ») peut être reprise : mêmes réglages ; au démarrage, ses
appareils et ses entités sont transférés à la nouvelle entrée en gardant leurs identifiants
(`light.salon`…), leurs noms personnalisés et leur historique. L'ancienne entrée est ensuite
supprimée.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, LEGACY_DOMAIN

_LOGGER = logging.getLogger(__name__)

CONF_LEGACY_ENTRY = "legacy_entry_id"


def legacy_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """Anciennes entrées `edisio` encore présentes dans Home Assistant."""
    return hass.config_entries.async_entries(LEGACY_DOMAIN)


def _new_unique_id(unique_id: str, legacy_id: str, entry_id: str) -> str:
    """Les identifiants qui contiennent celui de l'entrée (capteur de la clé) suivent."""
    return entry_id + unique_id[len(legacy_id):] if unique_id.startswith(legacy_id) else unique_id


async def async_migrate_legacy(hass: HomeAssistant, entry: ConfigEntry, legacy_id: str) -> None:
    """Transfère appareils et entités de l'ancienne entrée, puis la supprime."""
    legacy = hass.config_entries.async_get_entry(legacy_id)
    if legacy is not None and legacy.state is ConfigEntryState.LOADED:
        # ancienne version encore installée : libérer le port série et les entités
        await hass.config_entries.async_unload(legacy_id)

    # Entités d'abord : déplacer un appareil vers une autre entrée supprime les entités qui
    # appartiennent encore à l'ancienne (registre des entités de Home Assistant).
    entities = er.async_get(hass)
    moved_entities = 0
    for item in er.async_entries_for_config_entry(entities, legacy_id):
        try:
            entities.async_update_entity_platform(
                item.entity_id,
                DOMAIN,
                new_config_entry_id=entry.entry_id,
                new_unique_id=_new_unique_id(item.unique_id, legacy_id, entry.entry_id),
            )
            moved_entities += 1
        except ValueError as err:  # entité encore chargée : elle sera recréée
            _LOGGER.warning("entité %s non transférée : %s", item.entity_id, err)

    devices = dr.async_get(hass)
    moved_devices = 0
    for device in dr.async_entries_for_config_entry(devices, legacy_id):
        identifiers = {
            (DOMAIN, entry.entry_id if value == legacy_id else value) if domain == LEGACY_DOMAIN
            else (domain, value)
            for domain, value in device.identifiers
        }
        try:
            devices.async_update_device(
                device.id, new_config_entry_id=entry.entry_id, new_identifiers=identifiers
            )
        except TypeError:  # Home Assistant plus ancien : pas encore de new_config_entry_id
            devices.async_update_device(
                device.id,
                add_config_entry_id=entry.entry_id,
                remove_config_entry_id=legacy_id,
                new_identifiers=identifiers,
            )
        moved_devices += 1

    if legacy is not None:
        await hass.config_entries.async_remove(legacy_id)
    _LOGGER.warning(
        "configuration de l'ancienne intégration « %s » reprise : %d appareil(s), %d entité(s)",
        LEGACY_DOMAIN, moved_devices, moved_entities,
    )
