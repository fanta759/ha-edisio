import unittest

from pyedisio.devices import (
    ButtonAction,
    ButtonEvent,
    DeviceKind,
    DimmerStatus,
    OnOffStatus,
    RawStatus,
    decode_button_event,
    decode_status,
    kind_for_mid,
)
from pyedisio.protocol import Frame
from samples import *


def frame(sample):
    return Frame.from_bytes(bytes.fromhex(sample))


class StatusTests(unittest.TestCase):
    def test_on_off_module(self):
        self.assertEqual(decode_status(frame(ONOFF_ON)), OnOffStatus("AB000002", True))
        self.assertEqual(decode_status(frame(ONOFF_OFF)), OnOffStatus("AB000002", False))

    def test_dimmer_states(self):
        s = decode_status(frame(DIMMER_ON_0))
        self.assertEqual((s.is_on, s.level_percent, s.step, s.brightness), (True, 0, 0, 1))
        s = decode_status(frame(DIMMER_ON_50))
        self.assertEqual((s.is_on, s.level_percent, s.step, s.brightness), (True, 50, 32, 128))
        s = decode_status(frame(DIMMER_ON_100))
        self.assertEqual((s.is_on, s.level_percent, s.step, s.brightness), (True, 100, 64, 255))
        s = decode_status(frame(DIMMER_ON_23))
        self.assertEqual((s.level_percent, s.step), (23, 15))

    def test_dimmer_keeps_level_when_off(self):
        s = decode_status(frame(DIMMER_OFF_50))
        self.assertEqual((s.is_on, s.level_percent, s.step), (False, 50, 32))
        s = decode_status(frame(DIMMER_OFF_4))
        self.assertEqual((s.is_on, s.level_percent, s.step), (False, 4, 3))

    def test_unknown_or_malformed_status_is_raw(self):
        f = Frame("11223344", 1, 0x7F, 33, 5, 0, 0x21, b"\x01\x02")
        self.assertEqual(decode_status(f), RawStatus("11223344", 0x7F, b"\x01\x02"))
        bad_length = Frame("AB000001", 1, 0x02, 33, 5, 0, 0x21, b"\x02")
        self.assertIsInstance(decode_status(bad_length), RawStatus)

    def test_kind_override(self):
        f = Frame("11223344", 1, 0x7F, 33, 5, 0, 0x21, b"\x01")
        self.assertEqual(decode_status(f, DeviceKind.ON_OFF), OnOffStatus("11223344", True))

    def test_announced_kind_wins_over_configured_kind(self):
        # variateur dont le mode variateur est coupé, configuré « on/off » : il répond en variateur
        s = decode_status(frame(DIMMER_ON_50), DeviceKind.ON_OFF)
        self.assertEqual((type(s), s.is_on), (DimmerStatus, True))

    def test_non_status_frame_rejected(self):
        with self.assertRaises(ValueError):
            decode_status(frame(BUTTON_FIRST))

    def test_kinds(self):
        self.assertEqual(kind_for_mid(0x01), DeviceKind.BUTTON)
        self.assertEqual(kind_for_mid(0x02), DeviceKind.DIMMER)
        self.assertEqual(kind_for_mid(0x06), DeviceKind.ON_OFF)
        self.assertEqual(kind_for_mid(0x55), DeviceKind.UNKNOWN)


class ButtonTests(unittest.TestCase):
    def test_button_press(self):
        ev = decode_button_event(frame(BUTTON_FIRST))
        self.assertEqual(ev, ButtonEvent("AB000004", 3, 3, 28))
        self.assertTrue(ev.is_press)

    def test_second_switch(self):
        ev = decode_button_event(frame(BUTTON_SECOND))
        self.assertEqual((ev.pid, ev.channel, ev.battery_raw), ("AB000003", 1, 31))

    @staticmethod
    def press(channel, command, bl=30):
        """Trame reconstruite d'après les ButtonEvent capturés (PID, canal, commande, BL)."""
        return decode_button_event(Frame("AB000003", channel, 1, bl, 1, 0, command))

    def test_toggle_mode_captured(self):
        # interrupteur en mode TOGGLE : appui court sur les canaux 7 et 8, puis appuis longs
        self.assertEqual(self.press(7, 3).action, ButtonAction.TOGGLE)
        self.assertEqual(self.press(8, 3).action, ButtonAction.TOGGLE)
        self.assertEqual(self.press(7, 7).action, ButtonAction.HOLD)
        self.assertTrue(self.press(7, 7, bl=26).is_hold)

    def test_on_off_mode_captured(self):
        # mode on/off : OFF puis 0x0A (volet), ON puis 0x09 (volet), appui long OFF (0x06) et ON (0x05)
        self.assertEqual(self.press(7, 2).action, ButtonAction.OFF)
        self.assertEqual(self.press(7, 10, bl=26).action, ButtonAction.SHUTTER_CLOSE)
        self.assertEqual(self.press(8, 1).action, ButtonAction.ON)
        self.assertEqual(self.press(8, 9, bl=25).action, ButtonAction.SHUTTER_OPEN)
        self.assertEqual(self.press(7, 6).action, ButtonAction.HOLD_DOWN)
        self.assertEqual(self.press(8, 5).action, ButtonAction.HOLD_UP)

    def test_press_hold_and_battery_flags(self):
        for command in (1, 2, 3):
            ev = self.press(7, command)
            self.assertTrue(ev.is_press and ev.battery_is_reliable and not ev.is_hold)
        for command in (5, 6, 7):
            ev = self.press(7, command)
            self.assertTrue(ev.is_hold and not ev.is_press and not ev.battery_is_reliable)
        for command in (9, 10):
            ev = self.press(7, command)
            self.assertFalse(ev.is_press or ev.is_hold or ev.battery_is_reliable)
            self.assertTrue(ev.is_shutter)

    def test_unknown_command_is_kept(self):
        ev = self.press(7, 0x0B)
        self.assertEqual((ev.action, ev.command, ev.is_press), (ButtonAction.UNKNOWN, 0x0B, False))

    def test_not_a_button(self):
        self.assertIsNone(decode_button_event(frame(DIMMER_ON_50)))


if __name__ == "__main__":
    unittest.main()
