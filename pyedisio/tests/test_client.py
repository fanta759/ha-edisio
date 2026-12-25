import asyncio
import unittest

from pyedisio import (
    ButtonAction,
    ButtonEvent,
    ButtonHold,
    ConnectionClosedError,
    HoldPhase,
    DimmerStatus,
    EdisioClient,
    NoAckError,
    NoReplyError,
    OnOffStatus,
)
from pyedisio.protocol import Command, command_frame
from samples import *

ACK_BYTES = bytes.fromhex(ACK)


class FakeClock:
    now = 0.0

    def __call__(self):
        return self.now


def raw(sample):
    return bytes.fromhex(sample)


class FakeLink:
    """Faux dongle : fait office de writer et alimente le reader d'après un scénario."""

    def __init__(self, responder=None):
        self.reader = asyncio.StreamReader()
        self.written = []
        self._responder = responder or (lambda data, n: None)

    def write(self, data):
        self.written.append(bytes(data))
        reply = self._responder(bytes(data), len(self.written))
        if reply:
            asyncio.get_running_loop().call_later(0.005, self.reader.feed_data, reply)

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass

    def hex_written(self):
        return [w.hex().upper() for w in self.written]


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, responder=None, **kwargs):
        link = FakeLink(responder)
        options = dict(ack_timeout=0.05, report_timeout=0.2)
        options.update(kwargs)
        client = EdisioClient(link.reader, link, **options)
        await client.start()
        self.addAsyncCleanup(client.close)
        events = []
        client.add_listener(events.append)
        return client, link, events

    async def test_send_retries_until_ack(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES if n == 2 else None)
        attempts = await client.send_frame(command_frame("AB000002", Command.ON))
        self.assertEqual(attempts, 2)
        self.assertEqual(link.hex_written(), [TX_ON, TX_ON])

    async def test_send_gives_up_after_retries(self):
        client, link, _ = await self.make(retries=2)
        with self.assertRaises(NoAckError):
            await client.turn_on("AB000002")
        self.assertEqual(len(link.written), 3)

    async def test_silent_sends_count_until_an_ack(self):
        acking = {"on": False}
        client, link, _ = await self.make(lambda d, n: ACK_BYTES if acking["on"] else None, retries=1)
        for expected in (1, 2):
            with self.assertRaises(NoAckError):
                await client.turn_on("AB000002")
            self.assertEqual(client.silent_sends, expected)
        acking["on"] = True
        await client.turn_on("AB000002")
        self.assertEqual(client.silent_sends, 0)

    async def test_read_custom_collects_every_reply_of_the_module(self):
        from pyedisio.protocol import Frame, read_custom_frame
        report = Frame("AB000001", 1, 0x02, 0x21, 0x05, 0x00, Command.REPORT_CUSTOM, b"\x00\x64")
        other = Frame("AB000009", 1, 0x02, 0x21, 0x05, 0x00, Command.REPORT_CUSTOM, b"\x00\x64")

        def responder(data, n):
            # ACK puis deux fois la même réponse (doublon radio) et une trame d'un autre module
            return ACK_BYTES + report.to_bytes() + report.to_bytes() + other.to_bytes()

        client, link, _ = await self.make(responder)
        attempts, frames = await client.read_custom("ab000001", b"\x07", wait=0.1)
        self.assertEqual(attempts, 1)
        self.assertEqual(link.written, [read_custom_frame("AB000001", b"\x07").to_bytes()])
        self.assertEqual(frames, [report, report])
        self.assertEqual(link.written[0][12], 0x23)  # toujours READ_CUSTOM

    async def test_read_custom_refuses_long_data(self):
        client, _, _ = await self.make()
        with self.assertRaises(ValueError):
            await client.read_custom("AB000001", b"\x00" * 5)

    async def test_write_error_means_connection_closed(self):
        client, link, _ = await self.make()

        def broken(data):
            raise OSError("device reports readiness to read but returned no data")

        link.write = broken
        with self.assertRaises(ConnectionClosedError):
            await client.turn_on("AB000002")
        self.assertTrue(client.is_closed)
        self.assertEqual(client.silent_sends, 0)  # une clé débranchée n'est pas une clé figée

    async def test_commands_emit_verified_frames(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES)
        await client.turn_on("AB000002")
        await client.turn_off("AB000001")
        await client.set_level("AB000001", 50)
        self.assertEqual(link.hex_written(), [TX_ON, TX_OFF_DIMMER, TX_DIM_50])

    async def test_set_brightness_uses_steps(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES)
        await client.set_brightness("AB000001", 128)
        await client.set_brightness("AB000001", 255)
        await client.set_brightness("AB000001", 0)
        self.assertEqual(link.hex_written(), [TX_DIM_50, TX_DIM_100, TX_OFF_DIMMER])

    async def test_value_validation(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES)
        for call in (client.set_level("AB000001", 101), client.set_brightness("AB000001", 256)):
            with self.assertRaises(ValueError):
                await call
        self.assertEqual(link.written, [])

    async def test_query_dimmer_ignores_radio_duplicates(self):
        reply = ACK_BYTES + raw(DIMMER_ON_50) * 3
        client, link, events = await self.make(lambda d, n: reply)
        status = await client.query_status("ab-00-00-01")
        await asyncio.sleep(0.05)
        self.assertEqual(link.hex_written(), [TX_QUERY])
        self.assertEqual(status, DimmerStatus("AB000001", True, 50, 32))
        self.assertEqual(len([e for e in events if isinstance(e, DimmerStatus)]), 1)

    async def test_identical_replies_close_together_each_answer_their_query(self):
        # deux états identiques à 10 ms d'écart : le dédoublonnage ne doit pas priver la 2e requête de réponse
        client, link, _ = await self.make(lambda d, n: ACK_BYTES + raw(ONOFF_OFF), dedupe_window=0.15)
        first = await client.query_status("AB000002")
        second = await client.query_status("AB000002")
        self.assertEqual(first, second)
        self.assertEqual(len(link.written), 2)

    async def test_query_on_off_module(self):
        client, _, _ = await self.make(lambda d, n: ACK_BYTES + raw(ONOFF_OFF))
        self.assertEqual(await client.query_status("AB000002"), OnOffStatus("AB000002", False))

    async def test_query_repeats_when_module_is_silent(self):
        def responder(data, n):
            return ACK_BYTES if n == 1 else ACK_BYTES + raw(DIMMER_OFF_50)

        client, link, _ = await self.make(responder, report_timeout=0.1)
        status = await client.query_status("AB000001")
        self.assertFalse(status.is_on)
        self.assertEqual(len(link.written), 2)

    async def test_query_without_reply_raises(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES, report_timeout=0.05, query_retries=1)
        with self.assertRaises(NoReplyError):
            await client.query_status("AB000001")
        self.assertEqual(len(link.written), 2)

    async def test_button_copies_are_one_event(self):
        clock = type("Clock", (), {"now": 0.0, "__call__": lambda self: self.now})()
        client, link, events = await self.make(clock=clock)
        link.reader.feed_data(raw(BUTTON_FIRST) * 3)
        await asyncio.sleep(0.02)
        self.assertEqual(events, [ButtonEvent("AB000004", 3, 3, 28)])
        clock.now = 1.0  # second appui, une seconde plus tard
        link.reader.feed_data(raw(BUTTON_FIRST) * 3)
        await asyncio.sleep(0.02)
        self.assertEqual(len(events), 2)

    async def test_two_different_buttons_are_not_merged(self):
        client, link, events = await self.make()
        link.reader.feed_data(raw(BUTTON_FIRST) + raw(BUTTON_SECOND))
        await asyncio.sleep(0.02)
        self.assertEqual([e.pid for e in events], ["AB000004", "AB000003"])

    async def test_on_and_off_buttons_are_not_merged(self):
        # Mode on/off des interrupteurs (canaux et commandes vus sur capture)
        from pyedisio.protocol import Frame
        client, link, events = await self.make()
        on = Frame("AB000004", 1, 1, 28, 1, 0, 0x01).to_bytes()
        off = Frame("AB000004", 2, 1, 28, 1, 0, 0x02).to_bytes()
        link.reader.feed_data(on * 3 + off * 3)
        await asyncio.sleep(0.02)
        self.assertEqual([(e.channel, e.is_on, e.is_off) for e in events],
                         [(1, True, False), (2, False, True)])

    async def test_long_press_start_and_end(self):
        from pyedisio.protocol import Frame
        clock = FakeClock()
        client, link, events = await self.make(clock=clock, hold_timeout=0.1)
        hold = Frame("AB000003", 7, 1, 29, 1, 0, 0x07).to_bytes()
        for i in range(4):  # une trame toutes les 208 ms, chacune reçue en 3 copies
            clock.now = i * 0.208
            link.reader.feed_data(hold * 3)
            await asyncio.sleep(0.02)
        holds = [e for e in events if isinstance(e, ButtonHold)]
        self.assertEqual([h.phase for h in holds], [HoldPhase.START])
        self.assertEqual(len([e for e in events if isinstance(e, ButtonEvent)]), 4)
        await asyncio.sleep(0.15)
        holds = [e for e in events if isinstance(e, ButtonHold)]
        self.assertEqual([h.phase for h in holds], [HoldPhase.START, HoldPhase.END])
        self.assertEqual((holds[0].pid, holds[0].channel, holds[0].action),
                         ("AB000003", 7, ButtonAction.HOLD))

    async def test_hold_up_and_hold_down_are_tracked_separately(self):
        from pyedisio.protocol import Frame
        clock = FakeClock()
        client, link, events = await self.make(clock=clock, hold_timeout=0.05)
        link.reader.feed_data(Frame("AB000003", 8, 1, 28, 1, 0, 0x05).to_bytes())
        link.reader.feed_data(Frame("AB000003", 7, 1, 28, 1, 0, 0x06).to_bytes())
        await asyncio.sleep(0.15)
        holds = [(h.channel, h.action, h.phase) for h in events if isinstance(h, ButtonHold)]
        self.assertEqual(holds, [
            (8, ButtonAction.HOLD_UP, HoldPhase.START),
            (7, ButtonAction.HOLD_DOWN, HoldPhase.START),
            (8, ButtonAction.HOLD_UP, HoldPhase.END),
            (7, ButtonAction.HOLD_DOWN, HoldPhase.END),
        ])

    async def test_short_press_never_starts_a_hold(self):
        client, link, events = await self.make()
        link.reader.feed_data(raw(BUTTON_FIRST))
        await asyncio.sleep(0.05)
        self.assertEqual([e for e in events if isinstance(e, ButtonHold)], [])

    async def test_listener_can_be_removed_and_errors_are_isolated(self):
        client, link, events = await self.make()
        remove = client.add_listener(lambda e: 1 / 0)  # ne doit pas bloquer les autres
        link.reader.feed_data(raw(BUTTON_FIRST))
        await asyncio.sleep(0.02)
        self.assertEqual(len(events), 1)
        remove()

    async def test_tx_guard_delays_sending_after_a_reception(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES, tx_guard=0.15)
        loop = asyncio.get_running_loop()
        started = loop.time()
        link.reader.feed_data(raw(BUTTON_FIRST))
        await asyncio.sleep(0.02)
        await client.turn_on("AB000002")
        self.assertGreaterEqual(loop.time() - started, 0.14)

    async def test_tx_guard_can_be_changed_at_runtime(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES)
        self.assertEqual(client.tx_guard, 0.0)
        client.tx_guard = 0.12
        self.assertEqual(client.tx_guard, 0.12)
        client.tx_guard = -1
        self.assertEqual(client.tx_guard, 0.0)

    async def test_tx_guard_does_not_delay_without_a_recent_reception(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES, tx_guard=0.3)
        loop = asyncio.get_running_loop()
        started = loop.time()
        await client.turn_on("AB000002")
        self.assertLess(loop.time() - started, 0.2)

    async def test_is_closed_reflects_connection_state(self):
        client, link, _ = await self.make()
        self.assertFalse(client.is_closed)
        link.reader.feed_eof()
        await asyncio.sleep(0.05)
        self.assertTrue(client.is_closed)

    async def test_connection_loss_fails_pending_query(self):
        client, link, _ = await self.make(lambda d, n: ACK_BYTES)
        asyncio.get_running_loop().call_later(0.03, link.reader.feed_eof)
        with self.assertRaises(ConnectionClosedError):
            await client.query_status("AB000001")
        with self.assertRaises(ConnectionClosedError):
            await client.turn_on("AB000001")


if __name__ == "__main__":
    unittest.main()
