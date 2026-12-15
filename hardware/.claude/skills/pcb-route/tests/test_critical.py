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
        d1 = next(f for f in ctx.fps if f.GetReference() == "D1").FindPadByNumber("2")
        # nothing reaches the flipped D1 (the switching node may still join U1.1 and the inductor on the front)
        self.assertFalse(any(d1.HitTest(p, 0) for t in _fx.tracks_of(ctx, "SW") for p in (t.GetStart(), t.GetEnd())))
        self.assertFalse(any(t.GetLayer() == pcbnew.B_Cu for t in _fx.tracks_of(ctx, "SW")))

    def test_switching_node_reaches_the_inductor(self):                 # final review I11
        ctx = rc_common.Ctx(str(self.board))
        self.compact_loop(ctx)
        log = critical.route_loops(ctx, _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()]))
        self.assertEqual(log.failed, [])
        sw = [p for p in ctx.pads if p.GetNetname() == "SW"]
        self.assertIn(("L1", "2"), {(p.GetParentFootprint().GetReference(), p.GetNumber()) for p in sw})
        uf = netroute.components(ctx, "SW", sw)
        self.assertEqual(len({uf.find(i) for i in range(len(sw))}), 1)    # U1.1, D1.2 and L1.2 joined
        self.assertTrue(all(t.IsLocked() and t.GetWidth() >= pcbnew.FromMM(0.5) for t in _fx.tracks_of(ctx, "SW")))

    def test_ground_return_leg_uses_the_loop_width(self):              # final review minor
        ctx = rc_common.Ctx(str(self.board))
        self.compact_loop(ctx)
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     nets=[_fx.NetRule("SW", 3.0, 0.6, None, False, _fx.SRC)])
        log = critical.route_loops(ctx, c)
        gnd = _fx.tracks_of(ctx, "GND")
        self.assertTrue(gnd, log.failed)
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.6) < 1e-6 for t in gnd),
                        [pcbnew.ToMM(t.GetWidth()) for t in gnd])            # class width would be 0.5

    def test_loop_ic_pins_keep_a_way_out(self):                        # ruling R27 (laemp CTRL_*, +15V walled in)
        # the boost fixture's GND return wraps round U1 and, on HEAD, passed 0.8 mm outside the FB pin U1.3
        import math
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        critical.route_loops(ctx, _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()]))
        u1 = next(f for f in ctx.fps if f.GetReference() == "U1")
        fc, pad = rc_common.P(u1.GetPosition()), u1.FindPadByNumber("3")
        pc = rc_common.P(pad.GetPosition())
        d = (math.copysign(1, pc[0] - fc[0]), 0.0)                       # pin 3 leaves to the left
        half = pcbnew.ToMM(pad.GetBoundingBox().GetWidth()) / 2.0
        first = None
        for k in range(1, 40):
            q = rc_common.V(pc[0] + d[0] * 0.05 * k, pc[1])
            if any(t.GetClass() == "PCB_TRACK" and t.GetNetname() != "FB" and t.IsOnLayer(pad.GetLayer())
                   and t.HitTest(q, pcbnew.FromMM(0.2)) for t in ctx.b.Tracks()):
                first = 0.05 * k
                break
        # (probed 0.2 mm ahead of the copper edge, so the copper itself starts 0.2 mm further out)
        self.assertTrue(first is None or first >= half + critical.ESCAPE_MM - 0.2 - 1e-6, first)

    def test_ground_legs_come_after_the_switching_node(self):          # ruling R24 (laemp: GND walled off L2)
        ctx = rc_common.Ctx(str(self.board))
        self.compact_loop(ctx)
        calls, real_leg, real_net = [], netroute.route_leg, netroute.route_net

        def leg(ctx_, net, *a, **k):
            calls.append(("leg", net))
            return real_leg(ctx_, net, *a, **k)

        def whole(ctx_, net, *a, **k):
            calls.append(("node", net))
            return real_net(ctx_, net, *a, **k)
        netroute.route_leg, netroute.route_net = leg, whole
        try:
            log = critical.route_loops(ctx, _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()]))
        finally:
            netroute.route_leg, netroute.route_net = real_leg, real_net
        # a loop the pin escapes pushed over its area is routed a second time without them (ruling R27): the order
        # holds in every pass, so each pass is checked from its first leg
        starts = [i for i, c in enumerate(calls) if c == ("leg", "VOUT")]
        for s, e in zip(starts, starts[1:] + [len(calls)]):
            part = calls[s:e]
            node = part.index(("node", "SW"))
            self.assertTrue(all(i > node for i, c in enumerate(part) if c == ("leg", "GND")), calls)
        calls = calls[starts[-1]:]
        node = calls.index(("node", "SW"))
        self.assertTrue(any(c == ("leg", "GND") for c in calls), calls)
        self.assertTrue(all(i > node for i, c in enumerate(calls) if c == ("leg", "GND")), calls)
        # the other legs come first (route_net's own legs of SW follow the node call)
        self.assertTrue(all(i < node for i, c in enumerate(calls) if c[0] == "leg" and c[1] not in ("GND", "SW")), calls)
        self.assertEqual(calls[0][0], "leg")
        self.assertEqual(log.failed, [])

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
