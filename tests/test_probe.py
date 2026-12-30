import unittest

import conftest_path  # noqa: F401

from custom_components.ha_edisio.probe import _ranges, summarize, variants


class ProbeHelpersTests(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(variants(0, 255, 0, 0), [b""])
        self.assertEqual(variants(2, 4, 1, 0), [b"\x02", b"\x03", b"\x04"])
        self.assertEqual(variants(254, 255, 2, 7), [b"\xfe\x07", b"\xff\x07"])
        for bad in ((5, 4, 1), (0, 256, 1), (0, 1, 3)):
            with self.assertRaises(ValueError):
                variants(*bad, 0)

    def test_ranges_are_compact_hexadecimal(self):
        self.assertEqual(_ranges([0, 1, 2, 5, 7, 8, 255]), "00-02, 05, 07-08, FF")
        self.assertEqual(_ranges([]), "")

    def test_summary_groups_identical_replies(self):
        sends = [
            {"data": "00", "ack_after": 1, "replies": ["29 0064 (MID 06)", "29 0064 (MID 06)"]},
            {"data": "01", "ack_after": None, "replies": []},
            {"data": "02", "ack_after": 2, "replies": ["29 0164 (MID 06)"]},
        ]
        summary = summarize(sends)
        self.assertEqual((summary["sends"], summary["no_ack"], summary["answered"]), (3, 1, 2))
        self.assertEqual(summary["replies"]["29 0064 (MID 06)"], {"count": 1, "first_byte": "00"})
        self.assertEqual(summary["silent_first_byte"], "01")


if __name__ == "__main__":
    unittest.main()
