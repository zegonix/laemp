import _paths  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
import pcbnew  # noqa: E402
import pours  # noqa: E402
import vias  # noqa: E402
from checks import pours as gate_pours  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Block, HeatCopper, PourRule  # noqa: E402

QFN = ("Package_DFN_QFN", "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm")


def save_keep_project(board, path):
    """SaveBoard rewrites the .kicad_pro (dropping net classes): keep ours."""
    pro = Path(path).with_suffix(".kicad_pro")
    keep = pro.read_bytes()
    pcbnew.SaveBoard(str(path), board)
    pro.write_bytes(keep)


def new_vias(board):
    return [t for t in board.Tracks() if t.GetClass() == "PCB_VIA"]


def pad_contains(board, ref, num, pos):
    for fp in board.GetFootprints():
        if fp.GetReference() == ref:
            return fp.FindPadByNumber(num).HitTest(pos, 0)
    raise KeyError(ref)


def in_keepout(board, pos):
    return any(z.GetIsRuleArea() and z.GetDoNotAllowVias() and z.Outline().Contains(pos) for z in board.Zones())


def gnd_rule(layers, feeds=None, neck=0.3):
    return PourRule("GND", layers, neck, feeds or [], False, 1 if feeds else 0, _fx.SRC)


class PourTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def fixture(self, name, layers):
        d = self.tmp / name
        d.mkdir()
        board, _ = testing.boost_fixture(d, layers=layers)
        return board

    def test_pour_covers_fed_pads_and_neck(self):
        path = self.fixture("two", 2)
        b = pcbnew.LoadBoard(str(path))
        c = _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["F.Cu"], ["B1"])])
        zones = pours.make_pours(b, c)                         # fills what it makes
        self.assertEqual([z.GetZoneName() for z in zones], ["pcb-route:GND:F.Cu"])
        self.assertEqual(pours.notes, [])
        save_keep_project(b, path)
        res = gate_pours.check_pours(gatectx.GateCtx(path), c)
        self.assertTrue(res.passed, [o.message if hasattr(o, "message") else o for o in res.offenders])

    def test_rerun_replaces_own_zones_and_keeps_swig_types(self):
        """make_pours drops the zones of an earlier run; BOARD.Remove + garbage collection would corrupt pcbnew's
        SWIG types for the whole process (testing.swig_probe)."""
        path = self.fixture("rerun", 2)
        c = _fx.cons(pours=[gnd_rule(["F.Cu", "B.Cu"])])
        b = pcbnew.LoadBoard(str(path))
        self.assertEqual(len(pours.make_pours(b, c)), 2)
        save_keep_project(b, path)                     # the earlier run's zones are in the file the probe loads
        body = ("import pours\nfrom pcbkit.constraints import Constraints, PourRule, Source\n"
                "c = Constraints(board='proj', pours=[PourRule('GND', ['F.Cu', 'B.Cu'], 0.3, [], False, 0, "
                "Source('user', 'test'))])\nmade = pours.make_pours(board, c)\n"
                "assert len(list(board.Zones())) == 2 and len(made) == 2, len(list(board.Zones()))\n")
        paths = [_paths._SKILLS / "pcb-route" / "scripts", _paths._SKILLS / "layout-gate" / "scripts",
                 _paths._SKILLS / "kicad-route-cleanup" / "scripts", _paths._SKILLS / "_pcbkit"]
        self.assertEqual(testing.swig_probe(path, body, paths), (len(testing._BOOST), 0, "BOARD"))

    def test_no_pours_no_zones(self):
        b = pcbnew.LoadBoard(str(self.fixture("none", 2)))
        self.assertEqual(pours.make_pours(b, _fx.cons()), [])
        self.assertEqual(len(list(b.Zones())), 0)

    def test_two_layer_board_no_inner_names(self):            # Review Focus 3
        b2 = pcbnew.LoadBoard(str(self.fixture("two2", 2)))
        c2 = _fx.cons(blocks=[_fx.boost_block()],
                      pours=[gnd_rule(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]), gnd_rule(["F.Cu"], ["B1"])])
        zones = pours.make_pours(b2, c2)
        self.assertEqual({b2.GetLayerName(z.GetLayer()) for z in zones}, {"F.Cu", "B.Cu"})
        self.assertEqual(sum(1 for n in pours.notes if "In1.Cu" in n or "In2.Cu" in n), 2)

    def test_zone_properties(self):
        path = self.fixture("props", 2)
        pro = path.with_suffix(".kicad_pro")
        d = json.loads(pro.read_text(encoding="utf-8"))
        d["board"]["design_settings"]["rules"]["min_track_width"] = 0.15
        pro.write_text(json.dumps(d), encoding="utf-8")
        b = pcbnew.LoadBoard(str(path))
        pours.make_pours(b, _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["F.Cu"], ["B1"])]))
        z = list(b.Zones())[0]
        self.assertEqual(z.GetNetname(), "GND")
        self.assertEqual(z.GetAssignedPriority(), 1)
        self.assertEqual(z.GetFillMode(), pcbnew.ZONE_FILL_MODE_POLYGONS)
        self.assertEqual(z.GetPadConnection(), pcbnew.ZONE_CONNECTION_THERMAL)
        self.assertAlmostEqual(pcbnew.ToMM(z.GetLocalClearance()), 0.2)
        # final review I10: the board's minimum track width, not the class width (0.5 for GND's Power class here)
        self.assertAlmostEqual(pcbnew.ToMM(z.GetMinThickness()), 0.15)

    def test_zone_min_thickness_falls_back_below_class_width(self):
        b = pcbnew.LoadBoard(str(self.fixture("props2", 2)))
        pours.make_pours(b, _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["F.Cu"], ["B1"])]))
        z = list(b.Zones())[0]
        self.assertLess(pcbnew.ToMM(z.GetMinThickness()), 0.5)
        self.assertAlmostEqual(pcbnew.ToMM(z.GetMinThickness()), pours.min_track_width(b, b.GetFileName()))

    def test_thermal_vias_inside_pad(self):
        d = self.tmp / "heat"
        path = testing.make_board(d)
        testing.add_fp(path, "U9", QFN[0], QFN[1], (25, 25), nets={"17": "GND"})
        b = pcbnew.LoadBoard(str(path))
        c = _fx.cons(heat=[HeatCopper("U9", "17", 2.0, 4, _fx.SRC)])
        n = vias.add_thermal_vias(b, c)                        # HeatCopper(U9, "17", vias=4)
        self.assertEqual(n, 4)
        vs = new_vias(b)
        self.assertEqual(len(vs), 4)
        self.assertTrue(all(pad_contains(b, "U9", "17", v.GetPosition()) for v in vs))
        self.assertTrue(all(v.GetNetname() == "GND" for v in vs))
        self.assertAlmostEqual(pcbnew.ToMM(vs[0].GetDrillValue()), 0.3)
        self.assertAlmostEqual(pcbnew.ToMM(vs[0].GetWidth(pcbnew.F_Cu)), 0.6)
        pts = [(pcbnew.ToMM(v.GetPosition().x), pcbnew.ToMM(v.GetPosition().y)) for v in vs]
        for i, p in enumerate(pts):                            # via pad to via pad >= clearance
            for q in pts[:i]:
                self.assertGreaterEqual(((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5 - 0.6, 0.2 - 1e-6)

    def test_thermal_vias_shortfall_returns_what_fits(self):
        path = testing.make_board(self.tmp / "heat2")
        testing.add_fp(path, "U9", QFN[0], QFN[1], (25, 25), nets={"17": "GND"})
        b = pcbnew.LoadBoard(str(path))
        n = vias.add_thermal_vias(b, _fx.cons(heat=[HeatCopper("U9", "17", 2.0, 50, _fx.SRC)]))
        self.assertTrue(0 < n < 50)
        self.assertEqual(len(new_vias(b)), n)
        self.assertTrue(any("only %d of 50" % n in s for s in vias.notes))
        self.assertTrue(all(pad_contains(b, "U9", "17", v.GetPosition()) for v in new_vias(b)))

    def test_thermal_vias_missing_pad_noted(self):
        path = testing.make_board(self.tmp / "heat3")
        b = pcbnew.LoadBoard(str(path))
        self.assertEqual(vias.add_thermal_vias(b, _fx.cons(heat=[HeatCopper("U9", "17", 2.0, 4, _fx.SRC)])), 0)
        self.assertEqual(len(vias.notes), 1)

    def test_no_stitching_in_keepout(self):
        b4 = pcbnew.LoadBoard(str(self.fixture("four", 4)))
        c4 = _fx.cons(pours=[gnd_rule(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])])
        pours.make_pours(b4, c4)
        ko = pcbnew.ZONE(b4)                                   # added after the fill: the fill still covers it
        ko.SetLayer(pcbnew.F_Cu)
        ko.SetIsRuleArea(True)
        ko.SetDoNotAllowVias(True)
        ko.SetDoNotAllowTracks(False)
        ko.SetDoNotAllowZoneFills(False)
        ko.SetDoNotAllowPads(False)
        ko.SetDoNotAllowFootprints(False)
        ko.Outline().AddOutline(self.rect(4.0, 3.0, 26.0, 12.0))
        b4.Add(ko)
        n = vias.add_stitching(b4, "GND", 4.0)
        self.assertGreater(n, 0)
        vs = new_vias(b4)
        self.assertEqual(len(vs), n)
        self.assertFalse(any(in_keepout(b4, v.GetPosition()) for v in vs))
        # not vacuous: without the keepout the grid would have put vias into that area
        ko.SetDoNotAllowVias(False)
        n2 = vias.add_stitching(b4, "GND", 4.0)
        self.assertGreater(n2, 0)
        self.assertTrue(any(4 < pcbnew.ToMM(v.GetPosition().x) < 26 and 3 < pcbnew.ToMM(v.GetPosition().y) < 12
                            for v in new_vias(b4)))

    @staticmethod
    def rect(x0, y0, x1, y1):
        ch = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            ch.Append(pcbnew.VECTOR2I(int(pcbnew.FromMM(x)), int(pcbnew.FromMM(y))))
        ch.SetClosed(True)
        return ch

    def test_stitching_needs_fill_on_every_layer(self):
        b = pcbnew.LoadBoard(str(self.fixture("nofill", 2)))
        self.assertEqual(vias.add_stitching(b, "GND", 4.0), 0)
        self.assertEqual(len(vias.stitch_notes), 1)
        self.assertIn("F.Cu", vias.stitch_notes[0])
        self.assertIn("B.Cu", vias.stitch_notes[0])

    def test_stitching_net_missing_noted(self):
        b = pcbnew.LoadBoard(str(self.fixture("nonet", 2)))
        self.assertEqual(vias.add_stitching(b, "NOPE", 4.0), 0)
        self.assertIn("NOPE", vias.stitch_notes[0])

    def test_stitching_keeps_clear_of_own_net_pads(self):
        b4 = pcbnew.LoadBoard(str(self.fixture("ownpad", 4)))
        pours.make_pours(b4, _fx.cons(pours=[gnd_rule(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])]))
        self.assertGreater(vias.add_stitching(b4, "GND", 1.0), 0)
        pads = [p for f in b4.GetFootprints() for p in f.Pads()]
        for v in new_vias(b4):
            self.assertFalse(any(p.HitTest(v.GetPosition(), int(pcbnew.FromMM(0.3 + 0.2 - 0.01))) for p in pads))

    # ---- outline algorithm -------------------------------------------------------------------------------------
    def rboard(self, name, positions, both=False):
        """Empty 50x50 board with one 0603 resistor (GND on pad 1) per (ref, x, y)."""
        path = testing.make_board(self.tmp / name)
        for ref, x, y in positions:
            testing.add_fp(path, ref, "Resistor_SMD", "R_0603_1608Metric", (x, y), nets={"1": "GND", "2": "GND" if both else "N_" + ref})
        return path

    @staticmethod
    def blocks(*pairs):
        return [Block(bid, "x", ref, [ref], None, _fx.SRC) for bid, ref in pairs]

    @staticmethod
    def pt(x, y):
        return pcbnew.VECTOR2I(int(pcbnew.FromMM(x)), int(pcbnew.FromMM(y)))

    def test_pour_on_opposite_side_of_all_front_block(self):
        path = self.fixture("opp", 2)
        b = pcbnew.LoadBoard(str(path))
        zones = pours.make_pours(b, _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["B.Cu"], ["B1"])]))
        self.assertEqual([b.GetLayerName(z.GetLayer()) for z in zones], ["B.Cu"])
        self.assertEqual(pours.notes, [])
        ol = zones[0].Outline()
        for fp in b.GetFootprints():
            if fp.GetReference() in _fx.BOOST_MEMBERS:
                self.assertTrue(ol.Contains(fp.GetPosition()), fp.GetReference())

    def two_blocks(self, name, neck, extra=None):
        path = self.rboard(name, [("R1", 10, 25), ("R2", 40, 25)])
        b = pcbnew.LoadBoard(str(path))
        for z in extra or []:
            b.Add(z(b))
        c = _fx.cons(blocks=self.blocks(("BA", "R1"), ("BB", "R2")),
                     pours=[gnd_rule(["F.Cu"], ["BA", "BB"], neck)])
        return b, c

    def test_two_blocks_joined_by_corridor_of_neck_width(self):
        b, c = self.two_blocks("two", 0.3)
        zones = pours.make_pours(b, c)
        self.assertEqual(len(zones), 1)
        ol = zones[0].Outline()
        self.assertEqual(ol.OutlineCount(), 1)
        self.assertEqual(pours.widenings[zones[0].GetZoneName()], 0)
        fill = pours._fill_of(b, c.pours[0], pcbnew.F_Cu)
        self.assertEqual(fill.OutlineCount(), 1)               # one fill piece reaching both blocks
        self.assertTrue(fill.Contains(self.pt(25, 25)))
        self.assertEqual(pours.notes, [])
        # corridor width max(2 * neck, 2.0), straight from the outline (a neck above ~1 mm cannot pass the gate's
        # check at thermal-relief pads, so the fill is not used for the wide case)
        area = pours.board_area(b, 0.5)
        for neck, width in ((0.3, 2.0), (1.5, 3.0)):
            rule = gnd_rule(["F.Cu"], ["BA", "BB"], neck)
            o = pours.build_outline(b, c, rule, pcbnew.F_Cu, area)
            h = width / 2.0
            self.assertEqual(o.OutlineCount(), 1)
            self.assertTrue(o.Contains(self.pt(25, 25 + h - 0.05)) and o.Contains(self.pt(25, 25 - h + 0.05)))
            self.assertFalse(o.Contains(self.pt(25, 25 + h + 0.05)) or o.Contains(self.pt(25, 25 - h - 0.05)))

    def test_large_neck_on_thermal_relief_pads_passes_without_neck_note(self):     # ruling R12
        for neck in (1.0, 1.2):
            path = self.rboard("neck%g" % neck, [("R1", 10, 25), ("R2", 40, 25)], both=True)
            b = pcbnew.LoadBoard(str(path))
            c = _fx.cons(blocks=self.blocks(("BA", "R1"), ("BB", "R2")),
                         pours=[gnd_rule(["F.Cu"], ["BA", "BB"], neck)])
            zones = pours.make_pours(b, c)
            self.assertEqual(pours.notes, [])
            self.assertLessEqual(pours.widenings[zones[0].GetZoneName()], pours.MAX_WIDEN)
            self.assertEqual(zones[0].GetPadConnection(), pcbnew.ZONE_CONNECTION_THERMAL)
            save_keep_project(b, path)
            res = gate_pours.check_pours(gatectx.GateCtx(path), c)
            self.assertTrue(res.passed, [o.detail for o in res.offenders])

    def test_outline_clipped_inside_board_edge_clearance(self):
        path = self.rboard("edge", [("R1", 1.5, 25)])          # hull would reach x < 0
        b = pcbnew.LoadBoard(str(path))
        c = _fx.cons(blocks=self.blocks(("BA", "R1")), pours=[gnd_rule(["F.Cu"], ["BA"])])
        zones = pours.make_pours(b, c)
        bb = zones[0].Outline().BBox()
        self.assertGreaterEqual(pcbnew.ToMM(bb.GetLeft()), 0.5 - 1e-3)          # Edge.Cuts at 0, clearance 0.5
        self.assertLess(pcbnew.ToMM(bb.GetLeft()), 0.5 + 0.05)                  # and it does reach the limit

    @staticmethod
    def keepout(rect, layer=pcbnew.F_Cu):
        def make(b):
            z = pcbnew.ZONE(b)
            z.SetLayer(layer)
            z.SetIsRuleArea(True)
            z.SetDoNotAllowZoneFills(True)
            z.SetDoNotAllowTracks(False)
            z.SetDoNotAllowVias(False)
            z.SetDoNotAllowPads(False)
            z.SetDoNotAllowFootprints(False)
            z.Outline().AddOutline(PourTests.rect(*rect))
            return z
        return make

    def test_outline_excludes_keepout_on_pour_layer(self):
        path = self.rboard("ko", [("R1", 25, 25)])
        b = pcbnew.LoadBoard(str(path))
        b.Add(self.keepout((25.9, 23.0, 28.0, 27.0))(b))
        c = _fx.cons(blocks=self.blocks(("BA", "R1")), pours=[gnd_rule(["F.Cu"], ["BA"])])
        zones = pours.make_pours(b, c)
        ol = zones[0].Outline()
        self.assertFalse(ol.Contains(self.pt(26.2, 25)))
        self.assertTrue(ol.Contains(self.pt(23.9, 25)))
        # a keepout on another layer does not cut this pour
        b2 = pcbnew.LoadBoard(str(path))
        b2.Add(self.keepout((25.9, 23.0, 28.0, 27.0), pcbnew.B_Cu)(b2))
        self.assertTrue(pours.make_pours(b2, c)[0].Outline().Contains(self.pt(26.2, 25)))

    def test_neck_retry_widens_corridor_until_it_passes(self):
        # a keepout 1.9 mm tall across the 2.0 mm corridor leaves two 0.05 mm slivers; at 3.0 mm they are 0.55 mm
        b, c = self.two_blocks("retry", 0.3, [self.keepout((18.0, 24.05, 32.0, 25.95))])
        zones = pours.make_pours(b, c)
        self.assertEqual(pours.widenings[zones[0].GetZoneName()], 1)
        self.assertEqual(pours.notes, [])
        self.assertTrue(zones[0].Outline().Contains(self.pt(25, 25 + 1.5 - 0.05)))      # now 3.0 mm wide

    def test_neck_retry_gives_up_and_reports(self):
        b, c = self.two_blocks("giveup", 0.3, [self.keepout((18.0, 20.0, 32.0, 30.0))])
        zones = pours.make_pours(b, c)
        self.assertEqual(pours.widenings[zones[0].GetZoneName()], pours.MAX_WIDEN)
        self.assertEqual(len(pours.notes), 1)
        self.assertIn("after %d corridor widenings" % pours.MAX_WIDEN, pours.notes[0])

    def test_plane_and_block_pour_get_distinct_names(self):
        b = pcbnew.LoadBoard(str(self.fixture("names", 2)))
        c = _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["F.Cu"]), gnd_rule(["F.Cu"], ["B1"])])
        zones = pours.make_pours(b, c)
        self.assertEqual(sorted(z.GetZoneName() for z in zones), ["pcb-route:GND:F.Cu", "pcb-route:GND:F.Cu:plane"])

