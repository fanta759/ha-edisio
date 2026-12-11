import unittest

from pyedisio import levels

# Niveau rapporté par le module pour chaque niveau demandé (0 à 100 %),
# balayage croissant de l'utilisateur ; le balayage mélangé est identique.
SWEEP = [
    0, 0, 1, 1, 3, 4, 4, 6, 7, 7, 9, 10, 10, 12, 12, 14, 15,
    15, 17, 18, 18, 20, 21, 21, 23, 25, 25, 26, 26, 28, 29, 29, 31, 32,
    32, 34, 35, 35, 37, 37, 39, 40, 40, 42, 43, 43, 45, 46, 46, 48, 50,
    50, 51, 51, 53, 54, 54, 56, 57, 57, 59, 60, 60, 62, 62, 64, 65, 65,
    67, 68, 68, 70, 71, 71, 73, 75, 75, 76, 76, 78, 79, 79, 81, 82, 82,
    84, 85, 85, 87, 87, 89, 90, 90, 92, 93, 93, 95, 96, 96, 98, 100,
]


class LevelTests(unittest.TestCase):
    def test_table_has_101_points(self):
        self.assertEqual(len(SWEEP), 101)

    def test_model_reproduces_every_measurement(self):
        for demanded, reported in enumerate(SWEEP):
            step = levels.step_from_percent(demanded)
            self.assertEqual(levels.reported_from_step(step), reported, demanded)

    def test_module_has_65_distinct_levels(self):
        self.assertEqual(len(set(SWEEP)), 65)

    def test_reported_never_above_demanded_by_more_than_two(self):
        self.assertTrue(all(0 <= d - r <= 2 for d, r in enumerate(SWEEP)))

    def test_exact_at_multiples_of_25(self):
        for d in (0, 25, 50, 75, 100):
            self.assertEqual(SWEEP[d], d)

    def test_step_roundtrip_is_lossless(self):
        for step in range(levels.STEPS + 1):
            percent = levels.command_percent_for_step(step)
            self.assertEqual(levels.step_from_percent(percent), step)
            reported = SWEEP[percent]
            self.assertEqual(levels.step_from_reported(reported), step)

    def test_inverse_exact_for_every_reachable_reported_level(self):
        for demanded, reported in enumerate(SWEEP):
            self.assertEqual(levels.step_from_reported(reported),
                             levels.step_from_percent(demanded))

    def test_brightness_conversions(self):
        self.assertEqual(levels.step_from_brightness(255), 64)
        self.assertEqual(levels.step_from_brightness(1), 0)
        self.assertEqual(levels.step_from_brightness(128), 32)
        self.assertEqual(levels.brightness_from_step(0), 1)   # reste allumé
        self.assertEqual(levels.brightness_from_step(32), 128)
        self.assertEqual(levels.brightness_from_step(64), 255)
        self.assertEqual(levels.command_percent_for_brightness(128), 50)
        self.assertEqual(levels.command_percent_for_brightness(255), 100)

    def test_brightness_roundtrip_stays_close(self):
        for brightness in range(1, 256):
            step = levels.step_from_brightness(brightness)
            self.assertLessEqual(abs(levels.brightness_from_step(step) - brightness), 2)

    def test_out_of_range_values_rejected(self):
        for call in (lambda: levels.step_from_percent(101), lambda: levels.step_from_percent(-1),
                     lambda: levels.reported_from_step(65), lambda: levels.step_from_brightness(256)):
            with self.assertRaises(ValueError):
                call()


if __name__ == "__main__":
    unittest.main()
