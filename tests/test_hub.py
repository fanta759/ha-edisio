import asyncio
import unittest

import conftest_path  # noqa: F401  (doit précéder les imports du composant)

from custom_components.edisio.const import KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH
from custom_components.edisio.hub import DeviceConfig, EdisioHub
from custom_components.edisio.pyedisio import DeviceKind, EdisioClient, EdisioError, levels
from custom_components.edisio.pyedisio.protocol import Frame

ACK = bytes.fromhex("71680201")
DIMMER, ON_OFF, SWITCH = "AB000001", "AB000002", "AB000003"


class FakeClock:
    now = 100.0

    def __call__(self):
        return self.now


class SimModule:
    """Module simulé avec les comportements constatés sur le matériel."""

    def __init__(self, pid, kind, on=False, step=32):
        self.pid, self.kind, self.on, self.step = pid, kind, on, step

    @property
    def mid(self):
        return 0x02 if self.kind == KIND_DIMMER else 0x06

    def status_data(self):
        if self.kind == KIND_DIMMER:
            return bytes([2 if self.on else 0, levels.reported_from_step(self.step)])
        return bytes([1 if self.on else 0])

    def on_command(self):
        if self.kind == KIND_DIMMER and self.on:
            self.step = levels.STEPS  # ON sur un variateur déjà allumé : 100 %
        self.on = True

    def dim_command(self, percent):
        self.step, self.on = levels.step_from_percent(percent), True


class FakeDongle:
    """Faux dongle : ACK de chaque trame, applique les commandes, répond aux interrogations."""

    def __init__(self, modules):
        self.reader = asyncio.StreamReader()
        self.modules = {m.pid: m for m in modules}
        self.written = []
        self.silent = set()
        self.drop_commands = 0  # commandes acquittées mais pas appliquées par le module

    def write(self, data):
        self.written.append(Frame.from_bytes(bytes(data)))
        frame = self.written[-1]
        reply = ACK
        module = self.modules.get(frame.pid)
        if module is not None:
            lost = frame.cmd in (0x01, 0x02, 0x04) and self.drop_commands > 0
            if lost:
                self.drop_commands -= 1
            if frame.cmd == 0x20 and frame.pid not in self.silent:
                reply += Frame(frame.pid, 1, module.mid, 0x21, 5, 0, 0x21,
                               module.status_data()).to_bytes()
            elif frame.cmd == 0x01 and not lost:
                module.on_command()
            elif frame.cmd == 0x02 and not lost:
                module.on = False
            elif frame.cmd == 0x04 and not lost:
                module.dim_command(frame.data[0])
        asyncio.get_running_loop().call_later(0.003, self._feed, reply)

    def _feed(self, data):
        if not self.reader._eof:  # la clé est débranchée : plus rien n'arrive
            self.reader.feed_data(data)

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass

    def commands(self, cmd, pid=None):
        return [f for f in self.written if f.cmd == cmd and (pid is None or f.pid == pid)]


async def wait_until(predicate, timeout=1.5):
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition non atteinte à temps")
        await asyncio.sleep(0.01)


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, modules=None, *, hub_clock=None, client_clock=None, poll_interval=1000, **hub_kwargs):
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
        devices = [DeviceConfig(DIMMER, "Salon", KIND_DIMMER),
                   DeviceConfig(ON_OFF, "Couloir", KIND_ON_OFF),
                   DeviceConfig(SWITCH, "Interrupteur", KIND_SWITCH)]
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

    async def test_turn_on_when_already_on_sends_nothing(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])
        self.assertEqual(self.modules[DIMMER].step, 32)  # pas passé à 100 %

    async def test_turn_on_when_off_restores_memorised_level(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=False, step=20),
                               SimModule(ON_OFF, KIND_ON_OFF)])
        await self.settle()
        await hub.async_turn_on(DIMMER)
        self.assertEqual(len(self.dongle.commands(0x01, DIMMER)), 1)
        await wait_until(lambda: hub.states[DIMMER].brightness == levels.brightness_from_step(20))
        self.assertTrue(hub.states[DIMMER].is_on)

    async def test_stale_state_is_rechecked_before_on(self):
        clock = FakeClock()
        hub = await self.make(hub_clock=clock)
        await self.settle()
        self.assertFalse(hub.states[DIMMER].is_on)
        self.modules[DIMMER].on = True  # allumé à l'interrupteur, le hub ne le sait pas
        clock.now += 10
        await hub.async_turn_on(DIMMER)
        self.assertEqual(self.dongle.commands(0x01, DIMMER), [])
        self.assertEqual(self.modules[DIMMER].step, 32)
        self.assertTrue(hub.states[DIMMER].is_on)

    async def test_turn_off(self):
        hub = await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                               SimModule(ON_OFF, KIND_ON_OFF, on=True)])
        await self.settle()
        await hub.async_turn_off(DIMMER)
        self.assertEqual(len(self.dongle.commands(0x02, DIMMER)), 1)
        self.assertFalse(hub.states[DIMMER].is_on)
        await hub.async_turn_off(ON_OFF)
        self.assertFalse(self.modules[ON_OFF].on)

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
        hub = await self.make()
        await self.settle()
        events = []
        hub.add_button_listener(lambda *a: events.append(a))
        self.modules[DIMMER].on = True  # un interrupteur appairé a allumé le variateur
        self.feed(Frame(SWITCH, 7, 1, 30, 1, 0, 0x03))
        await wait_until(lambda: hub.states[DIMMER].is_on)
        self.assertEqual(events, [(SWITCH, 7, "toggle", {"action": "toggle"})])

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
