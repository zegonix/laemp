import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
import pcbnew as pn  # noqa: E402
from checks import widths  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Constraints, PourRule  # noqa: E402

CAP = ("Capacitor_SMD", "C_1206_3216Metric")


def cons(nets=(), pours=()):
    return Constraints(board="proj", nets=list(nets), pours=list(pours))


class WidthTests(unittest.TestCase):                                     # width per branch, ruling R28
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.board, _ = testing.boost_fixture(Path(self._t.name))
        testing.add_fp(self.board, "C8", *CAP, (10, 8), nets={"1": "GND", "2": "VOUT"})
        testing.add_fp(self.board, "C9", *CAP, (20, 8), nets={"1": "VOUT", "2": "GND"})
        self.a, self.b = _fx.pad_pos(self.board, "C8", "2"), _fx.pad_pos(self.board, "C9", "1")

    def g(self):
        return gatectx.GateCtx(self.board)

    def test_trunk_run_is_exactly_the_trunk_width(self):
        c = cons([_fx.net_rule("VOUT", 2.0, 0.8)])
        testing.add_track(self.board, "VOUT", [self.a, (self.a[0] + 2, self.a[1] - 3), self.b], 0.8)
        self.assertTrue(widths.check_min_width(self.g(), c).passed)

    def test_narrower_or_stray_wider_trunk_run_fails(self):
        c = cons([_fx.net_rule("VOUT", 2.0, 0.8)])
        for w in (0.6, 0.891):
            with self.subTest(w=w):
                board, _ = testing.boost_fixture(Path(self._t.name) / str(w))
                testing.add_fp(board, "C8", *CAP, (10, 8), nets={"1": "GND", "2": "VOUT"})
                testing.add_fp(board, "C9", *CAP, (20, 8), nets={"1": "VOUT", "2": "GND"})
                testing.add_track(board, "VOUT", [self.a, self.b], w)
                r = widths.check_min_width(gatectx.GateCtx(board), c)
                self.assertFalse(r.passed)
                self.assertIn("the VOUT trunk is 0.800 mm", r.offenders[0].detail)

    def test_pour_net_track_is_at_least_half_a_millimetre(self):   # GND at Freerouting's 0.2 mm default
        c = cons(pours=[PourRule("GND", ["F.Cu"], 1.0, [], False, 0, _fx.SRC)])
        a, b = _fx.pad_pos(self.board, "C8", "1"), _fx.pad_pos(self.board, "C9", "2")
        testing.add_track(self.board, "GND", [a, (a[0], a[1] + 3), (b[0], b[1] + 3), b], 0.2)
        r = widths.check_min_width(self.g(), c)
        self.assertFalse(r.passed)
        self.assertIn("the GND trunk is 0.500 mm", r.offenders[0].detail)

    def test_branch_to_a_fine_pitch_pad_has_one_width_up_to_the_pad(self):
        p = _fx.pad_pos(self.board, "U2", "8")                       # SOIC pad, 0.6 mm wide: below the 0.8 trunk
        testing.add_track(self.board, "VOUT", [p, (p[0] + 4, p[1])], 0.6)
        c = cons([_fx.net_rule("VOUT", None, 0.8)])
        self.assertTrue(widths.check_min_width(self.g(), c).passed, widths.check_min_width(self.g(), c).offenders)
        self.assertTrue(widths.check_mixed(self.g(), c).passed)

    def test_branch_wider_than_its_pad_fails(self):
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [p, (p[0] + 4, p[1])], 0.8)
        r = widths.check_min_width(self.g(), cons([_fx.net_rule("VOUT", None, 0.8)]))
        self.assertFalse(r.passed)
        self.assertIn("wider than the 0.600 mm the pad takes", r.offenders[0].detail)

    def test_neck_inside_a_run_fails(self):                            # necks are no longer allowed
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [p, (p[0] + 1.3, p[1])], 0.3)          # the pad reaches 0.975 mm out
        testing.add_track(self.board, "VOUT", [(p[0] + 1.3, p[1]), (p[0] + 4.9, p[1])], 0.6)
        r = widths.check_mixed(self.g(), cons())
        self.assertFalse(r.passed)
        self.assertIn("[0.3, 0.6]", r.offenders[0].detail)

    def test_width_may_change_at_a_junction(self):
        mid = ((self.a[0] + self.b[0]) / 2, self.a[1] - 3)
        testing.add_track(self.board, "VOUT", [self.a, mid], 0.8)
        testing.add_track(self.board, "VOUT", [mid, self.b], 0.8)
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [mid, (mid[0], p[1]), p], 0.6)    # branch from the junction
        g = self.g()
        self.assertTrue(widths.check_mixed(g, cons()).passed, widths.check_mixed(g, cons()).offenders)
        self.assertTrue(widths.check_min_width(g, cons([_fx.net_rule("VOUT", None, 0.8)])).passed)

    def test_branch_current_the_pad_cannot_take_is_a_finding(self):
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [p, (p[0] + 4, p[1])], 0.6)
        r = widths.check_min_width(self.g(), cons([_fx.net_rule("VOUT", 2.0, 0.8)]))   # full 2 A: needs 0.8
        self.assertFalse(r.passed)
        self.assertTrue(any("pad U2.8 takes at most 0.600 mm" in o.detail for o in r.offenders), r.offenders)

    def test_branch_current_is_the_share_of_the_fed_blocks(self):
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [p, (p[0] + 4, p[1])], 0.6)
        c = cons([_fx.net_rule("VOUT", 2.0, 0.8)], [PourRule("VOUT", ["F.Cu"], 1.0, ["B1", "B2"], False, 1, _fx.SRC)])
        r = widths.check_min_width(self.g(), c)                       # 1 A share: 0.8 x 0.5^(1/0.725) = 0.31 mm
        self.assertTrue(r.passed, r.offenders)

    def test_tbd_net_checked_at_class_width_and_noted(self):
        testing.add_track(self.board, "VOUT", [self.a, self.b], 0.5)
        c = cons([_fx.net_rule("VOUT", None, 0.5)])
        r = widths.check_min_width(self.g(), c)
        self.assertTrue(any("TBD" in n for n in r.notes))
        self.assertTrue(r.passed, r.offenders)

    def test_tbd_net_without_tracks_not_claimed_checked(self):
        c = cons([_fx.net_rule("VOUT", None, 0.5)])
        r = widths.check_min_width(self.g(), c)
        self.assertTrue(any("no tracks, not checked" in n for n in r.notes))


if __name__ == "__main__":
    unittest.main()
