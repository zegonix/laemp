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

    def test_short_thin_run_between_big_pads_is_not_a_neck(self):          # final review I9
        # two 1206 caps side by side, a 1.2 mm thin run joins their pads directly: no wide body, big pads
        cap = ("Capacitor_SMD", "C_1206_3216Metric")
        testing.add_fp(self.board, "C8", *cap, (10, 8), nets={"1": "GND", "2": "VOUT"})
        a = _fx.pad_pos(self.board, "C8", "2")
        testing.add_fp(self.board, "C9", *cap, (a[0] + 1.2 + (a[0] - 10), 8), nets={"1": "VOUT", "2": "GND"})
        b = _fx.pad_pos(self.board, "C9", "1")
        self.assertAlmostEqual(b[0] - a[0], 1.2, delta=1e-3)
        testing.add_track(self.board, "VOUT", [a, b], 0.3)
        g = gatectx.GateCtx(self.board)
        from rc_common import pad_min_dim
        import pcbnew as pn
        self.assertGreater(pad_min_dim(g.pad("C9", "1"), pn.F_Cu), 0.8)
        r = widths.check_min_width(g, _fx.cons([_fx.net_rule("VOUT", 2.0, 0.8)]))
        self.assertFalse(r.passed)
        self.assertEqual({o.what for o in r.offenders}, {"VOUT"})

    def test_thin_neck_into_fine_pitch_pad_with_wide_body_passes(self):
        p = _fx.pad_pos(self.board, "U2", "8")                       # SOIC pad, 0.6 mm wide: below the 1.0 mm rule
        neck = (p[0] + 1.1, p[1])                                    # the pad reaches 0.975 mm out: body starts outside
        testing.add_track(self.board, "VOUT", [p, neck], 0.3)
        testing.add_track(self.board, "VOUT", [neck, (neck[0] + 4.0, p[1])], 1.0)
        g = gatectx.GateCtx(self.board)
        c = _fx.cons([_fx.net_rule("VOUT", 2.0, 1.0)])
        self.assertTrue(widths.check_min_width(g, c).passed, widths.check_min_width(g, c).offenders)

    def test_thin_run_at_fine_pitch_pad_without_body_fails(self):
        p = _fx.pad_pos(self.board, "U2", "8")
        testing.add_track(self.board, "VOUT", [p, (p[0] + 0.9, p[1])], 0.3)    # short, but the whole run is thin
        testing.add_track(self.board, "VOUT", [(p[0] + 0.9, p[1]), (p[0] + 4.9, p[1])], 0.3)
        g = gatectx.GateCtx(self.board)
        self.assertFalse(widths.check_min_width(g, _fx.cons([_fx.net_rule("VOUT", 2.0, 1.0)])).passed)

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

    def test_neck_and_short_body_into_a_big_pad_is_not_mixed(self):    # laemp U2.4 -> D1.2 (pcb-route R24)
        p = _fx.pad_pos(self.board, "U2", "8")                       # SOIC pad, 0.6 mm wide: below 1.0 mm
        neck = (p[0] + 1.1, p[1])
        cap = ("Capacitor_SMD", "C_1206_3216Metric")
        testing.add_fp(self.board, "C8", *cap, (neck[0] + 0.9 + 1.475, p[1]), nets={"1": "VOUT", "2": "GND"})
        c8 = _fx.pad_pos(self.board, "C8", "1")
        self.assertAlmostEqual(c8[0] - neck[0], 0.9, delta=0.01)    # the body is short too: both ends look like necks
        testing.add_track(self.board, "VOUT", [p, neck], 0.3)
        testing.add_track(self.board, "VOUT", [neck, c8], 1.0)
        g = gatectx.GateCtx(self.board)
        r = widths.check_mixed(g, _fx.cons())
        self.assertTrue(r.passed, r.offenders)
        self.assertTrue(widths.check_min_width(g, _fx.cons([_fx.net_rule("VOUT", 2.0, 1.0)])).passed)

    def test_two_short_widths_between_big_pads_stay_mixed(self):
        cap = ("Capacitor_SMD", "C_1206_3216Metric")
        testing.add_fp(self.board, "C8", *cap, (10, 8), nets={"1": "GND", "2": "VOUT"})
        a = _fx.pad_pos(self.board, "C8", "2")
        testing.add_fp(self.board, "C9", *cap, (a[0] + 2.0 + (a[0] - 10), 8), nets={"1": "VOUT", "2": "GND"})
        b = _fx.pad_pos(self.board, "C9", "1")
        mid = ((a[0] + b[0]) / 2, a[1])
        testing.add_track(self.board, "VOUT", [a, mid], 0.3)
        testing.add_track(self.board, "VOUT", [mid, b], 0.8)
        self.assertFalse(widths.check_mixed(gatectx.GateCtx(self.board), _fx.cons()).passed)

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

