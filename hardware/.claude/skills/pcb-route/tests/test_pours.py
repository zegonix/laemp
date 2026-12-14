import _paths  # noqa: F401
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
from pcbkit.constraints import HeatCopper, PourRule  # noqa: E402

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
        zones = pours.make_pours(b, c)
        pours.refill(b)
        self.assertEqual([z.GetZoneName() for z in zones], ["pcb-route:GND:F.Cu"])
        self.assertEqual(pours.notes, [])
        save_keep_project(b, path)
        res = gate_pours.check_pours(gatectx.GateCtx(path), c)
        self.assertTrue(res.passed, [o.message if hasattr(o, "message") else o for o in res.offenders])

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
        self.assertTrue(all(b2.GetLayerName(z.GetLayer()) in {"F.Cu", "B.Cu"} for z in zones))

    def test_zone_properties(self):
        b = pcbnew.LoadBoard(str(self.fixture("props", 2)))
        pours.make_pours(b, _fx.cons(blocks=[_fx.boost_block()], pours=[gnd_rule(["F.Cu"], ["B1"])]))
        z = list(b.Zones())[0]
        self.assertEqual(z.GetNetname(), "GND")
        self.assertEqual(z.GetAssignedPriority(), 1)
        self.assertEqual(z.GetFillMode(), pcbnew.ZONE_FILL_MODE_POLYGONS)
        self.assertEqual(z.GetPadConnection(), pcbnew.ZONE_CONNECTION_THERMAL)
        self.assertAlmostEqual(pcbnew.ToMM(z.GetLocalClearance()), 0.2)
        self.assertAlmostEqual(pcbnew.ToMM(z.GetMinThickness()), 0.5)         # Power class track width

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
        pours.refill(b4)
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


if __name__ == "__main__":
    unittest.main()


