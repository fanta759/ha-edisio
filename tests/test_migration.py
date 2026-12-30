"""Reprise de l'ancien domaine « edisio » : appareils et entités transférés à « ha_edisio »."""
import enum
import sys
import unittest

import conftest_path  # noqa: F401
import ha_stubs

ha_stubs.install()

from homeassistant.config_entries import ConfigEntryState  # noqa: E402

from custom_components.ha_edisio import migration  # noqa: E402

OLD, NEW = "old1", "new9"


class Device:
    def __init__(self, device_id, identifiers):
        self.id, self.identifiers, self.config_entry_id = device_id, identifiers, OLD


class DeviceRegistry:
    def __init__(self, devices, modern=True):
        self.devices, self.modern = devices, modern
        self.entities = None  # registre des entités, pour reproduire Home Assistant

    def async_update_device(self, device_id, *, new_identifiers, new_config_entry_id=None,
                            add_config_entry_id=None, remove_config_entry_id=None):
        if new_config_entry_id is not None and not self.modern:
            raise TypeError("unexpected keyword argument 'new_config_entry_id'")
        device = next(d for d in self.devices if d.id == device_id)
        old_entry = device.config_entry_id
        device.identifiers = new_identifiers
        device.config_entry_id = new_config_entry_id or add_config_entry_id
        # Home Assistant supprime les entités de l'appareil restées sur l'ancienne entrée
        if self.entities is not None:
            self.entities.entities = [
                e for e in self.entities.entities
                if not (e.device_id == device_id and e.config_entry_id == old_entry)
            ]


class Entity:
    def __init__(self, entity_id, unique_id, device_id):
        self.entity_id, self.unique_id, self.device_id = entity_id, unique_id, device_id
        self.platform, self.config_entry_id = "edisio", OLD


class EntityRegistry:
    def __init__(self, entities, loaded=()):
        self.entities, self.loaded = entities, set(loaded)

    def async_update_entity_platform(self, entity_id, new_platform, *, new_config_entry_id,
                                     new_unique_id):
        if entity_id in self.loaded:
            raise ValueError("Only entities that haven't been loaded can be migrated")
        entity = next(e for e in self.entities if e.entity_id == entity_id)
        entity.platform, entity.config_entry_id, entity.unique_id = (
            new_platform, new_config_entry_id, new_unique_id)


class Legacy:
    entry_id = OLD

    def __init__(self, state):
        self.state = state


class ConfigEntries:
    def __init__(self, legacy):
        self.legacy, self.unloaded, self.removed = legacy, [], []

    def async_get_entry(self, entry_id):
        return self.legacy if entry_id == OLD else None

    async def async_unload(self, entry_id):
        self.unloaded.append(entry_id)

    async def async_remove(self, entry_id):
        self.removed.append(entry_id)


class Hass:
    def __init__(self, legacy):
        self.config_entries = ConfigEntries(legacy)


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def migrate(self, *, state=ConfigEntryState.NOT_LOADED, modern=True, loaded=()):
        self.devices = DeviceRegistry([
            Device("d-dongle", {("edisio", OLD)}),
            Device("d-light", {("edisio", "AB000001")}),
            Device("d-other", {("other", "x"), ("edisio", "AB000003")}),
        ], modern)
        self.entities = EntityRegistry([
            Entity("light.salon", "AB000001", "d-light"),
            Entity("event.inter_canal_7", "AB000003_7", "d-other"),
            Entity("binary_sensor.cle_usb", f"{OLD}_dongle_problem", "d-dongle"),
        ], loaded)
        self.devices.entities = self.entities
        dr = sys.modules["homeassistant.helpers.device_registry"]
        er = sys.modules["homeassistant.helpers.entity_registry"]
        saved = (dr.async_get, dr.async_entries_for_config_entry, er.async_get,
                 er.async_entries_for_config_entry)
        dr.async_get = lambda hass: self.devices
        dr.async_entries_for_config_entry = lambda reg, entry_id: [
            d for d in reg.devices if d.config_entry_id == entry_id]
        er.async_get = lambda hass: self.entities
        er.async_entries_for_config_entry = lambda reg, entry_id: [
            e for e in reg.entities if e.config_entry_id == entry_id]
        self.hass = Hass(Legacy(state))
        entry = type("E", (), {"entry_id": NEW})()
        try:
            await migration.async_migrate_legacy(self.hass, entry, OLD)
        finally:
            (dr.async_get, dr.async_entries_for_config_entry, er.async_get,
             er.async_entries_for_config_entry) = saved

    async def test_devices_and_entities_move_to_the_new_domain(self):
        await self.migrate()
        self.assertEqual({d.id: d.identifiers for d in self.devices.devices}, {
            "d-dongle": {("ha_edisio", NEW)},
            "d-light": {("ha_edisio", "AB000001")},
            "d-other": {("other", "x"), ("ha_edisio", "AB000003")},
        })
        self.assertTrue(all(d.config_entry_id == NEW for d in self.devices.devices))
        self.assertEqual(
            {e.entity_id: (e.platform, e.config_entry_id, e.unique_id) for e in self.entities.entities}, {
                "light.salon": ("ha_edisio", NEW, "AB000001"),
                "event.inter_canal_7": ("ha_edisio", NEW, "AB000003_7"),
                "binary_sensor.cle_usb": ("ha_edisio", NEW, f"{NEW}_dongle_problem"),
            })
        self.assertEqual(self.hass.config_entries.unloaded, [])
        self.assertEqual(self.hass.config_entries.removed, [OLD])

    async def test_old_version_still_loaded_is_unloaded_first(self):
        await self.migrate(state=ConfigEntryState.LOADED)
        self.assertEqual(self.hass.config_entries.unloaded, [OLD])

    async def test_older_home_assistant_moves_devices_the_old_way(self):
        await self.migrate(modern=False)
        self.assertTrue(all(d.config_entry_id == NEW for d in self.devices.devices))

    async def test_entity_still_loaded_is_left_behind(self):
        with self.assertLogs("custom_components.ha_edisio.migration", "WARNING"):
            await self.migrate(loaded={"light.salon"})
        # restée sur l'ancienne entrée, Home Assistant la supprime avec le déplacement de
        # l'appareil ; l'intégration la recrée au démarrage
        self.assertNotIn("light.salon", [e.entity_id for e in self.entities.entities])


if __name__ == "__main__":
    unittest.main()
