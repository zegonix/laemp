import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import pcbnew  # noqa: E402
import rc_common  # noqa: E402
import critical  # noqa: E402
import power  # noqa: E402
import signals  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Block, KeepApart, LayerRule  # noqa: E402

R06 = ("Resistor_SMD", "R_0603_1608Metric")


def _connected(ctx, net):
    """True if the tracks of `net` join all its pads (endpoint graph, same layer)."""
    import netroute
    pads = [p for p in ctx.pads if p.GetNetname() == net]
    uf = netroute.components(ctx, net, pads)
    return len({uf.find(i) for i in range(len(pads))}) == 1


class PowerTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def test_power_respects_layers_allowed(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        ctx4 = rc_common.Ctx(str(board))
        c4 = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, ["F.Cu", "B.Cu"], False, _fx.SRC)])
        log = power.route_power(ctx4, c4, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertEqual(log.routed, ["VOUT"])
        vout = _fx.tracks_of(ctx4, "VOUT")
        self.assertTrue(vout)
        self.assertFalse(any(t.GetLayerName().startswith("In") for t in vout))
        self.assertTrue(_connected(ctx4, "VOUT"))
        self.assertTrue(all(t.IsLocked() and abs(pcbnew.ToMM(t.GetWidth()) - 0.5) < 1e-6 for t in vout))

    def test_prefers_footprint_side_and_mst_has_n_minus_1_edges(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC)])
        import netroute
        legs, real = [], netroute.route_leg

        def counting(*a, **k):
            r = real(*a, **k)
            legs.append(r[0])
            return r
        netroute.route_leg = counting
        try:
            log = power.route_power(ctx, c, skip_nets=set())
        finally:
            netroute.route_leg = real
        self.assertEqual(log.failed, [])
        trk = _fx.tracks_of(ctx, "VIN")
        self.assertTrue(all(t.GetLayer() == pcbnew.F_Cu for t in trk))
        self.assertTrue(_connected(ctx, "VIN"))
        n_pads = len([p for p in ctx.pads if p.GetNetname() == "VIN"])
        self.assertEqual(n_pads, 6)
        self.assertEqual(legs, [True] * (n_pads - 1))            # a spanning tree: exactly n - 1 legs, none retried

    def test_skip_and_pour_nets_are_not_routed(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC),
                           _fx.NetRule("GND", 1.0, 0.4, None, True, _fx.SRC),
                           _fx.NetRule("VOUT", 1.0, 0.4, None, False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets={"VIN"})
        self.assertEqual(log.routed, ["VOUT"])
        self.assertEqual(_fx.tracks_of(ctx, "VIN"), [])
        self.assertEqual(_fx.tracks_of(ctx, "GND"), [])

    def test_pads_already_joined_by_loop_copper_are_not_routed_again(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     nets=[_fx.NetRule("SW", 1.0, 0.5, None, False, _fx.SRC)])
        critical.route_loops(ctx, c)
        n = len(_fx.tracks_of(ctx, "SW"))
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertTrue(_connected(ctx, "SW"))
        self.assertGreaterEqual(len(_fx.tracks_of(ctx, "SW")), n)

    def test_pad_only_on_front_in_inner_only_net_needs_via(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, ["In1.Cu"], False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())
        # the script stages make no vias: such a net is left to Freerouting with the reason (ruling R24), not failed
        self.assertEqual(log.failed, [])
        self.assertEqual([n for n, _ in log.skipped], ["VOUT"])
        self.assertIn("left to Freerouting", log.skipped[0][1])
        self.assertIn("needs via", log.skipped[0][1])

    def _tht_pair(self):
        board = testing.make_board(self.tmp, (30.0, 20.0), 4, {"Power": {"track_width": 0.5, "nets": ["VIN"]}})
        hdr = ("Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical")
        testing.add_fp(board, "J1", *hdr, (6, 8), nets={"1": "VIN", "2": "GND"})
        testing.add_fp(board, "J2", *hdr, (22, 8), nets={"1": "VIN", "2": "GND"})
        return rc_common.Ctx(str(board))

    def test_no_tracks_layer_is_never_used_by_script_legs(self):        # final review I3
        ctx = self._tht_pair()
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.5, ["In1.Cu", "In2.Cu"], False, _fx.SRC)],
                     layers=[LayerRule("In1.Cu", True, [], _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())                  # THT pads: every layer carries both
        self.assertEqual(log.failed, [])
        vin = _fx.tracks_of(ctx, "VIN")
        self.assertTrue(vin)
        self.assertEqual({t.GetLayerName() for t in vin}, {"In2.Cu"})   # In1 (first allowed) is a no-tracks plane

    def test_forbidden_netclass_layer_is_skipped(self):
        ctx = self._tht_pair()
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.5, None, False, _fx.SRC)],
                     layers=[LayerRule("F.Cu", False, ["Power"], _fx.SRC)])
        import netroute
        self.assertEqual(netroute.net_layer_names(ctx, c, "VIN"), ["In1.Cu", "In2.Cu", "B.Cu"])
        self.assertEqual(netroute.net_layer_names(ctx, c, "GND"), ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertNotIn("F.Cu", {t.GetLayerName() for t in _fx.tracks_of(ctx, "VIN")})

    # ---- ruling R24: what made stages 1, 3 and 4 fail on laemp ----------------------------------------------------
    def _pads(self, ctx, *refnums):
        return [next(f for f in ctx.fps if f.GetReference() == r).FindPadByNumber(n) for r, n in refnums]

    def test_wide_track_at_a_fine_pitch_pad_is_one_branch_run(self):      # ruling R28: no necks
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, {"Power": {"track_width": 0.8, "nets": ["SW"]}})
        qfn = ("Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm")
        testing.add_fp(board, "U1", *qfn, (10, 10), nets={"1": "SW", "2": "X2", "16": "X16", "17": "GND"})
        testing.add_fp(board, "R1", *R06, (4, 9.25), nets={"2": "SW"})
        ctx = rc_common.Ctx(str(board))
        import netroute
        u1, r1 = self._pads(ctx, ("U1", "1"), ("R1", "2"))
        pmin = rc_common.pad_min_dim(u1, pcbnew.F_Cu)
        self.assertLess(pmin, 0.8)                             # a 0.8 mm track cannot leave the 0.5 mm pitch pad
        ok, why = netroute.route_leg(ctx, "SW", u1, r1, [pcbnew.F_Cu], 0.8)
        self.assertTrue(ok, why)
        self.assertAlmostEqual(self._one_width(ctx, "SW"), pmin, places=3)   # the whole run at the pad's width
        self.assertTrue(_connected(ctx, "SW"))
        self._gate_widths_pass(ctx, "SW")

    def _gate_widths_pass(self, ctx, net):
        """layout-gate's width check on the saved board finds nothing on `net`."""
        import gatectx
        from checks import widths
        out = self.tmp / "gated.kicad_pcb"
        ctx.save(str(out))
        pro = Path(ctx.b.GetFileName()).with_suffix(".kicad_pro")
        out.with_suffix(".kicad_pro").write_bytes(pro.read_bytes())
        g = gatectx.GateCtx(out)
        for check in (widths.check_min_width, widths.check_mixed):          # width per branch (ruling R28)
            r = check(g, _fx.cons())
            self.assertEqual([o for o in r.offenders if o.what == net], [], check.__name__)

    def _one_width(self, ctx, net):
        ws = {round(pcbnew.ToMM(t.GetWidth()), 3) for t in _fx.tracks_of(ctx, net)}
        self.assertEqual(len(ws), 1, ws)
        return ws.pop()

    def test_branch_narrower_than_the_pad_when_the_pad_width_does_not_fit(self):   # laemp U2.4 -> D1.2 (WSON-6)
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, {"Power": {"track_width": 0.8, "nets": ["SW"]}})
        son = ("Package_SON", "WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm")
        testing.add_fp(board, "U1", *son, (10, 10), nets={"1": "X1", "2": "X2", "3": "GND", "4": "SW", "5": "X5",
                                                          "6": "X6", "7": "GND"})
        testing.add_fp(board, "D1", "Diode_SMD", "D_SOD-123F", (13.75, 9.25), nets={"1": "Y", "2": "SW"})   # as laemp
        ctx = rc_common.Ctx(str(board))
        import netroute
        u1, d1 = self._pads(ctx, ("U1", "4"), ("D1", "2"))
        A, B = rc_common.P(u1.GetPosition()), rc_common.P(d1.GetPosition())
        pmin = rc_common.pad_min_dim(u1, pcbnew.F_Cu)
        self.assertIsNone(rc_common.grid_route(ctx, "SW", "Power", pcbnew.F_Cu, A, B, pmin,
                                               span=rc_common.dist(A, B)))      # a run as wide as the pad does not fit
        ok, why = netroute.route_leg(ctx, "SW", u1, d1, [pcbnew.F_Cu], 0.8)
        self.assertTrue(ok, why)
        self.assertLess(self._one_width(ctx, "SW"), pmin)       # one run, narrower than the pad where it must be
        self._gate_widths_pass(ctx, "SW")

    def test_neck_leaves_a_middle_pin_away_from_the_pocket(self):     # laemp U5.2 (SOT-23-6 middle pin) -> L1.1
        # the laemp U5 neighbourhood (bottom side), moved by (-100, -95); L1 stands in for the custom NPI105C inductor
        board = testing.make_board(self.tmp, (30.0, 22.0), 2, {"Power": {"track_width": 0.8, "nets": ["SW"]}})
        for ref, lib, name, pos, rot, nets in (
                ("R1", "Resistor_SMD", "R_0603_1608Metric", (9.5, 7.25), 0, {"1": "P5", "2": "FB"}),
                ("C3", "Capacitor_SMD", "C_0603_1608Metric", (9.5, 5.5), 180, {"1": "FB", "2": "P5"}),
                ("R2", "Resistor_SMD", "R_0603_1608Metric", (12.0, 4.75), 90, {"1": "FB", "2": "GND"}),
                ("C23", "Capacitor_SMD", "C_1210_3225Metric", (8.75, 9.75), 180, {"1": "V24", "2": "GND"}),
                ("U5", "Package_TO_SOT_SMD", "SOT-23-6", (13.0, 8.5), 90,
                 {"1": "GND", "2": "SW", "3": "V24", "4": "FB", "5": "EN", "6": "BOOT"}),
                ("C2", "Capacitor_SMD", "C_0805_2012Metric", (16.0, 8.5), -90, {"1": "BOOT", "2": "SW"}),
                ("L1", "Resistor_SMD", "R_2512_6332Metric", (10.9, 16.5), 180, {"1": "SW", "2": "P5"})):
            testing.add_fp(board, ref, lib, name, pos, -rot, "B", nets)      # add_fp flips after rotating
        ctx = rc_common.Ctx(str(board))
        import netroute
        u5, l1 = self._pads(ctx, ("U5", "2"), ("L1", "1"))
        self.assertAlmostEqual(rc_common.P(u5.GetPosition())[1], 9.64, places=1)   # pins 1-3 face the inductor
        ok, why = netroute.route_leg(ctx, "SW", u5, l1, [pcbnew.B_Cu], 0.8)
        self.assertTrue(ok, why)
        uf = netroute.components(ctx, "SW", [u5, l1])
        self.assertEqual(uf.find(0), uf.find(1))
        self.assertLessEqual(self._one_width(ctx, "SW"), rc_common.pad_min_dim(u5, pcbnew.B_Cu) + 1e-6)
        self._gate_widths_pass(ctx, "SW")

    def test_two_legs_from_one_fine_pitch_pad_pass_the_gate(self):    # laemp U5.2 -> L1.1 and U5.2 -> C2.2
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, {"Power": {"track_width": 0.8, "nets": ["SW"]}})
        qfn = ("Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm")
        testing.add_fp(board, "U1", *qfn, (15, 10), nets={"1": "SW", "2": "X2", "16": "X16", "17": "GND"})
        testing.add_fp(board, "R1", *R06, (9.0, 7.5), nets={"2": "SW", "1": "Z1"})
        testing.add_fp(board, "R2", *R06, (9.0, 12.0), nets={"2": "SW", "1": "Z2"})
        ctx = rc_common.Ctx(str(board))
        import netroute
        u1, r1, r2 = self._pads(ctx, ("U1", "1"), ("R1", "2"), ("R2", "2"))
        for target in (r1, r2):                              # both legs start at the 0.25 mm wide U1.1
            ok, why = netroute.route_leg(ctx, "SW", u1, target, [pcbnew.F_Cu], 0.8)
            self.assertTrue(ok, why)
        self._gate_widths_pass(ctx, "SW")

    def test_neck_to_neck_leg_keeps_a_body(self):                    # laemp U1.2 -> U1.3 (adjacent SW pins)
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, {"Power": {"track_width": 0.8, "nets": ["SW"]}})
        qfn = ("Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm")
        testing.add_fp(board, "U1", *qfn, (15, 10), nets={"1": "SW", "2": "SW", "3": "X3", "16": "X16", "17": "GND"})
        ctx = rc_common.Ctx(str(board))
        import netroute
        u1, u2 = self._pads(ctx, ("U1", "1"), ("U1", "2"))
        ok, why = netroute.route_leg(ctx, "SW", u1, u2, [pcbnew.F_Cu], 0.8)
        self.assertTrue(ok, why)
        self._gate_widths_pass(ctx, "SW")                    # two necks meeting at one node are a thin run

    def test_run_enters_each_pad_at_its_edge(self):                    # ruling R28 (laemp switch nodes 5.01 -> 2.65 mm)
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, None)
        cap = ("Capacitor_SMD", "C_1206_3216Metric")
        testing.add_fp(board, "C1", *cap, (6, 10), nets={"2": "A"})
        testing.add_fp(board, "C2", *cap, (20, 10), nets={"1": "A"})
        ctx = rc_common.Ctx(str(board))
        import netroute
        c1, c2 = self._pads(ctx, ("C1", "2"), ("C2", "1"))
        ok, why = netroute.route_leg(ctx, "A", c1, c2, [pcbnew.F_Cu], 0.5)
        self.assertTrue(ok, why)
        trk = _fx.tracks_of(ctx, "A")
        ends = [p for t in trk for p in (t.GetStart(), t.GetEnd())]
        for pad in (c1, c2):
            inside = [p for p in ends if pad.HitTest(p, 0)]
            self.assertTrue(inside)                                         # still joined to the pad ...
            self.assertFalse(any(rc_common.dist(rc_common.P(p), rc_common.P(pad.GetPosition())) < 0.2 for p in inside))
        span = rc_common.dist(rc_common.P(c1.GetPosition()), rc_common.P(c2.GetPosition()))
        self.assertLess(sum(pcbnew.ToMM(t.GetLength()) for t in trk), span - 1.0)   # ... without the copper in the pads
        self.assertTrue(_connected(ctx, "A"))

    def test_trunk_leg_never_falls_back_to_another_width(self):         # ruling R28: one width per trunk
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, None)
        testing.add_fp(board, "R1", *R06, (6, 10), nets={"2": "A"})
        testing.add_fp(board, "R2", *R06, (20, 10), nets={"1": "A", "2": "Y"})
        # foreign wall round R2 with a 1.0 mm gap (0.8 mm clear between the 0.2 mm wall tracks) on the left side
        testing.add_track(board, "X", [(17, 10.5), (17, 13), (23, 13), (23, 7), (17, 7), (17, 9.5)], 0.2)
        ctx = rc_common.Ctx(str(board))
        import netroute
        r1, r2 = self._pads(ctx, ("R1", "2"), ("R2", "1"))
        ok, why = netroute.route_leg(ctx, "A", r1, r2, [pcbnew.F_Cu], 0.8)
        self.assertFalse(ok)                                   # 0.8 + 2 x 0.2 clearance does not fit the gap
        self.assertEqual(_fx.tracks_of(ctx, "A"), [])           # and no narrower run instead: the leg is left open

    def test_long_leg_uses_a_coarser_grid(self):
        board = testing.make_board(self.tmp, (100.0, 30.0), 2, None)
        testing.add_fp(board, "R1", *R06, (10, 15), nets={"2": "A"})
        testing.add_fp(board, "R2", *R06, (85, 15), nets={"1": "A"})
        ctx = rc_common.Ctx(str(board))
        import netroute
        r1, r2 = self._pads(ctx, ("R1", "2"), ("R2", "1"))
        A, B = rc_common.P(r1.GetPosition()), rc_common.P(r2.GetPosition())
        self.assertGreater(rc_common.grid_cells(A, B, rc_common.dist(A, B)), rc_common.GRID_CELLS_MAX)  # 0.1 mm: too big
        ok, why = netroute.route_leg(ctx, "A", r1, r2, [pcbnew.F_Cu], 0.2)
        self.assertTrue(ok, why)
        self.assertTrue(_connected(ctx, "A"))

    def test_pad_inside_a_footprint_keepout_is_named(self):              # laemp C3 / R2 / C10 / TP1 in A1's RF keepout
        board = testing.make_board(self.tmp, (30.0, 20.0), 2, None)
        testing.add_fp(board, "R1", *R06, (6, 10), nets={"2": "A"})
        testing.add_fp(board, "R2", *R06, (20, 10), nets={"1": "A", "2": "Y"})

        def go(b):
            r2 = next(f for f in b.GetFootprints() if f.GetReference() == "R2")
            z = pcbnew.ZONE(r2)
            ls = pcbnew.LSET()
            ls.AddLayer(pcbnew.F_Cu)
            z.SetLayerSet(ls)
            ol = pcbnew.SHAPE_LINE_CHAIN()
            for x, y in ((17, 7), (23, 7), (23, 13), (17, 13)):
                ol.Append(testing._vec(x, y))
            ol.SetClosed(True)
            z.Outline().AddOutline(ol)
            z.SetIsRuleArea(True)
            z.SetDoNotAllowTracks(True)
            z.SetZoneName("RF Copper Keep Out")
            r2.Add(z)
        testing._edit(board, go)
        ctx = rc_common.Ctx(str(board))
        import netroute
        r1, r2 = self._pads(ctx, ("R1", "2"), ("R2", "1"))
        ok, why = netroute.route_leg(ctx, "A", r1, r2, [pcbnew.F_Cu], 0.2)
        self.assertFalse(ok)
        self.assertIn("pad R2.1 inside rule area 'RF Copper Keep Out' (no tracks on F.Cu)", why)

    def test_pads_on_both_sides_are_left_to_freerouting(self):          # laemp LED nets: LEDs on F, drivers on B
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        for f in ctx.fps:
            if f.GetReference() == "U2":
                f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        c = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, None, False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertEqual([n for n, _ in log.skipped], ["VOUT"])
        self.assertIn("left to Freerouting", log.skipped[0][1])
        self.assertTrue(_fx.tracks_of(ctx, "VOUT"))             # the front-side pads are still joined
        self.assertFalse(any(t.GetLayer() == pcbnew.B_Cu for t in _fx.tracks_of(ctx, "VOUT")))

    def test_front_pads_are_joined_when_the_first_pad_is_on_the_back(self):   # ruling R27 (flaky 4/12 before)
        # the pad order follows the footprint order KiCad gives the board; with the back-side U2.8 first, route_net
        # grew only the tree of pad 0, every leg from it needed a via, and the front pads stayed apart
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        for f in ctx.fps:
            if f.GetReference() == "U2":
                f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        u28 = [p for p in ctx.pads if p.GetNetname() == "VOUT" and p.GetParentFootprint().GetReference() == "U2"]
        ctx.pads = u28 + [p for p in ctx.pads if p not in u28]
        c = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, None, False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual([n for n, _ in log.skipped], ["VOUT"])
        front = [p for p in ctx.pads if p.GetNetname() == "VOUT" and p not in u28]
        import netroute
        uf = netroute.components(ctx, "VOUT", front)
        self.assertEqual(len({uf.find(i) for i in range(len(front))}), 1)   # D1.1, C2.1, R1.1 joined on F.Cu

    def test_fed_pad_the_pour_misses_is_routed(self):                  # ruling R27 (laemp U3.6/U4.6/U6.6 on +15V)
        import pours
        from pcbkit.constraints import PourRule
        board, _ = testing.boost_fixture(self.tmp)
        testing.add_zone(board, "VIN", "F.Cu", (11.0, 27.0, 17.0, 33.0))       # covers C1 only, not U1.4/U1.5
        ctx = rc_common.Ctx(str(board))
        pours.refill(ctx.b)
        c = _fx.cons(blocks=[_fx.boost_block()],
                     nets=[_fx.NetRule("VIN", 0.5, 0.5, None, False, _fx.SRC)],
                     pours=[PourRule("VIN", ["F.Cu"], 1.0, ["B1"], False, 1, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())
        vin = [p for p in ctx.pads if p.GetNetname() == "VIN" and p.GetParentFootprint().GetReference() in ("U1", "C1")]
        import netroute
        uf = netroute.components(ctx, "VIN", vin)
        self.assertEqual(len({uf.find(i) for i in range(len(vin))}), 1, (log.routed, log.failed))
        self.assertIn("VIN", log.routed)
        self.assertTrue(all(t.IsLocked() for t in _fx.tracks_of(ctx, "VIN")))

    def test_unknown_current_uses_given_width(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", None, 0.5, None, False, _fx.SRC)])
        power.route_power(ctx, c, skip_nets=set())
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.5) < 1e-6 for t in _fx.tracks_of(ctx, "VIN")))


class SensitiveTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.board, _ = testing.boost_fixture(self.tmp)
        # SIG_A needs a second pad to be routable; rotated so pad 1 faces U2
        testing.add_fp(self.board, "R5", *R06, (26.0, 39.0), rot=180, nets={"1": "SIG_A", "2": "SIG_E"})
        # a bit of switch-node copper that the straight SIG_A route would pass 4.6 mm from
        testing.add_track(self.board, "SW", [(31.8, 42.2), (32.2, 42.2)], 0.5)

    def load(self):
        ctx = rc_common.Ctx(str(self.board))
        _fx.compact_loop(ctx)
        return ctx

    def constraints(self, apart=True):
        blocks = [_fx.boost_block(), Block("B2", "mcu", "U2", ["U2", "R5"], None, _fx.SRC)]
        ka = [KeepApart("net:SW", "U2", 5.0, _fx.SRC)] if apart else []
        return _fx.cons(blocks=blocks, loops=[_fx.boost_loop()], keep_apart=ka)

    def test_sensitive_route_keeps_away_from_sw(self):
        ctx = self.load()
        c = self.constraints()
        self.assertEqual([n for n, _ in critical.route_loops(ctx, c).failed if n != "U1_loop"], [])   # legs routed
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertGreaterEqual(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)
        sig = _fx.tracks_of(ctx, "SIG_A")
        self.assertTrue(all(t.IsLocked() and abs(pcbnew.ToMM(t.GetWidth()) - 0.2) < 1e-6 for t in sig))
        # power nets of the mcu block (class Power) are not signals
        self.assertTrue(all(n not in log.routed for n in ("GND", "VOUT")))
        skipped = dict(log.skipped)                       # dropped candidates are reported, not silent
        self.assertIn("ground", skipped["GND"])
        self.assertIn("net class Power", skipped["VOUT"])
        self.assertIn("single pad", skipped["SIG_B"])

    def test_keep_apart_is_what_moves_the_route(self):
        ctx = self.load()
        c = self.constraints(apart=False)
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertLess(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)

    def test_feedback_net_is_routed(self):
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("FB", log.routed)
        self.assertNotIn("FB", [n for n, _ in log.failed])
        self.assertTrue(_connected(ctx, "FB"))
        fb = _fx.tracks_of(ctx, "FB")
        self.assertTrue(fb)
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.2) < 1e-6 for t in fb))     # Default class width

    def test_feedback_net_in_custom_class_uses_its_class_width(self):
        import json
        pro = self.board.with_suffix(".kicad_pro")
        d = json.loads(pro.read_text(encoding="utf-8"))
        sig = dict(d["net_settings"]["classes"][0], name="Sig", track_width=0.3, priority=1)
        d["net_settings"]["classes"].append(sig)
        d["net_settings"]["netclass_patterns"].append({"netclass": "Sig", "pattern": "FB"})
        pro.write_text(json.dumps(d), encoding="utf-8")
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("FB", log.routed)
        self.assertTrue(_connected(ctx, "FB"))
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.3) < 1e-6 for t in _fx.tracks_of(ctx, "FB")))

    def test_own_pad_inside_keep_apart_enters_there_and_is_named(self):     # ruling R24 (laemp CTRL_*)
        ctx = self.load()
        c = self.constraints()
        c.keep_apart = [KeepApart("net:SW", "U2", 30.0, _fx.SRC)]      # SW copper is within 30 mm of the SIG_A pads
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)                             # was failed: the net could not leave its pad
        self.assertTrue(_connected(ctx, "SIG_A"))
        self.assertTrue(any("keep-apart net:SW ~ U2" in n and "only at that pad" in n for n in log.notes), log.notes)

    def test_own_pad_inside_keep_apart_keeps_the_rest_of_the_region(self):
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        obs, notes = signals.keep_apart_obstacles(ctx, c, "SIG_A")
        self.assertEqual(notes, [])                                    # 5 mm: no SIG_A pad inside, region whole
        whole = sum(o.Area() for o in obs)
        sw = rc_common.P(next(p for p in ctx.pads if p.GetNetname() == "SW").GetPosition())
        u2 = next(f for f in ctx.fps if f.GetReference() == "U2")
        pad = next(p for p in u2.Pads() if p.GetNetname() == "SIG_A")
        pad.SetPosition(rc_common.V(sw[0] + 3.0, sw[1]))               # now 3 mm from SW copper: inside the region
        obs2, notes2 = signals.keep_apart_obstacles(ctx, c, "SIG_A")
        self.assertTrue(notes2)
        cut = sum(o.Area() for o in obs2)
        self.assertLess(cut, whole)                                    # a hole round the pad ...
        self.assertGreater(cut, 0.5 * whole)                           # ... not the whole region dropped

    def test_failed_signal_net_leaves_no_partial_copper(self):
        testing.add_fp(self.board, "R6", *R06, (6.0, 44.0), nets={"1": "SIG_A", "2": "SIG_E"})
        testing.add_track(self.board, "VIN", [(3.5, 42.5), (8.5, 42.5), (8.5, 45.5), (3.5, 45.5), (3.5, 42.5)], 0.3)
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        why = dict(log.failed)["SIG_A"]
        self.assertIn("left to Freerouting", why)
        self.assertEqual([t for t in ctx.tracks() if t.GetNetname() == "SIG_A"], [])   # R5 - U2 was routed, then removed

    def test_short_signal_nets_are_routed_first(self):
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        import netroute
        order, real = [], netroute.route_net

        def spy(ctx_, net, *a, **k):
            order.append(net)
            return real(ctx_, net, *a, **k)
        netroute.route_net = spy
        try:
            signals.route_sensitive(ctx, c)
        finally:
            netroute.route_net = real
        self.assertEqual(sorted(order), sorted(set(order)))
        spans = [signals.net_span(ctx, n) for n in order]
        self.assertEqual(spans, sorted(spans), list(zip(order, spans)))
        self.assertGreater(len(order), 1)

    def test_mcu_net_far_from_switching_block_is_left_alone(self):
        ctx = self.load()
        c = self.constraints()
        c.blocks[0].members = ["U1"]            # switching block shrinks to U1 at (22,25); U2 nets are > 10 mm away
        log = signals.route_sensitive(ctx, c)
        self.assertNotIn("SIG_A", log.routed)
        self.assertEqual(_fx.tracks_of(ctx, "SIG_A"), [])