def _v(x, y):
    return pcbnew.VECTOR2I(int(round(pcbnew.FromMM(x))), int(round(pcbnew.FromMM(y))))


class PlaneJoinTests(unittest.TestCase):                                   # ruling R27
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
    def test_pad_cut_off_from_the_plane_gets_a_via(self):              # ruling R27 (laemp: 51 GND pads cut off)
        from pcbkit import drc as _drc
        tmp = self.tmp / "planes"
        board = testing.make_board(tmp, (30.0, 20.0), layers=4)
        r = ("Resistor_SMD", "R_0603_1608Metric")
        testing.add_fp(board, "R1", *r, (10, 10), nets={"1": "A1", "2": "GND"})
        testing.add_fp(board, "R2", *r, (24, 10), nets={"1": "A2", "2": "GND"})
        testing.add_fp(board, "R3", *r, (13.825, 7.0), nets={"1": "X", "2": "X2"})        # pad 1 on the ring corner
        # a ring of net X round R1 cuts its GND fill island off on F.Cu; R2's side has a via to the plane
        ring = [(7.0, 7.0), (13.0, 7.0), (13.0, 13.0), (7.0, 13.0), (7.0, 7.0)]
        testing.add_track(board, "X", ring, 0.25)
        testing.add_zone(board, "GND", "F.Cu", (0.5, 0.5, 29.5, 19.5))
        testing.add_zone(board, "GND", "In1.Cu", (0.5, 0.5, 29.5, 19.5))
        b = pcbnew.LoadBoard(str(board))
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(_v(26.5, 10.0))
        v.SetWidth(pcbnew.FromMM(0.6))
        v.SetDrill(pcbnew.FromMM(0.3))
        v.SetNet(b.FindNet("GND"))
        b.Add(v)
        pours.refill(b)
        b.BuildConnectivity()
        self.assertGreater(b.GetConnectivity().GetUnconnectedCount(True), 0)
        placed, left = vias.connect_to_planes(b, ["In1.Cu"])
        self.assertEqual((placed, left), (1, []))
        b.BuildConnectivity()
        self.assertEqual(b.GetConnectivity().GetUnconnectedCount(True), 0)
        new = [t for t in b.Tracks() if t.IsLocked()]
        self.assertEqual(sorted(t.GetClass() for t in new), ["PCB_TRACK", "PCB_VIA"])    # locked via + stub
        out = tmp / "out.kicad_pcb"
        pcbnew.SaveBoard(str(out), b)
        import shutil
        shutil.copy2(board.with_suffix(".kicad_pro"), out.with_suffix(".kicad_pro"))
        rep = _drc.run_drc(out, Path(tempfile.mkdtemp(dir=str(tmp))) / "d.json", parity=False)
        bad = [x.get("type") for x in rep.get("violations", []) if x.get("severity") == "error"
               and x.get("type") in ("clearance", "hole_clearance", "copper_edge_clearance", "shorting_items",
                                     "tracks_crossing", "via_dangling", "track_dangling")]
        self.assertEqual(bad, [])

    def test_pad_already_on_the_plane_gets_nothing(self):
        board = testing.make_board(self.tmp / "planes2", (30.0, 20.0), layers=4)
        testing.add_fp(board, "R1", "Resistor_SMD", "R_0603_1608Metric", (10, 10), nets={"1": "A1", "2": "GND"})
        testing.add_fp(board, "R2", "Resistor_SMD", "R_0603_1608Metric", (20, 10), nets={"1": "A2", "2": "GND"})
        testing.add_zone(board, "GND", "F.Cu", (0.5, 0.5, 29.5, 19.5))
        testing.add_zone(board, "GND", "In1.Cu", (0.5, 0.5, 29.5, 19.5))
        b = pcbnew.LoadBoard(str(board))
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(_v(15.0, 15.0))
        v.SetWidth(pcbnew.FromMM(0.6))
        v.SetDrill(pcbnew.FromMM(0.3))
        v.SetNet(b.FindNet("GND"))
        b.Add(v)
        self.assertEqual(vias.connect_to_planes(b, ["In1.Cu"]), (0, []))

if __name__ == "__main__":
    unittest.main()
