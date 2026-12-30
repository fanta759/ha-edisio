import asyncio
import importlib
import importlib.util
import json
import sys
import unittest

import conftest_path  # noqa: F401
import ha_stubs

ha_stubs.install()

from sim import DIMMER, ON_OFF, SWITCH, FakeDongle, SimModule, wait_until  # noqa: E402


def load_real_package():
    """Exécute le vrai `__init__.py` (conftest_path n'a installé qu'un faux paquet)."""
    path = conftest_path.COMPONENT_DIR
    spec = importlib.util.spec_from_file_location(
        "custom_components.ha_edisio", path / "__init__.py", submodule_search_locations=[str(path)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["custom_components.ha_edisio"] = module
    spec.loader.exec_module(module)
    return module


integration = load_real_package()
from custom_components.ha_edisio import config_flow  # noqa: E402
from custom_components.ha_edisio.pyedisio.protocol import Frame  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402


class FakeEntry:
    entry_id = "entry1"

    def __init__(self, options):
        self.data = {"port": "/dev/ttyFAKE"}
        self.options = options
        self.unload = []
        self.runtime_data = None

    def add_update_listener(self, listener):
        return lambda: None

    def async_on_unload(self, func):
        self.unload.append(func)


class FakeDeviceRegistry:
    def __init__(self):
        self.created, self.removed, self.areas = [], [], {}
        self.by_ident = {}

    def async_get_or_create(self, **kw):
        self.created.append(kw)
        ident = next(iter(kw["identifiers"]))
        if ident not in self.by_ident:
            self.by_ident[ident] = type("DeviceEntry", (), {"id": f"device-{len(self.by_ident) + 1}"})()
        return self.by_ident[ident]

    def async_get_device(self, identifiers):
        return self.by_ident.get(next(iter(identifiers)))

    def async_update_device(self, device_id, **kw):
        self.areas[device_id] = kw["area_id"]

    def async_remove_device(self, device_id):
        self.removed.append(device_id)


class FakeRegistryEntry:
    def __init__(self, entity_id, unique_id, domain, platform="ha_edisio", config_entry_id="entry1"):
        self.entity_id, self.unique_id, self.domain = entity_id, unique_id, domain
        self.platform, self.config_entry_id = platform, config_entry_id
        self.name = self.original_name = None


class FakeServices:
    def __init__(self):
        self.registered = {}

    def async_register(self, domain, service, handler, schema=None, supports_response=None):
        self.registered[(domain, service)] = {"handler": handler, "supports_response": supports_response}


class FakeCall:
    def __init__(self, hass, data):
        self.hass, self.data = hass, data


class FakeEntityRegistry:
    def __init__(self):
        self.entries = [
            FakeRegistryEntry("event.old_channel", f"{SWITCH}_5", "event"),   # bouton retiré
            FakeRegistryEntry("event.channel_7", f"{SWITCH}_7", "event"),     # bouton conservé
            FakeRegistryEntry("light.salon", DIMMER, "light"),                # pas un bouton
            FakeRegistryEntry("light.couloir", ON_OFF, "light"),
            FakeRegistryEntry("light.other", "hue-1", "light", platform="hue", config_entry_id="x"),
        ]
        self.removed = []

    def async_get(self, entity_id):
        return next((e for e in self.entries if e.entity_id == entity_id), None)

    def async_get_entity_id(self, domain, platform, unique_id):
        return next((e.entity_id for e in self.entries
                     if (e.domain, e.platform, e.unique_id) == (domain, platform, unique_id)), None)

    def async_remove(self, entity_id):
        self.removed.append(entity_id)


class FakeConfigEntries:
    def __init__(self, hass):
        self.hass, self.reloads = hass, []

    async def async_forward_entry_setups(self, entry, platforms):
        for platform in platforms:
            module = importlib.import_module(f"custom_components.ha_edisio.{platform.value}")
            await module.async_setup_entry(self.hass, entry, self.hass.add_entities)

    async def async_unload_platforms(self, entry, platforms):
        return True

    def async_update_entry(self, entry, options=None, data=None, **kw):
        if options is not None:
            entry.options = options
        if data is not None:
            entry.data = data

    def async_schedule_reload(self, entry_id):
        self.reloads.append(entry_id)

    def async_get_entry(self, entry_id):
        return getattr(self.hass, "entry", None)

    def async_entries(self, domain=None):
        return list(getattr(self.hass, "legacy", []))


class FakeHass:
    class config:
        language = "fr"
        directory = None

        @classmethod
        def path(cls, name):
            return f"{cls.directory}/{name}"

    def __init__(self):
        self.config_entries = FakeConfigEntries(self)
        self.entities = []
        self.pending = []
        self.services = FakeServices()
        self.data = {}

    def add_entities(self, entities):
        for entity in list(entities):
            entity.hass = self
            self.entities.append(entity)
            self.pending.append(asyncio.get_running_loop().create_task(entity.async_added_to_hass()))

    def async_create_background_task(self, coro, name):
        task = asyncio.get_running_loop().create_task(coro)
        self.pending.append(task)
        return task

    def async_create_task(self, coro):
        return asyncio.get_running_loop().create_task(coro)

    async def async_add_executor_job(self, func, *args):
        return func(*args)


def device_options():
    return {
        "poll_interval": 1000,
        "devices": [
            {"pid": DIMMER, "name": "Salon", "kind": "dimmer", "channels": []},
            {"pid": ON_OFF, "name": "Couloir", "kind": "on_off", "channels": []},
            {"pid": SWITCH, "name": "Interrupteur", "kind": "switch", "channels": [2, 7, 8], "buttons": 3},
        ],
    }


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dongle = FakeDongle([SimModule(DIMMER, "dimmer", on=True, step=32),
                                  SimModule(ON_OFF, "on_off", on=False)])

        self.opened = []

        async def fake_open_serial(port, **kwargs):
            self.opened.append(kwargs)
            return self.dongle.reader, self.dongle

        self.original_open = integration.open_serial
        integration.open_serial = fake_open_serial
        self.registry = FakeDeviceRegistry()
        self.entity_registry = FakeEntityRegistry()
        er = sys.modules["homeassistant.helpers.entity_registry"]
        er.async_get = lambda hass: self.entity_registry
        er.async_entries_for_config_entry = lambda reg, entry_id: list(reg.entries)
        integration.dr.async_get = lambda hass: self.registry
        integration.dr.async_entries_for_config_entry = lambda reg, entry_id: []
        self.hass = FakeHass()
        self.entry = FakeEntry(device_options())
        self.hass.entry = self.entry
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        await asyncio.gather(*self.hass.pending)
        self.hub = self.entry.runtime_data.hub
        self.addAsyncCleanup(self.teardown_entry)

    async def teardown_entry(self):
        integration.open_serial = self.original_open
        await integration.async_unload_entry(self.hass, self.entry)

    def entities(self, cls_name):
        return [e for e in self.hass.entities if type(e).__name__ == cls_name]

    async def test_setup_takes_over_the_previous_version_before_opening_the_port(self):
        calls = []

        async def fake_migrate(hass, entry, legacy_id):
            calls.append((legacy_id, len(self.opened)))

        original = integration.async_migrate_legacy
        integration.async_migrate_legacy = fake_migrate
        try:
            await integration.async_unload_entry(self.hass, self.entry)
            self.entry.data = {"port": "/dev/ttyFAKE", "legacy_entry_id": "old1"}
            opened = len(self.opened)
            self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
            await asyncio.gather(*self.hass.pending)
        finally:
            integration.async_migrate_legacy = original
        self.assertEqual(calls, [("old1", opened)])  # avant l'ouverture du port
        self.assertEqual(self.entry.data, {"port": "/dev/ttyFAKE"})  # une seule fois

    async def test_area_chosen_when_adding_is_applied_once(self):
        known = {"area_cuisine"}
        sys.modules["homeassistant.helpers.area_registry"].async_get = lambda hass: type(
            "Areas", (), {"async_get_area": staticmethod(lambda a: a if a in known else None)})()
        await integration.async_unload_entry(self.hass, self.entry)
        devices = self.entry.options["devices"]
        devices[1]["area"] = "area_cuisine"
        devices[2]["area"] = "area_supprimee"
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        await asyncio.gather(*self.hass.pending)
        couloir = self.registry.async_get_device({("ha_edisio", ON_OFF)})
        self.assertEqual(self.registry.areas, {couloir.id: "area_cuisine"})  # pièce inconnue ignorée
        # retirée de la configuration : un changement fait ensuite dans HA n'est pas écrasé
        self.assertFalse(any("area" in d for d in self.entry.options["devices"]))

    async def test_entities_are_created_per_device(self):
        self.assertEqual({e._attr_unique_id for e in self.entities("EdisioLight")}, {DIMMER, ON_OFF})
        self.assertEqual({e._attr_unique_id for e in self.entities("EdisioButtonEvent")},
                         {f"{SWITCH}_2", f"{SWITCH}_7", f"{SWITCH}_8"})
        self.assertEqual([e._attr_unique_id for e in self.entities("EdisioBatteryVoltage")],
                         [f"{SWITCH}_battery_voltage"])
        self.assertEqual(self.registry.created[0]["identifiers"], {("ha_edisio", "entry1")})

    async def test_probe_runs_in_background_and_reports(self):
        import tempfile
        from homeassistant.components import persistent_notification
        await integration.async_setup(self.hass, {})
        self.assertEqual(self.hass.services.registered[("ha_edisio", "probe_custom")]["supports_response"].name,
                         "OPTIONAL")
        self.dongle.custom_replies[b"\x03"] = b"\x01\x02"
        with tempfile.TemporaryDirectory() as folder:
            FakeHass.config.directory = folder
            started = await integration._async_start_probe(FakeCall(self.hass, {
                "entity_id": "light.salon", "data_from": 0, "data_to": 4, "data_length": 1,
                "second_byte": 0, "channel": 1, "repeats": 1, "wait": 0.05, "pause": 0, "note": "essai"}))
            self.assertEqual((started["started"], started["sends"]), (True, 5))
            with self.assertRaises(HomeAssistantError):  # une seule sonde à la fois
                await integration._async_start_probe(FakeCall(self.hass, {
                    "entity_id": "light.salon", "data_from": 0, "data_to": 0, "data_length": 1,
                    "second_byte": 0, "channel": 1, "repeats": 1, "wait": 0.05, "pause": 0, "note": ""}))
            await integration._probe_state(self.hass)["task"]
            note = persistent_notification.created[-1]
            self.assertIn("**Salon** — essai", note["message"])
            self.assertIn("`29 0064 (MID 02)` × 4 : 00-02, 04", note["message"])
            self.assertIn("`29 0102 (MID 02)` × 1 : 03", note["message"])
            path = note["message"].rsplit("`", 2)[1]
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
        self.assertEqual(saved["entity_id"], "light.salon")
        self.assertEqual([e["data"] for e in saved["sends"]], ["00", "01", "02", "03", "04"])
        self.assertTrue(all(f.cmd in (0x20, 0x23) for f in self.dongle.written
                            if f.pid == DIMMER and f.cmd not in (0x01, 0x02, 0x04)))

    async def test_probe_can_be_stopped(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        FakeHass.config.directory = folder.name
        await integration._async_start_probe(FakeCall(self.hass, {
            "entity_id": "light.couloir", "data_from": 0, "data_to": 255, "data_length": 2,
            "second_byte": 9, "channel": 1, "repeats": 1, "wait": 0.02, "pause": 0, "note": ""}))
        await wait_until(lambda: len(self.dongle.commands(0x23, ON_OFF)) >= 2, timeout=5)
        await integration._async_stop_probe(FakeCall(self.hass, {}))
        await integration._probe_state(self.hass)["task"]
        from homeassistant.components import persistent_notification
        self.assertIn("Interrompue : arrêtée à la demande", persistent_notification.created[-1]["message"])
        sent = [f.data for f in self.dongle.commands(0x23, ON_OFF)]
        self.assertTrue(0 < len(sent) < 256, len(sent))
        self.assertEqual(sent[0], b"\x00\x09")

    async def test_probe_rejects_reversed_range_and_other_entities(self):
        with self.assertRaises(ServiceValidationError) as ctx:
            await integration._async_start_probe(FakeCall(self.hass, {
                "entity_id": "light.salon", "data_from": 9, "data_to": 2, "data_length": 1,
                "second_byte": 0, "channel": 1, "repeats": 1, "wait": 1, "pause": 0, "note": ""}))
        self.assertEqual(ctx.exception.kwargs["translation_key"], "invalid_probe")
        with self.assertRaises(ServiceValidationError):
            await integration._async_start_probe(FakeCall(self.hass, {"entity_id": "light.other"}))

    async def test_refresh_service_reads_each_light(self):
        await integration.async_setup(self.hass, {})
        registered = self.hass.services.registered[("ha_edisio", "refresh")]
        self.assertEqual(registered["supports_response"].name, "OPTIONAL")
        result = await integration._async_refresh(
            FakeCall(self.hass, {"entity_id": ["light.salon", "light.couloir"]}))
        json.dumps(result)
        self.assertEqual(result["light.salon"]["read"], True)
        self.assertEqual(result["light.salon"]["is_on"], True)
        self.assertEqual((result["light.couloir"]["read"], result["light.couloir"]["is_on"]), (True, False))
        with self.assertRaises(ServiceValidationError):
            await integration._async_refresh(FakeCall(self.hass, {"entity_id": ["light.other"]}))

    async def test_update_entity_queries_the_light(self):
        light = next(e for e in self.entities("EdisioLight") if e._attr_unique_id == ON_OFF)
        self.dongle.modules[ON_OFF].on = True
        await light.async_update()
        self.assertTrue(light.is_on)

    def button(self, channel):
        return next(e for e in self.entities("EdisioButtonEvent") if e._channel == channel)

    async def test_buttons_exist_before_the_first_press_and_report_it(self):
        self.dongle.reader.feed_data(Frame(SWITCH, 8, 1, 30, 1, 0, 0x03).to_bytes())
        await asyncio.sleep(0.05)
        self.assertEqual(self.button(8).triggered, [("toggle", {"action": "toggle"})])
        self.assertEqual(len(self.entities("EdisioButtonEvent")), 3)

    async def test_button_roles_for_mode_2(self):
        self.assertEqual(self.button(7)._attr_extra_state_attributes,
                         {"channel": 7, "mode2_role": "off", "linked_lights": []})
        self.assertEqual(self.button(8)._attr_extra_state_attributes["mode2_role"], "on")
        self.assertEqual(self.button(2)._attr_extra_state_attributes["mode2_role"], None)

    async def test_button_shows_its_linked_lights(self):
        from custom_components.ha_edisio.event import EdisioButtonEvent
        from custom_components.ha_edisio.hub import DeviceConfig
        switch = DeviceConfig.from_dict({**device_options()["devices"][2],
                                         "links": {"7": [ON_OFF, DIMMER, "DEADBEEF"]}})
        entity = EdisioButtonEvent(self.hub, switch, 7)
        self.assertEqual(entity._attr_extra_state_attributes["linked_lights"],
                         ["Couloir", "Salon", "DEADBEEF"])

    async def test_stale_button_entities_are_pruned(self):
        self.assertEqual(self.entity_registry.removed, ["event.old_channel"])

    async def test_channel_outside_the_layout_is_added_as_fallback(self):
        self.dongle.reader.feed_data(Frame(SWITCH, 1, 1, 30, 1, 0, 0x03).to_bytes())  # canal 1 : pas dans (2, 7, 8)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.entities("EdisioButtonEvent")), 4)
        saved = {d["pid"]: d for d in self.entry.options["devices"]}
        self.assertEqual(saved[SWITCH]["channels"], [1, 2, 7, 8])
        self.assertEqual(saved[SWITCH]["buttons"], 3)
        self.assertEqual(integration.options_signature(self.entry.options), self.entry.runtime_data.signature)

    async def test_signature_ignores_channels_but_not_button_count(self):
        base = device_options()
        more_channels = device_options()
        more_channels["devices"][2]["channels"] = [1, 2, 7, 8]
        other_count = device_options()
        other_count["devices"][2]["buttons"] = 4
        self.assertEqual(integration.options_signature(base), integration.options_signature(more_channels))
        self.assertNotEqual(integration.options_signature(base), integration.options_signature(other_count))

    async def test_frozen_dongle_raises_an_issue_and_reloads_once(self):
        issues = sys.modules["homeassistant.helpers.issue_registry"].created
        issues.clear()
        sensor = self.entities("EdisioDongleProblem")[0]
        await wait_until(lambda: self.hub.dongle_ok is True)
        self.assertFalse(sensor.is_on)
        self.dongle.ack = False
        for _ in range(3):
            await self.hub.async_refresh(DIMMER)
        self.assertTrue(sensor.is_on)
        self.assertIn(("ha_edisio", "dongle_frozen_entry1"), issues)
        self.assertEqual(self.hass.config_entries.reloads, ["entry1"])
        # rechargement : réouverture avec impulsion DTR/RTS
        self.assertIn("entry1", self.hass.data["ha_edisio"]["recovery"]["pulse"])
        # toujours figée peu après : pas de nouvelle relance automatique
        self.hub._set_dongle_ok(True)
        self.hub._set_dongle_ok(False)
        self.assertEqual(self.hass.config_entries.reloads, ["entry1"])
        # elle répond de nouveau : l'alerte disparaît
        self.dongle.ack = True
        await self.hub.async_refresh(DIMMER)
        self.assertNotIn(("ha_edisio", "dongle_frozen_entry1"), issues)
        self.assertFalse(sensor.is_on)

    async def test_setup_pulses_control_lines_only_after_a_recovery(self):
        self.assertEqual(self.opened, [{"pulse_lines": False}])
        self.hass.data["ha_edisio"]["recovery"]["pulse"].add("entry1")
        await integration.async_unload_entry(self.hass, self.entry)
        self.assertTrue(await integration.async_setup_entry(self.hass, self.entry))
        await asyncio.gather(*self.hass.pending)
        self.assertEqual(self.opened[-1], {"pulse_lines": True})
        self.assertNotIn("entry1", self.hass.data["ha_edisio"]["recovery"]["pulse"])

    async def test_signature_includes_associations(self):
        options = device_options()
        before = integration.options_signature(options)
        options["devices"][2]["links"] = {"7": [DIMMER]}
        self.assertNotEqual(integration.options_signature(options), before)

    async def test_battery_voltage(self):
        sensor = self.entities("EdisioBatteryVoltage")[0]
        self.dongle.reader.feed_data(Frame(SWITCH, 7, 1, 30, 1, 0, 0x03).to_bytes())
        await asyncio.sleep(0.05)
        self.assertEqual(sensor._attr_native_value, 3.0)

    async def test_remove_device_from_ui(self):
        entry_device = type("D", (), {"identifiers": {("ha_edisio", DIMMER)}})()
        self.assertTrue(await integration.async_remove_config_entry_device(self.hass, self.entry, entry_device))
        self.assertEqual([d["pid"] for d in self.entry.options["devices"]], [ON_OFF, SWITCH])
        dongle = type("D", (), {"identifiers": {("ha_edisio", "entry1")}})()
        self.assertFalse(await integration.async_remove_config_entry_device(self.hass, self.entry, dongle))


class ConfigFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_step(self):
        flow = config_flow.EdisioConfigFlow()
        flow.hass = FakeHass()
        form = await flow.async_step_user()
        self.assertEqual((form["type"], form["step_id"]), ("form", "port"))  # pas d'ancienne config
        original = config_flow._async_test_port
        try:
            async def fail(port):
                return "cannot_connect"
            config_flow._async_test_port = fail
            form = await flow.async_step_user({"port": "/dev/x"})
            self.assertEqual(form["errors"], {"base": "cannot_connect"})

            async def ok(port):
                return None
            config_flow._async_test_port = ok
            result = await flow.async_step_user({"port": " /dev/x "})
        finally:
            config_flow._async_test_port = original
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {"port": "/dev/x"})
        self.assertEqual(result["options"], {"devices": [], "poll_interval": 60})
        self.assertEqual(flow.unique_id, "/dev/x")

    async def test_previous_version_configuration_is_offered_and_taken_over(self):
        flow = config_flow.EdisioConfigFlow()
        flow.hass = FakeHass()
        legacy = FakeEntry(device_options())
        legacy.entry_id, legacy.data = "old1", {"port": "/dev/serial/by-id/usb-edisio"}
        flow.hass.legacy = [legacy]
        menu = await flow.async_step_user()
        self.assertEqual((menu["type"], menu["menu_options"]), ("menu", ["import_legacy", "port"]))
        form = await flow.async_step_import_legacy()
        self.assertEqual(form["description_placeholders"],
                         {"port": "/dev/serial/by-id/usb-edisio", "count": "3"})
        result = await flow.async_step_import_legacy({})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {"port": "/dev/serial/by-id/usb-edisio", "legacy_entry_id": "old1"})
        self.assertEqual(result["options"], device_options())
        self.assertEqual(flow.unique_id, "/dev/serial/by-id/usb-edisio")

    def options_flow(self, hub=None):
        flow = config_flow.EdisioOptionsFlow()
        flow.hass = FakeHass()
        flow.config_entry = FakeEntry(device_options())
        flow.config_entry.runtime_data = type("R", (), {"hub": hub})() if hub else None
        return flow

    async def test_menu_and_settings(self):
        flow = self.options_flow()
        self.assertEqual((await flow.async_step_init())["menu_options"],
                         ["add_device", "edit_buttons", "associate", "light_settings", "remove_device", "settings"])
        result = await flow.async_step_settings({"poll_interval": 90})
        self.assertEqual(result["data"]["poll_interval"], 90)
        self.assertEqual(len(result["data"]["devices"]), 3)

    async def listening_hub(self):
        dongle = FakeDongle([])
        from custom_components.ha_edisio.pyedisio import EdisioClient
        from custom_components.ha_edisio.hub import EdisioHub
        client = EdisioClient(dongle.reader, dongle)
        await client.start()
        hub = EdisioHub(client, [])
        await hub.async_start()
        self.addAsyncCleanup(client.close)
        self.addAsyncCleanup(hub.async_stop)
        originals = (config_flow.LISTEN_TIMEOUT, config_flow.LISTEN_GRACE)
        config_flow.LISTEN_TIMEOUT, config_flow.LISTEN_GRACE = 0.6, 0.05

        def restore():
            config_flow.LISTEN_TIMEOUT, config_flow.LISTEN_GRACE = originals

        self.addCleanup(restore)
        return dongle, hub

    async def test_listening_offers_only_devices_heard_while_open(self):
        dongle, hub = await self.listening_hub()
        dongle.reader.feed_data(Frame("11223344", 3, 1, 28, 1, 0, 0x03).to_bytes())  # avant l'écoute
        await asyncio.sleep(0.05)
        flow = self.options_flow(hub)
        progress = await flow.async_step_add_device_listen()
        self.assertEqual((progress["type"], progress["progress_action"]), ("progress", "listen"))
        await asyncio.sleep(0.15)
        dongle.reader.feed_data(Frame("99887766", 5, 1, 28, 1, 0, 0x03).to_bytes())  # pendant
        await flow._listen_task
        done = await flow.async_step_add_device_listen()
        self.assertEqual(done, {"type": "progress_done", "next_step_id": "add_device_details"})
        self.assertEqual(flow._pid, "99887766")

    async def test_listening_without_new_device_offers_to_retry(self):
        dongle, hub = await self.listening_hub()
        dongle.reader.feed_data(Frame("11223344", 3, 1, 28, 1, 0, 0x03).to_bytes())
        await asyncio.sleep(0.05)
        flow = self.options_flow(hub)
        await flow.async_step_add_device_listen()
        await flow._listen_task  # l'appareil entendu avant l'écoute n'est pas proposé
        done = await flow.async_step_add_device_listen()
        self.assertEqual(done["next_step_id"], "add_device_nothing")
        again = await flow.async_step_add_device_nothing({})
        self.assertEqual(again["type"], "progress")
        await flow._listen_task

    async def test_several_devices_heard_while_listening_are_offered(self):
        dongle, hub = await self.listening_hub()
        flow = self.options_flow(hub)
        await flow.async_step_add_device_listen()
        await asyncio.sleep(0.15)
        dongle.reader.feed_data(Frame("99887766", 5, 1, 28, 1, 0, 0x03).to_bytes()
                                + Frame("11223344", 3, 1, 28, 1, 0, 0x03).to_bytes())
        await flow._listen_task
        self.assertEqual((await flow.async_step_add_device_listen())["next_step_id"], "add_device_pick")
        pick = await flow.async_step_add_device_pick()
        self.assertEqual(pick["step_id"], "add_device_pick")
        details = await flow.async_step_add_device_pick({"pid": "11223344"})
        self.assertEqual((details["step_id"], flow._pid), ("add_device_details", "11223344"))

    async def test_add_device_without_hub_goes_to_manual_entry(self):
        flow = self.options_flow()
        self.assertEqual((await flow.async_step_add_device())["step_id"], "add_device_manual")

    async def test_add_device_with_heard_switch(self):
        dongle = FakeDongle([])
        from custom_components.ha_edisio.pyedisio import EdisioClient
        from custom_components.ha_edisio.hub import EdisioHub
        client = EdisioClient(dongle.reader, dongle)
        await client.start()
        hub = EdisioHub(client, [])
        await hub.async_start()
        self.addAsyncCleanup(client.close)
        self.addAsyncCleanup(hub.async_stop)
        dongle.reader.feed_data(Frame("99887766", 3, 1, 28, 1, 0, 0x03).to_bytes())
        await asyncio.sleep(0.05)

        flow = self.options_flow(hub)
        menu = await flow.async_step_add_device()
        self.assertEqual(menu["menu_options"], ["add_device_listen", "add_device_manual"])
        bad = await flow.async_step_add_device_manual({"pid": "xyz"})
        self.assertEqual(bad["errors"], {"pid": "invalid_pid"})
        dup = await flow.async_step_add_device_manual({"pid": DIMMER.lower()})
        self.assertEqual(dup["errors"], {"pid": "already_configured"})
        details = await flow.async_step_add_device_manual({"pid": "99-88-77-66"})
        self.assertEqual(details["step_id"], "add_device_details")
        buttons = await flow.async_step_add_device_details({"name": " Chambre ", "kind": "switch"})
        self.assertEqual(buttons["step_id"], "add_switch_buttons")
        # canal 3 entendu : le plus petit interrupteur qui l'a a 4 boutons
        self.assertEqual(list(buttons["data_schema"])[0].default, "4")
        done = await flow.async_step_add_switch_buttons({"buttons": "4"})
        added = done["data"]["devices"][-1]
        self.assertEqual(added, {"pid": "99887766", "name": "Chambre", "kind": "switch",
                                 "channels": [1, 3, 7, 8], "buttons": 4, "links": {}})

    async def test_suggested_button_count_follows_heard_channels(self):
        dongle = FakeDongle([])
        from custom_components.ha_edisio.pyedisio import EdisioClient
        from custom_components.ha_edisio.hub import EdisioHub
        client = EdisioClient(dongle.reader, dongle)
        await client.start()
        hub = EdisioHub(client, [])
        await hub.async_start()
        self.addAsyncCleanup(client.close)
        self.addAsyncCleanup(hub.async_stop)
        clock = client._clock = type("C", (), {"now": 0.0, "__call__": lambda self: self.now})()
        for channel in (7, 8):
            clock.now += 1
            dongle.reader.feed_data(Frame("99887766", channel, 1, 28, 1, 0, 0x03).to_bytes())
            await asyncio.sleep(0.02)
        flow = self.options_flow(hub)
        await flow.async_step_add_device_manual({"pid": "99887766"})
        form = await flow.async_step_add_device_details({"name": "Entrée", "kind": "switch"})
        # canaux 7 et 8 entendus : le plus petit interrupteur qui les a tous deux a 3 boutons
        self.assertEqual(list(form["data_schema"])[0].default, "3")

    async def test_default_button_count_without_heard_channels(self):
        flow = self.options_flow()
        await flow.async_step_add_device_manual({"pid": "11223344"})
        form = await flow.async_step_add_device_details({"name": "Chambre", "kind": "switch"})
        self.assertEqual(list(form["data_schema"])[0].default, "2")

    async def test_non_switch_device_is_saved_directly(self):
        flow = self.options_flow()
        await flow.async_step_add_device_manual({"pid": "11223344"})
        done = await flow.async_step_add_device_details({"name": "Cuisine", "kind": "on_off"})
        self.assertEqual(done["data"]["devices"][-1],
                         {"pid": "11223344", "name": "Cuisine", "kind": "on_off", "channels": [], "buttons": 0, "links": {},
                          "dimming": True, "timer": 0})

    async def test_area_is_kept_when_adding_a_device(self):
        flow = self.options_flow()
        await flow.async_step_add_device_manual({"pid": "11223344"})
        done = await flow.async_step_add_device_details({"name": "Cuisine", "kind": "on_off", "area": "cuisine"})
        self.assertEqual(done["data"]["devices"][-1]["area"], "cuisine")
        flow = self.options_flow()
        await flow.async_step_add_device_manual({"pid": "55667788"})
        await flow.async_step_add_device_details({"name": "Inter", "kind": "switch", "area": "salon"})
        done = await flow.async_step_add_switch_buttons({"buttons": "2"})
        self.assertEqual(done["data"]["devices"][-1]["area"], "salon")

    async def test_edit_number_of_buttons(self):
        flow = self.options_flow()
        menu = await flow.async_step_init()
        self.assertEqual(menu["menu_options"], ["add_device", "edit_buttons", "associate", "light_settings", "remove_device", "settings"])
        form = await flow.async_step_edit_buttons()
        self.assertEqual(form["step_id"], "edit_buttons")
        count = await flow.async_step_edit_buttons({"pid": SWITCH})
        self.assertEqual((count["step_id"], count["description_placeholders"]["name"]), ("edit_buttons_count", "Interrupteur"))
        done = await flow.async_step_edit_buttons_count({"buttons": "2"})
        saved = {d["pid"]: d for d in done["data"]["devices"]}
        self.assertEqual((saved[SWITCH]["buttons"], saved[SWITCH]["channels"]), (2, [4, 6]))
        self.assertEqual(saved[DIMMER]["kind"], "dimmer")  # les autres appareils sont inchangés

    async def test_menu_without_switch_hides_the_edit_entry(self):
        flow = self.options_flow()
        flow.config_entry.options = {"devices": [{"pid": DIMMER, "name": "Salon", "kind": "dimmer"}]}
        menu = await flow.async_step_init()
        self.assertEqual(menu["menu_options"], ["add_device", "light_settings", "remove_device", "settings"])
        self.assertEqual((await flow.async_step_edit_buttons())["reason"], "no_switches")

    async def test_settings_accept_zero_but_refuse_short_intervals(self):
        flow = self.options_flow()
        bad = await flow.async_step_settings({"poll_interval": 5})
        self.assertEqual(bad["errors"], {"poll_interval": "poll_too_short"})
        result = await flow.async_step_settings({"poll_interval": 0})
        self.assertEqual(result["data"]["poll_interval"], 0)

    async def test_associate_buttons_with_lights(self):
        flow = self.options_flow()
        flow.config_entry.options["devices"][2]["targets"] = [DIMMER]  # association 0.1.4
        form = await flow.async_step_associate()
        self.assertEqual(form["step_id"], "associate")
        buttons = await flow.async_step_associate({"pid": SWITCH})
        self.assertEqual(buttons["step_id"], "associate_buttons")
        fields = {f.key: f.default for f in buttons["data_schema"]}
        self.assertEqual(fields, {"channel_2": [DIMMER], "channel_7": [DIMMER], "channel_8": [DIMMER]})
        done = await flow.async_step_associate_buttons(
            {"channel_2": [], "channel_7": [ON_OFF, "DEADBEEF"], "channel_8": [DIMMER, ON_OFF]})
        saved = {d["pid"]: d for d in done["data"]["devices"]}
        self.assertEqual(saved[SWITCH]["links"], {"7": [ON_OFF], "8": [DIMMER, ON_OFF]})
        self.assertNotIn("targets", saved[SWITCH])

    async def test_button_names_come_from_the_entity_registry(self):
        flow = self.options_flow()
        registry = FakeEntityRegistry()
        registry.entries[1].name = "Led évier"
        registry.entries[1].original_name = None
        original = config_flow.er.async_get
        config_flow.er.async_get = lambda hass: registry
        try:
            text = flow._button_names(SWITCH, [5, 7])
        finally:
            config_flow.er.async_get = original
        self.assertEqual(text, "- canal 5 : event.old_channel\n- canal 7 : Led évier")

    async def test_associate_step_summarises_every_switch(self):
        flow = self.options_flow()
        flow.config_entry.options["devices"][2]["links"] = {"7": [DIMMER, ON_OFF]}
        form = await flow.async_step_associate()
        self.assertEqual(form["description_placeholders"]["summary"],
                         "**Interrupteur**\n- canal 2 → aucune relecture\n"
                         "- canal 7 → Salon, Couloir\n- canal 8 → aucune relecture")

    async def test_removed_light_leaves_associations(self):
        flow = self.options_flow()
        flow.config_entry.options["devices"][2]["links"] = {"7": [DIMMER, ON_OFF], "8": [ON_OFF]}
        result = await flow.async_step_remove_device({"remove": [ON_OFF]})
        saved = {d["pid"]: d for d in result["data"]["devices"]}
        self.assertEqual(saved[SWITCH]["links"], {"7": [DIMMER]})

    async def test_light_settings_keep_the_device(self):
        flow = self.options_flow()
        form = await flow.async_step_light_settings()
        self.assertEqual(form["step_id"], "light_settings")
        settings = await flow.async_step_light_settings({"pid": DIMMER})
        defaults = {f.key: f.default for f in settings["data_schema"]}
        self.assertEqual((settings["step_id"], defaults),
                         ("light_settings_form", {"kind": "dimmer", "dimming": True, "timer": "0"}))
        done = await flow.async_step_light_settings_form({"kind": "dimmer", "dimming": False, "timer": "10"})
        saved = {d["pid"]: d for d in done["data"]["devices"]}
        self.assertEqual((saved[DIMMER]["kind"], saved[DIMMER]["dimming"], saved[DIMMER]["timer"]),
                         ("dimmer", False, 10))
        self.assertEqual(saved[DIMMER]["name"], "Salon")
        self.assertNotEqual(integration.options_signature(done["data"]),
                            integration.options_signature(device_options()))  # rechargement
        empty = self.options_flow()
        empty.config_entry.options = {"devices": []}
        self.assertEqual((await empty.async_step_light_settings())["reason"], "no_lights")

    async def test_remove_devices(self):
        flow = self.options_flow()
        form = await flow.async_step_remove_device()
        self.assertEqual(form["step_id"], "remove_device")
        result = await flow.async_step_remove_device({"remove": [ON_OFF, SWITCH]})
        self.assertEqual([d["pid"] for d in result["data"]["devices"]], [DIMMER])
        empty = self.options_flow()
        empty.config_entry.options = {"devices": []}
        self.assertEqual((await empty.async_step_remove_device())["reason"], "no_devices")


if __name__ == "__main__":
    unittest.main()
