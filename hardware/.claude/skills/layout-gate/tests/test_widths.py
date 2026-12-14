import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import widths  # noqa: E402
from pcbkit import testing  # noqa: E402


def vout_path(board):
    a = _fx.pad_pos(board, "C2", "1")
    return a


class WidthTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.board, _ = testing.boost_fixture(Path(self._t.name))

    def test_min_width_flags_track_below_constraint_not_class(self):
        a = vout_path(self.board)
        testing.add_track(self.board, "VOUT", [a, (a[0] + 3, a[1]), (a[0] + 3, a[1] + 3)], 0.4)
        g = gatectx.GateCtx(self.board)
        c = _fx.cons([_fx.net_rule("VOUT", 0.36, 0.5)])
        r = widths.check_min_width(g, c)
        self.assertFalse(r.passed)
        self.assertEqual(r.offenders[0].what, "VOUT")

    def test_min_width_passes_at_required_width(self):
        a = vout_path(self.board)
        testing.add_track(self.board, "VOUT", [a, (a[0] + 3, a[1]), (a[0] + 3, a[1] + 3)], 0.5)
        g = gatectx.GateCtx(self.board)
        r = widths.check_min_width(g, _fx.cons([_fx.net_rule("VOUT", 0.36, 0.5)]))
        self.assertTrue(r.passed, r.offenders)

    def test_tbd_net_checked_at_class_width_and_noted(self):
        a = vout_path(self.board)
        testing.add_track(self.board, "VOUT", [a, (a[0] + 3, a[1]), (a[0] + 3, a[1] + 3)], 0.4)
        g = gatectx.GateCtx(self.board)
        c = _fx.cons([_fx.net_rule("VOUT", None, 0.5)])
        r = widths.check_min_width(g, c)
        self.assertTrue(any("TBD" in n for n in r.notes))
        cw = g.class_width("VOUT")
        self.assertEqual(g.netclass_of("VOUT"), "Power")
        self.assertAlmostEqual(cw, 0.5)
        self.assertEqual(r.passed, 0.4 >= cw - 1e-3)   # class width, not the rule's 0.5, decides

    def test_tbd_net_without_tracks_not_claimed_checked(self):
        r = widths.check_min_width(gatectx.GateCtx(self.board), _fx.cons([_fx.net_rule("VOUT", None, 0.5)]))
        self.assertTrue(any("no tracks, not checked" in n for n in r.notes))

    def test_mixed_width_zero_allowed_beyond_neck(self):
        a = _fx.pad_pos(self.board, "C2", "1")
        b = _fx.pad_pos(self.board, "C3", "1")
        mid = (a[0] + 2.0, a[1])
        corner = (b[0], a[1])
        testing.add_track(self.board, "VOUT", [a, mid], 0.5)
        testing.add_track(self.board, "VOUT", [mid, corner, b], 0.3)
        g = gatectx.GateCtx(self.board)
        r = widths.check_mixed(g, _fx.cons())
        self.assertFalse(r.passed)
        self.assertEqual(r.offenders[0].what, "VOUT")

    def test_mixed_width_short_pad_neck_allowed(self):
        a = _fx.pad_pos(self.board, "C2", "1")
        b = _fx.pad_pos(self.board, "C3", "1")
        neck = (a[0] + 0.8, a[1])
        corner = (b[0], a[1])
        testing.add_track(self.board, "VOUT", [a, neck], 0.3)
        testing.add_track(self.board, "VOUT", [neck, corner, b], 0.5)
        g = gatectx.GateCtx(self.board)
        self.assertTrue(widths.check_mixed(g, _fx.cons()).passed)


if __name__ == "__main__":
    unittest.main()

