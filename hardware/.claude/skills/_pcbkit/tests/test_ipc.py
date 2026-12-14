import _paths  # noqa: F401
import unittest

from pcbkit import ipc


class IpcTests(unittest.TestCase):
    def test_min_width_reference_values(self):
        self.assertAlmostEqual(ipc.min_width_mm(1.5, 35), 0.525, delta=0.005)
        self.assertAlmostEqual(ipc.min_width_mm(1.5, 15, internal=True), 3.19, delta=0.02)
        self.assertAlmostEqual(ipc.min_width_mm(0.36, 15, internal=True), 0.446, delta=0.005)
        self.assertAlmostEqual(ipc.min_width_mm(2.2, 35), 0.891, delta=0.005)

    def test_source_text(self):
        self.assertEqual(ipc.SOURCE_TEXT, "IPC-2221 (conservative stand-in for IPC-2152 charts)")

    def test_rise_default_and_monotonic(self):
        self.assertAlmostEqual(ipc.min_width_mm(1.0, 35), ipc.min_width_mm(1.0, 35, rise_c=10.0))
        self.assertLess(ipc.min_width_mm(1.0, 35, rise_c=30.0), ipc.min_width_mm(1.0, 35))


if __name__ == "__main__":
    unittest.main()
