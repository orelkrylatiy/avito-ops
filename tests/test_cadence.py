import unittest

from avito_worker.cadence import AdaptiveListCadence


class AdaptiveListCadenceTests(unittest.TestCase):
    def test_burst_after_signal_and_return_to_random_idle(self):
        now = [1000.0]
        calls = []
        def choose(low, high):
            calls.append((low, high))
            return 500
        cadence = AdaptiveListCadence(clock=lambda: now[0], choose=choose)
        self.assertEqual(cadence.next_delay(new_signal=False), 500)
        self.assertEqual(calls, [(420, 600)])
        self.assertEqual(cadence.next_delay(new_signal=True), 60)
        now[0] += 240
        self.assertEqual(cadence.next_delay(new_signal=False), 60)
        now[0] += 60
        self.assertEqual(cadence.next_delay(new_signal=False), 500)

    def test_new_signal_extends_burst_and_invalid_signal_rejected(self):
        now = [1000.0]
        cadence = AdaptiveListCadence(clock=lambda: now[0], choose=lambda low, high: high)
        self.assertEqual(cadence.next_delay(new_signal=True), 60)
        now[0] += 240
        self.assertEqual(cadence.next_delay(new_signal=True), 60)
        now[0] += 240
        self.assertEqual(cadence.next_delay(new_signal=False), 60)
        now[0] += 60
        self.assertEqual(cadence.next_delay(new_signal=False), 600)
        with self.assertRaises(ValueError):
            cadence.next_delay(new_signal=1)
