import unittest

from pyedisio import (
    MODE2_OFF_CHANNELS,
    MODE2_ON_CHANNELS,
    SWITCH_LAYOUTS,
    ButtonEvent,
    channels_for_buttons,
    mode2_role,
    smallest_layout_containing,
)


class SwitchLayoutTests(unittest.TestCase):
    def test_layouts_match_the_user_notice(self):
        self.assertEqual(SWITCH_LAYOUTS, {
            1: (5,), 2: (4, 6), 3: (2, 7, 8), 4: (1, 3, 7, 8), 5: (1, 3, 5, 7, 8)})

    def test_channels_for_buttons(self):
        self.assertEqual(channels_for_buttons(2), (4, 6))
        for bad in (0, 6, -1):
            with self.assertRaises(ValueError):
                channels_for_buttons(bad)

    def test_every_layout_uses_the_eight_button_board(self):
        for layout in SWITCH_LAYOUTS.values():
            self.assertTrue(set(layout) <= set(range(1, 9)))
            self.assertEqual(list(layout), sorted(layout))

    def test_mode2_roles(self):
        self.assertEqual({c: mode2_role(c) for c in range(1, 9)},
                         {1: "off", 2: None, 3: "on", 4: "off", 5: None, 6: "on", 7: "off", 8: "on"})
        self.assertFalse(MODE2_OFF_CHANNELS & MODE2_ON_CHANNELS)
        self.assertEqual(MODE2_OFF_CHANNELS | MODE2_ON_CHANNELS, {1, 3, 4, 6, 7, 8})

    def test_roles_agree_with_captures(self):
        # captures : canal 7 = bouton OFF (commande 2), canal 8 = bouton ON (commande 1)
        self.assertEqual(ButtonEvent("AB000003", 7, 2, 30).mode2_role, "off")
        self.assertEqual(ButtonEvent("AB000003", 8, 1, 30).mode2_role, "on")

    def test_channels_2_and_5_keep_mode_1_behaviour(self):
        # information de l'utilisateur : même en mode on/off, TOGGLE en court et DIM_A en long
        for channel in (2, 5):
            short = ButtonEvent("AB000003", channel, 0x03, 30)
            long = ButtonEvent("AB000003", channel, 0x07, 30)
            self.assertTrue(short.is_toggle and short.is_press)
            self.assertTrue(long.is_hold and not long.is_press)
            self.assertIsNone(short.mode2_role)

    def test_smallest_layout_containing(self):
        self.assertEqual(smallest_layout_containing([5]), 1)
        self.assertEqual(smallest_layout_containing([7, 8]), 3)
        self.assertEqual(smallest_layout_containing([1, 7]), 4)
        self.assertEqual(smallest_layout_containing([5, 8]), 5)
        self.assertIsNone(smallest_layout_containing([2, 5]))
        self.assertEqual(smallest_layout_containing([]), 1)


if __name__ == "__main__":
    unittest.main()
