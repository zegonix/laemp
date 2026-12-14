import _paths  # noqa: F401  (must be first)
import tempfile
import unittest

import pcbnew

import rc_common
from pcbkit import testing


def _board(tmp):
    """Pads of net A at (10,25) and (40,25) (0603 pad 1 centres)."""
    b = testing.make_board(tmp, size=(50.0, 50.0))
    testing.add_fp(b, "R1", "Resistor_SMD", "R_0603_1608Metric", (10.825, 25), nets={1: "A", 2: "N1"})
    testing.add_fp(b, "R2", "Resistor_SMD", "R_0603_1608Metric", (40.825, 25), nets={1: "A", 2: "N2"})
    return b


class GridRouteTest(unittest.TestCase):
    def test_routes_around_obstacle_with_45_90_moves(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = _board(tmp)
            testing.add_track(b, "B", [(25, 15), (25, 35)], 0.25)
            ctx = rc_common.Ctx(str(b))
            pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25, span=30.0)
            self.assertIsNotNone(pts)
            self.assertEqual(pts[0], (10, 25))
            self.assertEqual(pts[-1], (40, 25))
            self.assertGreater(max(abs(p[1] - 25) for p in pts), 9.0)   # it had to go round the track ends
            self.assertTrue(all(rc_common.is_45(a, c) for a, c in zip(pts, pts[1:])))
            self.assertTrue(ctx.path_clear(pts, "A", "Default", pcbnew.F_Cu, 0.25))

    def test_returns_none_when_walled_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = _board(tmp)
            testing.add_track(b, "B", [(6, 21), (14, 21), (14, 29), (6, 29), (6, 21)], 0.25)
            ctx = rc_common.Ctx(str(b))
            self.assertIsNone(rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25, span=30.0))


if __name__ == "__main__":
    unittest.main()
