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


if __name__ == "__main__":
    unittest.main()
