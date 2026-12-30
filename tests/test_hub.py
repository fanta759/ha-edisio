import asyncio
import unittest

import conftest_path  # noqa: F401  (doit précéder les imports du composant)

from custom_components.ha_edisio.const import KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH
from custom_components.ha_edisio.hub import DeviceConfig, EdisioHub
from custom_components.ha_edisio.pyedisio import DeviceKind, EdisioClient, EdisioError, levels
from custom_components.ha_edisio.pyedisio.protocol import Frame

from sim import ACK, DIMMER, ON_OFF, SWITCH, FakeClock, FakeDongle, SimModule, wait_until  # noqa: E402


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, modules=None, *, hub_clock=None, client_clock=None, poll_interval=1000,
                   switch_links=(), light_options=None, **hub_kwargs):
        modules = modules if modules is not None else [
            SimModule(DIMMER, KIND_DIMMER, on=False, step=32),
            SimModule(ON_OFF, KIND_ON_OFF, on=False),
        ]
        self.dongle = FakeDongle(modules)
        self.modules = {m.pid: m for m in modules}
        client_args = dict(ack_timeout=0.05, report_timeout=0.15, query_retries=0, hold_timeout=0.1)
        if client_clock is not None:
            client_args["clock"] = client_clock
        self.client = EdisioClient(self.dongle.reader, self.dongle, **client_args)
        await self.client.start()
        light_options = light_options or {}
        devices = [DeviceConfig(DIMMER, "Salon", KIND_DIMMER, **light_options.get(DIMMER, {})),
                   DeviceConfig(ON_OFF, "Couloir", KIND_ON_OFF, **light_options.get(ON_OFF, {})),
                   DeviceConfig(SWITCH, "Interrupteur", KIND_SWITCH, links=tuple(switch_links))]
        options = dict(poll_interval=poll_interval, refresh_delay=0.05, button_refresh_delay=0.05,
                       hold_refresh_delay=0.05)
        options.update(hub_kwargs)
        if hub_clock is not None:
            options["clock"] = hub_clock
        self.hub = EdisioHub(self.client, devices, **options)
        await self.hub.async_start()
        self.addAsyncCleanup(self._cleanup)
        return self.hub

    async def _cleanup(self):
        await self.hub.async_stop()
        await self.client.close()

    async def settle(self):
        await wait_until(lambda: all(s.available for s in self.hub.states.values()))
        # L'état est appliqué dès la réception, avant la fin de l'interrogation initiale :
        # attendre qu'elle se termine pour qu'elle ne se mêle pas au test.
        async with self.hub._refresh_lock:
            pass

    def feed(self, *frames, copies=3):
        for frame in frames:
            self.dongle.reader.feed_data(frame.to_bytes() * copies)

    # --- lumières ---------------------------------------------------------

    async def test_initial_refresh_reads_every_light(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF, on=False)])
        await self.settle()
        self.assertEqual((hub.states[DIMMER].is_on, hub.states[DIMMER].brightness), (True, 128))
        self.assertEqual(hub.states[ON_OFF].is_on, False)

    async def test_turn_on_with_brightness_sends_dim_and_is_optimistic(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(DIMMER, 128)
        dims = self.dongle.commands(0x04)
        self.assertEqual([d.data for d in dims], [b"\x32"])
        self.assertEqual((hub.states[DIMMER].is_on, hub.states[DIMMER].brightness), (True, 128))
        self.assertEqual((self.modules[DIMMER].on, self.modules[DIMMER].step), (True, 32))

    async def test_turn_on_when_already_on_keeps_the_level(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])  # jamais de ON sur un variateur
        self.assertEqual([f.data for f in self.dongle.commands(0x04, DIMMER)],
                         [bytes([levels.command_percent_for_step(32)])])
        self.assertEqual(self.modules[DIMMER].step, 32)  # pas passé à 100 %

    async def test_turn_on_when_off_restores_memorised_level(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=False, step=20),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])
        self.assertEqual([f.data for f in self.dongle.commands(0x04, DIMMER)],
                         [bytes([levels.command_percent_for_step(20)])])
        self.assertEqual((self.modules[DIMMER].on, self.modules[DIMMER].step), (True, 20))
        await wait_until(lambda: hub.states[DIMMER].brightness == levels.brightness_from_step(20))
        self.assertTrue(hub.states[DIMMER].is_on)

    async def test_turn_on_is_safe_when_the_light_was_switched_on_elsewhere(self):
        hub = await self.make()
        await self.settle()
        self.assertFalse(hub.states[DIMMER].is_on)
        self.modules[DIMMER].on = True  # allumé à l'interrupteur, le hub ne le sait pas
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])
        self.assertEqual(self.modules[DIMMER].step, 32)  # niveau conservé, pas de saut à 100 %
        self.assertTrue(hub.states[DIMMER].is_on)

    async def test_unknown_level_falls_back_to_a_checked_on(self):
        clock = FakeClock()
        hub = await self.make(hub_clock=clock)
        await self.settle()
        hub.states[DIMMER].step = None  # niveau mémorisé inconnu
        clock.now += 10
        self.modules[DIMMER].on = True  # déjà allumé : ne pas envoyer ON (100 %)
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])
        self.assertEqual(self.modules[DIMMER].step, 32)
        # éteint et niveau inconnu : un ON est alors envoyé
        self.modules[DIMMER].on = False
        hub.states[DIMMER].step = None
        clock.now += 10
        await hub.async_turn_on(DIMMER)
        self.assertEqual(len(self.dongle.commands(0x01, DIMMER)), 1)
        self.assertTrue(self.modules[DIMMER].on)

    async def test_state_changes_before_sending_and_is_restored_on_failure(self):
        hub = await self.make()
        await self.settle()
        seen = []
        hub.add_light_listener(ON_OFF, lambda: seen.append(hub.states[ON_OFF].is_on))
        self.dongle.ack = False  # le dongle n'acquitte plus rien
        with self.assertRaises(EdisioError):
            await hub.async_turn_on(ON_OFF)
        self.assertEqual(seen, [True, False])  # optimiste d'abord, puis annulé
        self.assertFalse(hub.states[ON_OFF].is_on)

    async def test_turn_off(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF, on=True)])
        await self.settle()
        await hub.async_turn_off(DIMMER)
        self.assertEqual(len(self.dongle.commands(0x02, DIMMER)), 1)
        self.assertFalse(hub.states[DIMMER].is_on)
        await hub.async_turn_off(ON_OFF)
        self.assertFalse(self.modules[ON_OFF].on)

    async def test_dimmer_configured_as_on_off_is_read_and_switched_with_on(self):
        # mode variateur coupé dans le module : DIM ignoré, on le configure « on/off »
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=False, step=64),
                               SimModule(ON_OFF, KIND_ON_OFF, on=False)])
        hub.devices[DIMMER] = DeviceConfig(DIMMER, "Salon", KIND_ON_OFF)
        await hub.async_refresh(DIMMER)
        self.assertTrue(hub.states[DIMMER].available)
        self.assertFalse(hub.states[DIMMER].is_on)
        await hub.async_turn_on(DIMMER)
        self.assertEqual(len(self.dongle.commands(0x01, DIMMER)), 1)
        self.assertEqual(self.dongle.commands(0x04, DIMMER), [])
        await wait_until(lambda: hub.states[DIMMER].is_on and not hub._expected)

    async def test_dimmer_with_dimming_disabled_is_switched_with_on(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=False, step=10),
                               SimModule(ON_OFF, KIND_ON_OFF, on=False)],
                              light_options={DIMMER: {"dimming": False}})
        await self.settle()
        self.assertFalse(hub.devices[DIMMER].dimmable)
        self.assertIsNone(hub.states[DIMMER].brightness)  # niveau lu ignoré
        await hub.async_turn_on(DIMMER, 128)
        self.assertEqual(len(self.dongle.commands(0x01, DIMMER)), 1)
        self.assertEqual(self.dongle.commands(0x04, DIMMER), [])
        await wait_until(lambda: hub.states[DIMMER].is_on and not hub._expected)

    async def test_timer_light_is_read_back_after_its_delay(self):
        hub = await self.make(light_options={ON_OFF: {"timer": 2}},
                              timer_unit=0.1, timer_margin=0.05, timer_recheck=0.1)
        await self.settle()
        await hub.async_turn_on(ON_OFF)
        await wait_until(lambda: not hub._expected)
        self.modules[ON_OFF].on = False  # la minuterie du module l'éteint
        queries = len(self.dongle.commands(0x20, ON_OFF))
        await wait_until(lambda: hub.states[ON_OFF].is_on is False, timeout=2)
        self.assertEqual(len(self.dongle.commands(0x20, ON_OFF)), queries + 1)
        await asyncio.sleep(0.4)
        self.assertEqual(len(self.dongle.commands(0x20, ON_OFF)), queries + 1)  # plus rien ensuite

    async def test_timer_rechecks_a_light_still_on_a_few_times(self):
        hub = await self.make(light_options={ON_OFF: {"timer": 2}},
                              timer_unit=0.05, timer_margin=0, timer_recheck=0.05, timer_rechecks=2)
        await self.settle()
        await hub.async_turn_on(ON_OFF)
        await wait_until(lambda: not hub._expected)
        queries = len(self.dongle.commands(0x20, ON_OFF))
        await asyncio.sleep(0.8)
        self.assertEqual(len(self.dongle.commands(0x20, ON_OFF)), queries + 3)  # 1 + 2 nouveaux essais

    async def test_timer_check_starts_when_a_read_finds_the_light_on(self):
        hub = await self.make(light_options={ON_OFF: {"timer": 2}}, timer_unit=0.1, timer_margin=0)
        await self.settle()
        self.assertNotIn(("timer", ON_OFF), hub._timers)
        self.modules[ON_OFF].on = True  # allumée par un bouton
        await hub.async_refresh(ON_OFF)
        self.assertIn(("timer", ON_OFF), hub._timers)
        await hub.async_turn_off(ON_OFF)
        self.assertNotIn(("timer", ON_OFF), hub._timers)  # éteinte : plus de relecture prévue

    async def test_no_timer_check_without_timer(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(ON_OFF)
        self.assertNotIn(("timer", ON_OFF), hub._timers)

    async def test_light_settings_round_trip(self):
        config = DeviceConfig.from_dict({"pid": DIMMER, "name": "Salon", "kind": "dimmer",
                                         "dimming": False, "timer": 5})
        self.assertEqual((config.dimming, config.timer, config.dimmable), (False, 5, False))
        self.assertEqual(DeviceConfig.from_dict(config.as_dict()), config)
        old = DeviceConfig.from_dict({"pid": DIMMER, "name": "Salon", "kind": "dimmer"})
        self.assertEqual((old.dimming, old.timer, old.dimmable), (True, 0, True))

    async def test_on_off_light_ignores_brightness(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(ON_OFF, 77)
        self.assertEqual(len(self.dongle.commands(0x01, ON_OFF)), 1)
        self.assertEqual(self.dongle.commands(0x04, ON_OFF), [])
        self.assertTrue(self.modules[ON_OFF].on)

    async def test_brightness_zero_turns_off(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        await hub.async_turn_on(DIMMER, 0)
        self.assertEqual(len(self.dongle.commands(0x02, DIMMER)), 1)
        self.assertEqual(self.dongle.commands(0x04, DIMMER), [])

    async def test_light_listener_is_called_and_removable(self):
        hub = await self.make()
        calls = []
        remove = hub.add_light_listener(ON_OFF, lambda: calls.append(1))
        await self.settle()
        self.assertTrue(calls)
        remove()
        before = len(calls)
        await hub.async_turn_on(ON_OFF)
        self.assertEqual(len(calls), before)

    async def test_unavailable_after_repeated_failures_then_recovers(self):
        hub = await self.make(unavailable_after=3)
        await self.settle()
        self.dongle.silent.add(ON_OFF)
        for _ in range(2):
            self.assertFalse(await hub.async_refresh(ON_OFF))
        self.assertTrue(hub.states[ON_OFF].available)
        await hub.async_refresh(ON_OFF)
        self.assertFalse(hub.states[ON_OFF].available)
        self.dongle.silent.clear()
        self.assertTrue(await hub.async_refresh(ON_OFF))
        self.assertTrue(hub.states[ON_OFF].available)

    # --- interrupteurs ----------------------------------------------------

    async def test_press_emits_event_and_refreshes_lights(self):
        hub = await self.make(switch_links=[(7, (DIMMER,))])
        await self.settle()
        events = []
        hub.add_button_listener(lambda *a: events.append(a))
        self.modules[DIMMER].on = True  # un interrupteur appairé a allumé le variateur
        self.feed(Frame(SWITCH, 7, 1, 30, 1, 0, 0x03))
        await wait_until(lambda: hub.states[DIMMER].is_on)
        self.assertEqual(events, [(SWITCH, 7, "toggle", {"action": "toggle"})])

    async def test_press_refreshes_only_the_lights_linked_to_the_button(self):
        hub = await self.make(switch_links=[(7, (ON_OFF,)), (8, (DIMMER,))])
        await self.settle()
        before = len(self.dongle.commands(0x20, DIMMER))
        self.modules[ON_OFF].on = True
        self.feed(Frame(SWITCH, 7, 1, 30, 1, 0, 0x03))
        await wait_until(lambda: hub.states[ON_OFF].is_on)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.dongle.commands(0x20, DIMMER)), before)  # pas relu

    async def test_press_on_an_unlinked_button_refreshes_nothing(self):
        hub = await self.make(switch_links=[(8, (DIMMER,))])
        await self.settle()
        events = []
        hub.add_button_listener(lambda *a: events.append(a))
        before = len(self.dongle.commands(0x20))
        self.feed(Frame(SWITCH, 7, 1, 30, 1, 0, 0x03))
        await wait_until(lambda: events)
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.dongle.commands(0x20)), before)

    def test_links_round_trip_and_legacy_targets(self):
        device = DeviceConfig.from_dict({"pid": SWITCH, "name": "I", "kind": "switch",
                                         "channels": [7, 8], "links": {"7": [ON_OFF], "8": []}})
        self.assertEqual(device.targets_for(7), (ON_OFF,))
        self.assertEqual(device.targets_for(8), ())
        self.assertEqual(device.as_dict()["links"], {"7": [ON_OFF]})
        legacy = DeviceConfig.from_dict({"pid": SWITCH, "name": "I", "kind": "switch",
                                         "channels": [7, 8], "targets": [DIMMER]})
        self.assertEqual((legacy.targets_for(7), legacy.targets_for(8)), ((DIMMER,), (DIMMER,)))

    # --- clé figée et interrogation -----------------------------------------

    async def test_frozen_dongle_is_detected_then_recovers(self):
        hub = await self.make()
        await self.settle()
        states = []
        hub.add_dongle_listener(states.append)
        self.assertTrue(hub.dongle_ok)
        self.dongle.ack = False
        await hub.async_refresh(DIMMER)
        await hub.async_refresh(ON_OFF)
        self.assertTrue(hub.dongle_ok)  # deux échecs : pas encore figée
        await hub.async_refresh(DIMMER)
        self.assertFalse(hub.dongle_ok)
        self.assertFalse(any(s.available for s in hub.states.values()))
        self.dongle.ack = True
        await hub.async_refresh(DIMMER)
        self.assertTrue(hub.dongle_ok)
        self.assertEqual(states, [False, True])

    async def test_a_silent_module_does_not_mean_a_frozen_dongle(self):
        hub = await self.make()
        await self.settle()
        self.dongle.silent.add(DIMMER)  # ACK du dongle, mais le module ne répond pas
        for _ in range(4):
            await hub.async_refresh(DIMMER)
        self.assertTrue(hub.dongle_ok)

    async def test_failed_command_counts_towards_a_frozen_dongle(self):
        hub = await self.make(frozen_after=1)
        await self.settle()
        self.dongle.ack = False
        with self.assertRaises(EdisioError):
            await hub.async_turn_off(ON_OFF)
        self.assertFalse(hub.dongle_ok)

    async def test_disabled_polling_only_checks_the_dongle_when_idle(self):
        clock = FakeClock()
        hub = await self.make(hub_clock=clock, poll_interval=0, watchdog_interval=1000,
                              watchdog_tick=0.1)
        await self.settle()
        queries = len(self.dongle.commands(0x20))
        await asyncio.sleep(1.2)  # le contrôle n'est pas encore dû
        self.assertEqual(len(self.dongle.commands(0x20)), queries)
        clock.now += 1000
        await wait_until(lambda: len(self.dongle.commands(0x20)) == queries + 1, timeout=2.5)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.dongle.commands(0x20)), queries + 1)  # une seule lumière lue

    async def test_poll_loop_survives_unexpected_errors(self):
        hub = await self.make(poll_interval=0.05)
        await self.settle()
        calls = []
        original = hub.async_refresh_all

        async def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("imprévu")
            await original()

        hub.async_refresh_all = flaky
        await wait_until(lambda: len(calls) >= 2)

    async def test_on_off_mode_ignores_shutter_frames(self):
        hub = await self.make()
        events = []
        hub.add_button_listener(lambda *a: events.append(a[2:]))
        self.feed(Frame(SWITCH, 8, 1, 30, 1, 0, 0x01), Frame(SWITCH, 8, 1, 25, 1, 0, 0x09),
                  Frame(SWITCH, 7, 1, 30, 1, 0, 0x02), Frame(SWITCH, 7, 1, 26, 1, 0, 0x0A))
        await asyncio.sleep(0.05)
        self.assertEqual(events, [("on", {"action": "on"}), ("off", {"action": "off"})])

    async def test_new_channels_are_discovered_once(self):
        hub = await self.make()
        found = []
        hub.add_channel_listener(lambda pid, ch: found.append((pid, ch)))
        clock = self.client._clock = FakeClock()
        for channel in (7, 8, 7):
            clock.now += 1
            self.feed(Frame(SWITCH, channel, 1, 30, 1, 0, 0x03))
            await asyncio.sleep(0.02)
        self.assertEqual(found, [(SWITCH, 7), (SWITCH, 8)])
        self.assertEqual(hub.devices[SWITCH].channels, (7, 8))

    async def test_long_press_events(self):
        client_clock = FakeClock()
        hub = await self.make(client_clock=client_clock)
        events = []
        hub.add_button_listener(lambda *a: events.append(a[2:]))
        for i in range(3):
            client_clock.now = i * 0.208
            self.feed(Frame(SWITCH, 7, 1, 29, 1, 0, 0x07))
            await asyncio.sleep(0.02)
        await wait_until(lambda: len(events) == 2)
        self.assertEqual(events, [("hold_start", {"action": "hold"}), ("hold_end", {"action": "hold"})])

    async def test_channels_2_and_5_report_mode_1_events(self):
        # canaux sans mode on/off : appui court TOGGLE et appui long DIM_A, même interrupteur en mode on/off
        client_clock = FakeClock()
        hub = await self.make(client_clock=client_clock)
        events = []
        hub.add_button_listener(lambda *a: events.append(a))
        for channel in (2, 5):
            client_clock.now += 1
            self.feed(Frame(SWITCH, channel, 1, 30, 1, 0, 0x03))
            for i in range(3):
                client_clock.now += 0.208
                self.feed(Frame(SWITCH, channel, 1, 29, 1, 0, 0x07))
                await asyncio.sleep(0.02)
            await wait_until(lambda: len(events) >= 3 * (1 if channel == 2 else 2))
        self.assertEqual([(e[1], e[2], e[3]["action"]) for e in events],
                         [(2, "toggle", "toggle"), (2, "hold_start", "hold"), (2, "hold_end", "hold"),
                          (5, "toggle", "toggle"), (5, "hold_start", "hold"), (5, "hold_end", "hold")])

    async def test_battery_only_from_first_frame_of_a_press(self):
        hub = await self.make()
        readings = []
        hub.add_battery_listener(SWITCH, readings.append)
        client_clock = self.client._clock = FakeClock()
        self.feed(Frame(SWITCH, 7, 1, 30, 1, 0, 0x02))
        client_clock.now += 1
        self.feed(Frame(SWITCH, 7, 1, 25, 1, 0, 0x0A))
        await asyncio.sleep(0.05)
        self.assertEqual(hub.battery_raw[SWITCH], 30)
        self.assertEqual(readings, [30])

    # --- découverte -------------------------------------------------------

    async def test_heard_devices_exclude_configured_ones(self):
        hub = await self.make()
        await self.settle()
        self.feed(Frame("11223344", 1, 0x02, 33, 5, 0, 0x21, b"\x02\x32"),   # appui sur R d'un variateur
                  Frame("99887766", 3, 1, 28, 1, 0, 0x03),                   # appui sur un bouton
                  Frame("55667788", 1, 0x06, 33, 5, 0, 0x21, b"\x01"),       # appui sur R d'un module on/off
                  Frame("00AABBCC", 1, 0x7F, 33, 5, 0, 0x21, b"\x01\x02"))   # type inconnu
        await asyncio.sleep(0.05)
        heard = {h.pid: h for h in hub.heard_unconfigured()}
        self.assertEqual({p: h.kind for p, h in heard.items()}, {
            "11223344": DeviceKind.DIMMER, "99887766": DeviceKind.BUTTON,
            "55667788": DeviceKind.ON_OFF, "00AABBCC": DeviceKind.UNKNOWN})
        self.assertEqual(heard["99887766"].channels, {3})
        self.assertNotIn(DIMMER, heard)
        self.assertNotIn(SWITCH, heard)

    # --- liaison ----------------------------------------------------------

    async def test_connection_loss_marks_lights_unavailable_once(self):
        hub = await self.make()
        await self.settle()
        lost = []
        hub.on_connection_lost = lambda: lost.append(1)
        self.dongle.reader.feed_eof()
        await wait_until(lambda: self.client.is_closed)
        with self.assertRaises(EdisioError):
            await hub.async_turn_off(DIMMER)
        with self.assertRaises(EdisioError):
            await hub.async_turn_off(ON_OFF)
        self.assertEqual(lost, [1])
        self.assertFalse(any(s.available for s in hub.states.values()))
        self.assertFalse(hub.connected)

    # --- vérification et renvoi des commandes -------------------------------

    async def test_lost_command_is_resent_until_applied(self):
        hub = await self.make(command_retries=2)
        await self.settle()
        self.dongle.drop_commands = 1
        await hub.async_turn_on(ON_OFF)
        await wait_until(lambda: self.modules[ON_OFF].on)
        await wait_until(lambda: ON_OFF not in hub._expected)
        self.assertEqual(len(self.dongle.commands(0x01, ON_OFF)), 2)

    async def test_gives_up_after_the_configured_retries(self):
        hub = await self.make(command_retries=2)
        await self.settle()
        self.dongle.drop_commands = 99
        await hub.async_turn_on(ON_OFF)
        await wait_until(lambda: ON_OFF not in hub._expected, timeout=4)
        self.assertEqual(len(self.dongle.commands(0x01, ON_OFF)), 3)  # 1 envoi + 2 renvois
        self.assertFalse(hub.states[ON_OFF].is_on)  # l'état affiché reflète le module

    async def test_dimmer_brightness_is_verified_by_step(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=False, step=10),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        self.dongle.drop_commands = 1
        await hub.async_turn_on(DIMMER, 128)
        await wait_until(lambda: self.modules[DIMMER].on and self.modules[DIMMER].step == 32)
        self.assertEqual(len(self.dongle.commands(0x04, DIMMER)), 2)

    async def test_off_is_verified_and_resent(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        self.dongle.drop_commands = 1
        await hub.async_turn_off(DIMMER)
        await wait_until(lambda: not self.modules[DIMMER].on)
        self.assertEqual(len(self.dongle.commands(0x02, DIMMER)), 2)

    async def test_applied_command_is_not_resent(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(ON_OFF)
        await wait_until(lambda: ON_OFF not in hub._expected)
        self.assertEqual(len(self.dongle.commands(0x01, ON_OFF)), 1)

    async def test_newer_command_replaces_the_pending_check(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(ON_OFF)
        await hub.async_turn_off(ON_OFF)
        await wait_until(lambda: ON_OFF not in hub._expected)
        self.assertEqual(len(self.dongle.commands(0x01, ON_OFF)), 1)
        self.assertFalse(self.modules[ON_OFF].on)

    async def test_stop_cancels_pending_work(self):
        hub = await self.make()
        await self.settle()
        await hub.async_turn_on(ON_OFF)  # planifie une interrogation de vérification
        await hub.async_stop()
        self.assertEqual(hub._timers, {})
        self.assertEqual(hub._tasks, set())


if __name__ == "__main__":
    unittest.main()
