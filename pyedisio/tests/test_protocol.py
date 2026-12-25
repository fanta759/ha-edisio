import unittest

from pyedisio.protocol import (
    Ack,
    Command,
    Frame,
    FrameParser,
    Junk,
    ProtocolError,
    command_frame,
    normalize_pid,
    query_frame,
)
from samples import *


def raw(hex_text):
    return bytes.fromhex(hex_text)


class FrameTests(unittest.TestCase):
    def test_roundtrip_all_real_frames(self):
        for sample in ALL_FRAMES:
            self.assertEqual(Frame.from_bytes(raw(sample)).to_bytes().hex().upper(), sample)

    def test_button_fields(self):
        f = Frame.from_bytes(raw(BUTTON_FIRST))
        self.assertEqual((f.pid, f.cid, f.mid, f.bl, f.rmax, f.rc, f.cmd, f.data),
                         ("AB000004", 3, 1, 28, 1, 0, 3, b""))

    def test_data_ending_with_footer_byte(self):
        # niveau 100 = 0x64, identique au premier octet de la fin de trame
        f = Frame.from_bytes(raw(DIMMER_ON_100))
        self.assertEqual(f.data, b"\x02\x64")

    def test_builders_match_real_transmitted_frames(self):
        self.assertEqual(command_frame("AB000002", Command.ON).to_bytes().hex().upper(), TX_ON)
        self.assertEqual(command_frame("AB000001", Command.OFF).to_bytes().hex().upper(), TX_OFF_DIMMER)
        self.assertEqual(command_frame("AB000001", Command.DIM, data=b"\x32").to_bytes().hex().upper(), TX_DIM_50)
        self.assertEqual(command_frame("AB000001", Command.DIM, data=b"\x64").to_bytes().hex().upper(), TX_DIM_100)
        self.assertEqual(query_frame("AB000001").to_bytes().hex().upper(), TX_QUERY)

    def test_duplicate_key_ignores_rc_bl_rmax(self):
        a = Frame("AB000001", 1, 1, 30, 1, 0, 3)
        b = Frame("AB000001", 1, 1, 31, 5, 2, 3)
        self.assertEqual(a.key, b.key)

    def test_invalid_frames(self):
        for bad in (b"", raw("6C7663AA"), raw("0000" + BUTTON_FIRST), raw(BUTTON_FIRST)[:-1]):
            with self.assertRaises(ProtocolError):
                Frame.from_bytes(bad)

    def test_field_validation(self):
        with self.assertRaises(ValueError):
            Frame("AB000001", 256, 1, 0, 0, 0, 0)

    def test_normalize_pid(self):
        self.assertEqual(normalize_pid("ab-00-00-01"), "AB000001")
        self.assertEqual(normalize_pid("AB 00 00 01"), "AB000001")
        for bad in ("5D3A01", "AB000001FF", "ZZZZZZZZ", ""):
            with self.assertRaises(ValueError):
                normalize_pid(bad)


class ParserTests(unittest.TestCase):
    def test_stream_byte_by_byte(self):
        stream = raw(ACK + DIMMER_ON_50 + ACK + BUTTON_FIRST + BUTTON_FIRST)
        parser = FrameParser()
        items = []
        for byte in stream:
            items += parser.feed(bytes([byte]))
        frames = [i for i in items if isinstance(i, Frame)]
        acks = [i for i in items if isinstance(i, Ack)]
        self.assertEqual([f.to_bytes().hex().upper() for f in frames],
                         [DIMMER_ON_50, BUTTON_FIRST, BUTTON_FIRST])
        self.assertEqual(len(acks), 2)
        self.assertEqual(parser.flush(), [])

    def test_ack_split_across_reads_is_recognised(self):
        parser = FrameParser()
        self.assertEqual(parser.feed(raw("7168")), [])
        self.assertEqual(parser.feed(raw("0201")), [Ack()])

    def test_junk_is_reported_not_lost(self):
        parser = FrameParser()
        items = parser.feed(raw("99AABB" + BUTTON_FIRST))
        self.assertEqual(items[0], Junk(raw("99AABB")))
        self.assertIsInstance(items[1], Frame)

    def test_flush_returns_leftover(self):
        parser = FrameParser()
        self.assertEqual(parser.feed(raw("99")), [])
        self.assertEqual(parser.flush(), [Junk(raw("99"))])
        self.assertEqual(parser.flush(), [])

    def test_resynchronises_after_corrupt_header(self):
        parser = FrameParser()
        items = parser.feed(raw("6C7663") + bytes(90) + raw(DIMMER_ON_50))
        frames = [i for i in items if isinstance(i, Frame)]
        self.assertEqual([f.to_bytes().hex().upper() for f in frames], [DIMMER_ON_50])

    def test_command_enum_values(self):
        self.assertEqual([int(c) for c in Command],
                         [0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x09, 0x0A, 0x20, 0x21, 0x23, 0x29])
        # jamais SAVE_CUSTOM (écriture des paramètres) ni DEL_ALL (effacement des appairages)
        self.assertFalse({0x24, 0x18} & {int(c) for c in Command})


if __name__ == "__main__":
    unittest.main()
