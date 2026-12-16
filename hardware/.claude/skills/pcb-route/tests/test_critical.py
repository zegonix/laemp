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
    def _runs_pass(self, ctx, c):
        """layout-gate's run checks (width per branch) pass on the routed board."""
        import gatectx
        from checks import widths
        out = self.tmp / "runs.kicad_pcb"
        ctx.save(str(out))
        out.with_suffix(".kicad_pro").write_bytes(Path(ctx.b.GetFileName()).with_suffix(".kicad_pro").read_bytes())
        g = gatectx.GateCtx(out)
        for check in (widths.check_min_width, widths.check_mixed):
            r = check(g, c)
            self.assertTrue(r.passed, (check.__name__, r.offenders))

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
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],          # no current: no branch finding
                     nets=[_fx.NetRule("SW", None, 0.8, None, False, _fx.SRC)])
        critical.route_loops(ctx, c)
        sw = _fx.tracks_of(ctx, "SW")
        self.assertTrue(sw)
        u1 = next(f for f in ctx.fps if f.GetReference() == "U1").FindPadByNumber("1")
        pin = pcbnew.ToMM(min(u1.GetSize().x, u1.GetSize().y))
        for t in sw:                          # the trunk at the rule width, the branch to the 0.6 mm U1.1 at its width
            w = pcbnew.ToMM(t.GetWidth())
            self.assertTrue(abs(w - 0.8) < 1e-6 or w <= pin + 1e-6, w)
        self._runs_pass(ctx, c)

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

    def test_ground_return_leg_uses_the_ground_trunk(self):            # ruling R28: one width per trunk
        ctx = rc_common.Ctx(str(self.board))
        self.compact_loop(ctx)
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     nets=[_fx.NetRule("SW", 3.0, 0.6, None, False, _fx.SRC)])
        log = critical.route_loops(ctx, c)
        gnd = _fx.tracks_of(ctx, "GND")
        self.assertTrue(gnd, log.failed)
        gw = netroute.trunk_width(ctx, c, "GND")
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - gw) < 1e-6 or
                            pcbnew.ToMM(t.GetWidth()) < gw for t in gnd),       # the trunk, or a branch at a pin
                        [pcbnew.ToMM(t.GetWidth()) for t in gnd])            # no longer the 0.6 mm loop width
        self.assertFalse(any(abs(pcbnew.ToMM(t.GetWidth()) - 0.6) < 1e-6 for t in gnd))
        self._runs_pass(ctx, c)

    def test_ground_return_goes_down_to_the_plane(self):               # ruling R28 (laemp U2/U4/U6 pins walled in)
        from pcbkit.constraints import LayerRule, PourRule
        board, _ = testing.boost_fixture(self.tmp / "p4", layers=4)
        ctx = rc_common.Ctx(str(board))
        self.compact_loop(ctx)
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     layers=[LayerRule("In1.Cu", True, [], _fx.SRC)],
                     pours=[PourRule("GND", ["In1.Cu"], 0.3, [], True, 0, _fx.SRC)])
        log = critical.route_loops(ctx, c)
        vias = [t for t in ctx.items if ctx.alive(t) and t.GetClass() == "PCB_VIA" and t.GetNetname() == "GND"]
        self.assertEqual(len(vias), 2, log.notes)                          # one next to U1.2, one next to C2.2
        self.assertTrue(all(v.IsLocked() for v in vias))
        gnd = _fx.tracks_of(ctx, "GND")
        self.assertTrue(gnd)
        at_via = lambda p: any(rc_common.dist(rc_common.P(p), rc_common.P(v.GetPosition())) < 1e-3 for v in vias)
        self.assertTrue(all(at_via(t.GetStart()) or at_via(t.GetEnd()) for t in gnd))   # stubs pad -> via only
        self.assertLess(sum(pcbnew.ToMM(t.GetLength()) for t in gnd), 2 * 3.0)
        self.assertTrue(any("through the plane" in n for n in log.notes), log.notes)
        self.assertTrue(any("loop area with the return through the plane vias" in n for n in log.notes), log.notes)
        self._runs_pass(ctx, c)
        # the via next to the IC's GND pin keeps the other pins' way out free (laemp: COMP walled in next to GND)
        import math
        u1 = next(f for f in ctx.fps if f.GetReference() == "U1")
        fc = rc_common.P(u1.GetPosition())
        for p in u1.Pads():
            if p.GetNetname() in ("GND", "") or rc_common.dist(rc_common.P(p.GetPosition()), fc) < 0.3:
                continue
            pc = rc_common.P(p.GetPosition())
            dx, dy = pc[0] - fc[0], pc[1] - fc[1]
            d = (math.copysign(1, dx), 0.0) if abs(dx) >= abs(dy) else (0.0, math.copysign(1, dy))
            for v in vias:
                vc = rc_common.P(v.GetPosition())
                gap = min(rc_common.dist((pc[0] + d[0] * s / 10, pc[1] + d[1] * s / 10), vc) for s in range(16))
                self.assertGreaterEqual(gap, 0.6 - 1e-6, (p.GetNumber(), vc))   # via r 0.3 + clearance 0.2 + 0.1

    def test_plane_via_keeps_the_neighbour_pins_way_out(self):          # ruling R28 (laemp U2/U3/U6 COMP walled in)
        import math
        from pcbkit.constraints import Block, LayerRule, Loop, PourRule
        board = testing.make_board(self.tmp / "drv", (30.0, 20.0), 4, None)
        son = ("Package_SON", "WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm")        # the laemp LED drivers: 0.65 mm pitch
        # bottom side like laemp: without the guard the via next to pin 3 lands 0.50 mm from pin 2's way out
        testing.add_fp(board, "U1", *son, (12, 10), 0, "B", {"1": "LEDN", "2": "COMP", "3": "GND", "4": "SW",
                                                             "5": "CTRL", "6": "VIN", "7": "GND"})
        testing.add_fp(board, "D1", "Diode_SMD", "D_SOD-123", (17, 7), 0, "B", {"1": "VOUT", "2": "SW"})
        testing.add_fp(board, "C1", "Capacitor_SMD", "C_0805_2012Metric", (17, 13), 0, "B", {"1": "VOUT", "2": "GND"})
        ctx = rc_common.Ctx(str(board))
        loop = Loop("U1_loop", "U1", [("U1", "4"), ("D1", "2"), ("D1", "1"), ("C1", "1"), ("C1", "2"), ("U1", "3")],
                    30, "SW", 5, _fx.SRC)
        c = _fx.cons(blocks=[Block("U1", "drv", "U1", ["U1", "D1", "C1"], None, _fx.SRC)], loops=[loop],
                     layers=[LayerRule("In1.Cu", True, [], _fx.SRC)],
                     pours=[PourRule("GND", ["In1.Cu"], 0.3, [], True, 0, _fx.SRC)])
        log = critical.route_loops(ctx, c)
        vias = [t for t in ctx.items if ctx.alive(t) and t.GetClass() == "PCB_VIA" and t.GetNetname() == "GND"]
        self.assertEqual(len(vias), 2, (log.notes, log.failed))
        u1 = next(f for f in ctx.fps if f.GetReference() == "U1")
        fc = rc_common.P(u1.GetPosition())
        for num in ("1", "2", "5", "6"):
            pc = rc_common.P(u1.FindPadByNumber(num).GetPosition())
            dx, dy = pc[0] - fc[0], pc[1] - fc[1]
            d = (math.copysign(1, dx), 0.0) if abs(dx) >= abs(dy) else (0.0, math.copysign(1, dy))
            for v in vias:
                vc = rc_common.P(v.GetPosition())
                gap = min(rc_common.dist((pc[0] + d[0] * s / 10, pc[1] + d[1] * s / 10), vc) for s in range(16))
                self.assertGreaterEqual(gap, 0.6 - 1e-6, ("U1." + num, vc))     # via r 0.3 + clearance 0.2 + 0.1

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
