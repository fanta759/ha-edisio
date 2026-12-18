import asyncio
import json
import unittest

from sim import DIMMER, ON_OFF, SWITCH, SimModule, make_hub

from custom_components.edisio.const import KIND_DIMMER, KIND_ON_OFF
from custom_components.edisio.selftest import async_run_test


class SelfTestTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, modules=None, **kwargs):
        self.dongle, self.client, self.hub = await make_hub(modules, **kwargs)
        self.modules = self.dongle.modules
        self.addAsyncCleanup(self._close)

    async def _close(self):
        await self.hub.async_stop()
        await self.client.close()

    async def run_test(self, pid=DIMMER, **kwargs):
        options = dict(pause=0.01, check_delay=0.03)
        options.update(kwargs)
        return await async_run_test(self.hub, pid, **options)

    async def test_on_off_cycles_are_measured_and_checked(self):
        await self.make()
        result = await self.run_test(repetitions=2)
        json.dumps(result)  # sérialisable
        summary = result["summary"]
        self.assertEqual((summary["steps"], summary["applied"], summary["not_applied"]), (4, 4, 0))
        self.assertEqual([s["action"] for s in result["steps"]], ["OFF", "ON", "OFF", "ON"])
        self.assertTrue(all(isinstance(k, str) for k in summary["attempts"]))
        self.assertIsNotNone(summary["send_ms_avg"])
        self.assertEqual(result["device"], "Salon")
        self.assertTrue(self.modules[DIMMER].on)
        # le variateur était éteint : il est d'abord allumé pour que la 1re étape OFF change l'état
        self.assertTrue(result["settings"]["light_turned_on_first"])

    async def test_light_already_on_is_not_touched_before_the_test(self):
        await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32), SimModule(ON_OFF, KIND_ON_OFF)])
        result = await self.run_test(repetitions=1)
        self.assertFalse(result["settings"]["light_turned_on_first"])
        self.assertEqual(len(self.dongle.commands(0x01, DIMMER)), 1)  # seul le ON de l'étape 2

    async def test_brightness_steps_are_verified(self):
        await self.make()
        result = await self.run_test(mode="brightness", repetitions=3)
        self.assertEqual(result["summary"]["applied"], 3)
        self.assertTrue(all(s["action"].startswith("luminosité") for s in result["steps"]))
        self.assertEqual(self.modules[DIMMER].step, result["steps"][-1]["state"]["step"])

    async def test_query_mode_only_reads(self):
        await self.make()
        result = await self.run_test(mode="query", repetitions=3)
        self.assertTrue(all("read_ms" in s and "applied" not in s for s in result["steps"]))
        self.assertIsNotNone(result["summary"]["read_ms_avg"])
        self.assertEqual([f for f in self.dongle.written if f.cmd != 0x20], [])  # aucune commande émise

    async def test_a_lost_command_is_reported_as_not_applied(self):
        await self.make([SimModule(DIMMER, KIND_DIMMER, on=True, step=32),
                         SimModule(ON_OFF, KIND_ON_OFF)])
        self.dongle.drop_commands = 1
        result = await self.run_test(repetitions=1)
        self.assertEqual(result["summary"]["not_applied"], 1)
        self.assertEqual(result["summary"]["applied"], 1)
        self.assertFalse(result["steps"][0]["applied"])

    async def test_silent_module_counts_read_errors(self):
        await self.make()
        self.dongle.silent.add(DIMMER)
        result = await self.run_test(mode="query", repetitions=3)
        self.assertEqual(result["summary"]["read_errors"], 3)

    async def test_unacknowledged_commands_count_as_send_errors(self):
        await self.make()
        self.dongle.ack = False
        result = await self.run_test(repetitions=1)
        self.assertEqual(result["summary"]["send_errors"], 2)
        self.assertTrue(all("error" in s for s in result["steps"]))

    async def test_tx_guard_override_is_restored(self):
        await self.make(client_options={"tx_guard": 0.5})
        result = await self.run_test(repetitions=1, tx_guard=0.0)
        self.assertEqual(result["settings"]["tx_guard_s"], 0.0)
        self.assertEqual(self.client.tx_guard, 0.5)

    async def test_states_are_refreshed_afterwards(self):
        await self.make()
        await self.run_test(repetitions=1)
        self.assertEqual(self.hub.states[DIMMER].is_on, self.modules[DIMMER].on)

    async def test_impossible_combinations_are_refused(self):
        await self.make()
        with self.assertRaises(ValueError):
            await self.run_test(pid=ON_OFF, mode="brightness")
        with self.assertRaises(ValueError):
            await self.run_test(mode="unknown")
        with self.assertRaises(ValueError):
            await self.run_test(pid=SWITCH)

    async def test_only_one_test_at_a_time(self):
        await self.make()
        first = asyncio.ensure_future(self.run_test(repetitions=2))
        await asyncio.sleep(0.05)
        with self.assertRaises(RuntimeError):
            await self.run_test()
        await first


if __name__ == "__main__":
    unittest.main()
