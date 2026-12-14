import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import courtyards  # noqa: E402
from pcbkit import testing  # noqa: E402

R = ("Resistor_SMD", "R_0603_1608Metric")


class CourtyardTests(unittest.TestCase):
    def mk(self, positions, sides=("F", "F")):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        board = testing.make_board(Path(t.name))
        for ref, pos, side in zip(("R1", "R2"), positions, sides):
            testing.add_fp(board, ref, *R, pos, side=side)
        return gatectx.GateCtx(board)

    def test_overlapping_courtyards_fail_naming_both(self):
        r = courtyards.check_courtyards(self.mk([(20, 20), (20.5, 20)]), _fx.cons())
        self.assertFalse(r.passed)
        self.assertEqual([o.what for o in r.offenders], ["R1~R2"])
        self.assertAlmostEqual(r.offenders[0].x, 20.25, delta=0.5)
        self.assertAlmostEqual(r.offenders[0].y, 20.0, delta=0.5)

    def test_apart_passes(self):
        self.assertTrue(courtyards.check_courtyards(self.mk([(20, 20), (25, 20)]), _fx.cons()).passed)

    def test_opposite_sides_do_not_collide(self):
        self.assertTrue(courtyards.check_courtyards(self.mk([(20, 20), (20.5, 20)], ("F", "B")), _fx.cons()).passed)


class OutlineTests(unittest.TestCase):                                     # final review I7
    def mk(self, locked=False):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        board = testing.make_board(Path(t.name))               # 50 x 50 mm, copper-to-edge clearance 0.5 mm
        testing.add_fp(board, "R1", *R, (20, 20))
        testing.add_fp(board, "R2", *R, (49.2, 20), side="B", locked=locked)   # courtyard crosses the edge
        testing.add_fp(board, "R3", *R, (25, 48.9))            # inside Edge.Cuts, but within the 0.5 mm clearance
        return gatectx.GateCtx(board)

    def test_courtyard_outside_deflated_outline_fails_naming_ref(self):
        r = courtyards.check_outline(self.mk(), _fx.cons())
        self.assertFalse(r.passed)
        self.assertEqual(sorted(o.what for o in r.offenders), ["R2", "R3"])
        self.assertTrue(all("outside the board" in o.detail for o in r.offenders))

    def test_locked_part_outside_is_noted_not_failed(self):
        r = courtyards.check_outline(self.mk(locked=True), _fx.cons())
        self.assertEqual([o.what for o in r.offenders], ["R3"])
        self.assertTrue(any("R2" in n and "locked" in n for n in r.notes), r.notes)

    def test_registered_in_both_stages(self):
        import gate
        for stage in ("placement", "routed"):
            self.assertIn(courtyards.check_outline, gate.CHECKS[stage])


if __name__ == "__main__":
    unittest.main()
