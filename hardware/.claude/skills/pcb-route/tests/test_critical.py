import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import pcbnew  # noqa: E402
import rc_common  # noqa: E402
import netroute  # noqa: E402
import critical  # noqa: E402
from checks import loops  # noqa: E402
from pcbkit import testing  # noqa: E402


class CriticalTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.board, _ = testing.boost_fixture(self.tmp)

    compact_loop = staticmethod(_fx.compact_loop)      # a tighter placement a one-layer loop can route within 30 mm2

    def test_untouched_fixture_routes_but_loop_area_failure_is_reported(self):
        ctx = rc_common.Ctx(str(self.board))
        log = critical.route_loops(ctx, _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()]))
        self.assertEqual(sorted(log.routed), ["GND", "SW", "VOUT"])      # every leg is routed ...
        self.assertEqual([n for n, _ in log.failed], ["U1_loop"])        # ... but the loop is too big
        self.assertRegex(log.failed[0][1], r"^routed area \d+\.\d mm² > 30\.0 mm²$")
        self.assertGreater(len(_fx.tracks_of(ctx, "SW")), 0)             # tracks stay

    def test_loop_legs_never_use_inner_layers(self):
        d = self.tmp / "four"
        d.mkdir()
        board, _ = testing.boost_fixture(d, layers=4)
        ctx = rc_common.Ctx(str(board))
        critical.route_loops(ctx, _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()]))
        trk = list(ctx.b.Tracks())
        self.assertTrue(trk)
        self.assertTrue(all(t.GetLayer() in (pcbnew.F_Cu, pcbnew.B_Cu) for t in trk))

    def test_loop_legs_routed_wide_and_short(self):
        ctx = rc_common.Ctx(str(self.board))
        self.compact_loop(ctx)
        loop = _fx.boost_loop()
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[loop])
        log = critical.route_loops(ctx, c)
        self.assertEqual(log.failed, [])                 # no leg failure and routed area within the limit
        self.assertEqual(sorted(log.routed), ["GND", "SW", "VOUT"])
        trk = [t for t in ctx.b.Tracks() if t.GetNetname() in {"SW", "VOUT"}]
        self.assertTrue(trk)
        self.assertTrue(all(t.GetWidth() >= pcbnew.FromMM(0.5) for t in trk))
        self.assertTrue(all(t.IsLocked() for t in ctx.b.Tracks()))
        g = netroute.view(ctx)
        self.assertLessEqual(abs(testing.shoelace(loops.loop_polygon(g, loop, routed=True))), 30)

    def test_net_rule_width_wins_over_class_width(self):
        ctx = rc_common.Ctx(str(self.board))
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     nets=[_fx.NetRule("SW", 3.0, 0.8, None, False, _fx.SRC)])
        critical.route_loops(ctx, c)
        sw = _fx.tracks_of(ctx, "SW")
        self.assertTrue(sw and all(abs(pcbnew.ToMM(t.GetWidth()) - 0.8) < 1e-6 for t in sw))

    def test_loop_on_back_side_routes_on_back_layer(self):
        ctx = rc_common.Ctx(str(self.board))
        # the leg U1.1 -> D1.2 on a part that is flipped: only B.Cu pads, so tracks must be on B.Cu
        for f in ctx.fps:
            if f.GetReference() in ("U1", "D1"):
                f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()])
        log = critical.route_loops(ctx, c)
        sw = _fx.tracks_of(ctx, "SW")
        self.assertTrue(sw)
        self.assertTrue(all(t.GetLayer() == pcbnew.B_Cu for t in sw), log.failed)

    def test_leg_between_sides_needs_via(self):
        ctx = rc_common.Ctx(str(self.board))
        for f in ctx.fps:
            if f.GetReference() == "D1":
                f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()])
        log = critical.route_loops(ctx, c)
        self.assertIn("SW", [n for n, _ in log.failed])
        self.assertTrue(any("needs via" in r for n, r in log.failed if n == "SW"))
        self.assertEqual(_fx.tracks_of(ctx, "SW"), [])

    def test_unroutable_leg_is_logged_not_raised(self):
        # wall of foreign copper round U1.1 (SW) on the front layer
        testing.add_track(self.board, "FB", [(18, 21), (26, 21), (26, 29), (18, 29), (18, 21)], 0.5)
        ctx = rc_common.Ctx(str(self.board))
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()])
        log = critical.route_loops(ctx, c)
        self.assertTrue(any(n == "SW" for n, _ in log.failed))
        self.assertEqual(log.to_dict()["failed"][0][0], log.failed[0][0])


if __name__ == "__main__":
    unittest.main()
