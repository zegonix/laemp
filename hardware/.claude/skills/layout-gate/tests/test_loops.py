import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import loops  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Loop  # noqa: E402

R = ("Resistor_SMD", "R_0603_1608Metric")
# loop corners: A(10,10) B(14,10) C(14,15) D(10,15) -> 4 x 5 mm. A and B are on one net (a routable leg),
# C and D on another; the legs B-C and D-A join pads of different nets and stay straight.
CORNERS = {"RA": ((10, 10), "N1"), "RB": ((14, 10), "N1"), "RC": ((14, 15), "N2"), "RD": ((10, 15), "N2")}


class LoopTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.board = testing.make_board(Path(t.name))
        for ref, ((x, y), net) in CORNERS.items():     # R_0603 pad 1 sits 0.775 mm left of the centre
            testing.add_fp(self.board, ref, *R, (x + 0.775, y), nets={"1": net})
        self.loop = Loop("LP1", "B1", [(r, "1") for r in ("RA", "RB", "RC", "RD")], 30.0, None, 5.0, _fx.SRC)

    def g(self):
        return gatectx.GateCtx(self.board)

    def test_loop_area_placement_stage(self):
        poly = loops.loop_polygon(self.g(), self.loop, routed=False)
        self.assertAlmostEqual(abs(testing.shoelace(poly)), 20.0, delta=0.1)

    def test_loop_fails_over_limit(self):
        self.loop.max_area_mm2 = 15
        r = loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=False)
        self.assertFalse(r.passed)
        self.assertEqual([o.what for o in r.offenders], ["LP1"])
        self.assertAlmostEqual(r.value, 20.0 / 15, delta=0.01)

    def test_loop_passes_under_limit(self):
        r = loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=False)
        self.assertTrue(r.passed)
        self.assertAlmostEqual(r.value, 20.0 / 30, delta=0.01)

    def test_routed_leg_follows_copper(self):
        # leg A-B routed as a U-shaped track 3 mm out, 4 mm across, 3 mm back: adds 4 x 3 = 12 mm2
        testing.add_track(self.board, "N1", [(10, 10), (10, 7), (14, 7), (14, 10)], 0.3)
        poly = loops.loop_polygon(self.g(), self.loop, routed=True)
        self.assertAlmostEqual(abs(testing.shoelace(poly)), 32.0, delta=0.3)

    def test_routed_leg_follows_copper_across_via_hop(self):
        # same detour, the last stretch on B.Cu between two vias: the path crosses layers
        testing.add_track(self.board, "N1", [(10, 10), (10, 7), (14, 7)], 0.3)
        testing.add_track(self.board, "N1", [(14, 7), (14, 10)], 0.3, layer="B.Cu")
        self._add_vias([(14, 7), (14, 10)])
        poly = loops.loop_polygon(self.g(), self.loop, routed=True)
        self.assertAlmostEqual(abs(testing.shoelace(poly)), 32.0, delta=0.3)

    def _add_vias(self, pts):
        import pcbnew as pn

        def go(b):
            for x, y in pts:
                v = pn.PCB_VIA(b)
                v.SetPosition(testing._vec(x, y))
                v.SetNet(testing._net(b, "N1"))
                v.SetWidth(pn.FromMM(0.6))
                v.SetDrill(pn.FromMM(0.3))
                b.Add(v)
        testing._edit(self.board, go)

    def test_routed_without_copper_falls_back_to_straight(self):
        poly = loops.loop_polygon(self.g(), self.loop, routed=True)
        self.assertAlmostEqual(abs(testing.shoelace(poly)), 20.0, delta=0.1)

    def test_loop_with_fewer_than_three_pads_fails(self):
        self.loop.pads = [("RA", "1"), ("RA", "1"), ("RB", "1")]
        for routed in (False, True):
            r = loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=routed)
            self.assertFalse(r.passed)
            self.assertIn("loop LP1 has <3 distinct pads, area not checked", r.offenders[0].detail)

    def test_figure_eight_area_is_the_lobe_sum(self):                       # final review I1
        # A B D C crosses itself: two 4 x 2.5 mm triangles with apex at the centre; signed shoelace gives 0
        self.loop.pads = [("RA", "1"), ("RB", "1"), ("RD", "1"), ("RC", "1")]
        poly = loops.loop_polygon(self.g(), self.loop, routed=False)
        self.assertAlmostEqual(testing.shoelace(poly), 0.0, delta=0.01)
        self.assertAlmostEqual(loops.polygon_area(poly), 10.0, delta=0.05)
        self.loop.max_area_mm2 = 8
        r = loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=False)
        self.assertFalse(r.passed)
        self.assertIn("10.00 mm2", r.offenders[0].detail)

    def test_polygon_area_plain_and_degenerate(self):
        self.assertAlmostEqual(loops.polygon_area([(0, 0), (4, 0), (4, 5), (0, 5)]), 20.0, delta=1e-6)
        self.assertEqual(loops.polygon_area([(0, 0), (4, 0)]), 0.0)
        self.assertAlmostEqual(loops.polygon_area([(0, 0), (4, 0), (4, 0), (0, 0)]), 0.0)

    def test_switching_regulator_without_loop_fails(self):                  # final review C2
        c = _fx.cons_loops([])
        self.assertTrue(loops.check_loops(self.g(), c, routed=False).passed)
        c.loops_unknown = ["RA"]
        for routed in (False, True):
            r = loops.check_loops(self.g(), c, routed=routed)
            self.assertFalse(r.passed)
            self.assertEqual([o.what for o in r.offenders], ["RA"])
            self.assertIn("switching regulator RA has no loop rule", r.offenders[0].detail)
            self.assertIsNotNone(r.offenders[0].x)

    def test_duplicate_consecutive_pads_dropped(self):
        self.loop.pads = [("RA", "1"), ("RA", "1")] + self.loop.pads[1:]
        poly = loops.loop_polygon(self.g(), self.loop, routed=False)
        self.assertEqual(len(poly), 4)

    def test_sw_node_length_sums_all_layers(self):
        testing.add_track(self.board, "SW", [(20, 40), (24, 40)], 0.5)
        testing.add_track(self.board, "SW", [(24, 40), (24, 43)], 0.5, layer="B.Cu")
        self.assertAlmostEqual(loops.sw_node_length(self.g(), "SW"), 7.0, delta=0.001)

    def test_sw_node_too_long_fails_routed(self):
        testing.add_track(self.board, "SW", [(20, 40), (27, 40)], 0.5)     # 7 mm, max 5
        self.loop.sw_net, self.loop.max_sw_len_mm = "SW", 5.0
        c = _fx.cons_loops([self.loop])
        r = loops.check_loops(self.g(), c, routed=True)
        self.assertFalse(r.passed)
        self.assertIn("SW", {o.what for o in r.offenders})
        self.assertTrue(loops.check_loops(self.g(), c, routed=False).passed)   # no SW pads: nothing to span at placement

    def test_sw_node_pad_centres_too_far_apart_fails_at_placement(self):    # ruling R25 (laemp inductors 7-12 mm out)
        testing.add_fp(self.board, "RS1", *R, (30.775, 30), nets={"1": "SW"})   # pad 1 at (30, 30)
        testing.add_fp(self.board, "RS2", *R, (33.775, 30), nets={"1": "SW"})   # (33, 30): 3 mm
        testing.add_fp(self.board, "RS3", *R, (33.775, 34), nets={"1": "SW"})   # (33, 34): 3 + 4 = 7 mm tree
        self.loop.sw_net, self.loop.max_sw_len_mm = "SW", 5.0
        r = loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=False)
        self.assertFalse(r.passed)
        self.assertEqual([o.what for o in r.offenders], ["SW"])
        self.assertIn("switching node 7.00 mm (pad-centre tree) > 5.00 mm", r.offenders[0].detail)
        self.loop.max_sw_len_mm = 7.5
        self.assertTrue(loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=False).passed)

    def _buck_with_boot_cap(self):
        """U9 SW = pin 1, BOOT = pin 6; L9.1 on SW 2-3 mm away; boot cap C9 (BOOT to SW) 8 mm out; C8, a snubber
        (SW to R8, not an IC pin), counts. Returns pad positions."""
        sot = ("Package_TO_SOT_SMD", "SOT-23-6")
        testing.add_fp(self.board, "U9", *sot, (30, 30), nets={"1": "SW", "2": "GND", "5": "VIN", "6": "BOOT"})
        testing.add_fp(self.board, "L9", "Inductor_SMD", "L_1210_3225Metric", (28.0, 26.5), rot=90,
                       nets={"1": "SW", "2": "VOUT"})
        testing.add_fp(self.board, "C9", "Capacitor_SMD", "C_0603_1608Metric", (30, 40), nets={"1": "BOOT", "2": "SW"})
        pos = {k: _fx.pad_pos(self.board, *k) for k in (("U9", "1"), ("L9", "1"), ("C9", "2"))}
        self.loop.sw_net, self.loop.max_sw_len_mm = "SW", 5.0
        return pos

    def test_boot_cap_is_left_out_of_the_switching_node(self):              # ruling R26 (laemp C17 on U1's SW)
        pos = self._buck_with_boot_cap()
        g = self.g()
        self.assertEqual(loops.boot_cap_refs(g.rc.fps, "SW"), {"C9"})
        sw_l = loops.dist(pos[("U9", "1")], pos[("L9", "1")])
        self.assertLess(sw_l, 5.0)
        self.assertAlmostEqual(loops.sw_node_pad_length(g, "SW"), sw_l, places=6)
        self.assertTrue(loops.check_loops(g, _fx.cons_loops([self.loop]), routed=False).passed)

    def test_snubber_cap_on_the_switching_node_still_counts(self):
        self._buck_with_boot_cap()
        testing.add_fp(self.board, "C8", "Capacitor_SMD", "C_0603_1608Metric", (40, 30), nets={"1": "SW", "2": "SN"})
        testing.add_fp(self.board, "R8", *R, (44, 30), nets={"1": "SN", "2": "GND"})
        g = self.g()
        self.assertEqual(loops.boot_cap_refs(g.rc.fps, "SW"), {"C9"})
        self.assertFalse(loops.check_loops(g, _fx.cons_loops([self.loop]), routed=False).passed)

    def test_routed_boot_cap_branch_is_left_out(self):                       # ruling R26
        pos = self._buck_with_boot_cap()
        u, l, c = pos[("U9", "1")], pos[("L9", "1")], pos[("C9", "2")]
        mid = ((u[0] + l[0]) / 2, (u[1] + l[1]) / 2)
        testing.add_track(self.board, "SW", [u, mid, l], 0.5)
        testing.add_track(self.board, "SW", [mid, (mid[0] + 3, mid[1]), (mid[0] + 3, c[1]), c], 0.3)   # T at mid
        g = self.g()
        self.assertAlmostEqual(loops.sw_node_length(g, "SW"), loops.dist(u, l), places=3)
        self.assertTrue(loops.check_loops(g, _fx.cons_loops([self.loop]), routed=True).passed)

    def test_mst_length(self):
        self.assertAlmostEqual(loops.mst_length([(0, 0), (3, 0), (3, 4), (0, 0.5)]), 7.5, delta=1e-9)
        self.assertEqual(loops.mst_length([(1, 1)]), 0.0)

    def test_sw_node_short_enough_passes(self):
        testing.add_track(self.board, "SW", [(20, 40), (24, 40)], 0.5)
        self.loop.sw_net = "SW"
        self.assertTrue(loops.check_loops(self.g(), _fx.cons_loops([self.loop]), routed=True).passed)


if __name__ == "__main__":
    unittest.main()