class ClearanceTests(unittest.TestCase):
    """Foreign copper is kept apart by max(own class clearance, foreign class clearance); under -I only the
    .kicad_pro knows the classes, so the resolver set by netroute must be used."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        b = testing.make_board(Path(t.name), size=(50.0, 50.0),
                               netclasses={"Power": {"track_width": 0.5, "clearance": 0.6, "nets": ["VP"]}})
        testing.add_fp(b, "R1", "Resistor_SMD", "R_0603_1608Metric", (10.0, 25), rot=180, nets={1: "A", 2: "N1"})
        testing.add_fp(b, "R2", "Resistor_SMD", "R_0603_1608Metric", (40.0, 25), nets={1: "A", 2: "N2"})
        testing.add_track(b, "VP", [(20, 25.7), (30, 25.7)], 0.5)       # 0.35 mm (edge to edge) from a straight A track at y = 25
        self.board = b

    def gap_to_vp(self, pts, w):
        from rc_common import seg_point_dist
        best = 1e9
        for a, c in zip(pts, pts[1:]):
            n = max(1, int(((c[0] - a[0]) ** 2 + (c[1] - a[1]) ** 2) ** 0.5 / 0.05))
            for k in range(n + 1):
                p = (a[0] + (c[0] - a[0]) * k / n, a[1] + (c[1] - a[1]) * k / n)
                best = min(best, seg_point_dist((20, 25.7), (30, 25.7), p) - 0.25 - w / 2)
        return best

    def test_default_net_keeps_power_class_clearance(self):
        import netroute
        ctx = rc_common.Ctx(str(self.board))
        pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10.775, 25), (39.225, 25), 0.2, span=30.0)
        self.assertLess(self.gap_to_vp(pts, 0.2), 0.6)                  # without the resolver: Default 0.2 is used

        ctx = rc_common.Ctx(str(self.board))
        pa, pb = [p for p in ctx.pads if p.GetNetname() == "A"]
        ok, why = netroute.route_leg(ctx, "A", pa, pb, [pcbnew.F_Cu], 0.2)
        self.assertTrue(ok, why)
        trk = _fx.tracks_of(ctx, "A")
        segs = [((pcbnew.ToMM(t.GetStart().x), pcbnew.ToMM(t.GetStart().y)),
                 (pcbnew.ToMM(t.GetEnd().x), pcbnew.ToMM(t.GetEnd().y))) for t in trk]
        gap = min(self.gap_to_vp(list(s), 0.2) for s in segs)
        self.assertGreaterEqual(gap, 0.6 - 0.01)                        # max(0.2 own, 0.6 Power) wins


if __name__ == "__main__":
    unittest.main()
