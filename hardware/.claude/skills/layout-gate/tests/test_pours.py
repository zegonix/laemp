import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import pours  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Block, Constraints, PourRule  # noqa: E402

R = ("Resistor_SMD", "R_0603_1608Metric")


def dumbbell(bridge):
    h = bridge / 2
    return [(7, 7), (13, 7), (13, 10 - h), (27, 10 - h), (27, 7), (33, 7), (33, 13), (27, 13), (27, 10 + h),
            (13, 10 + h), (13, 13), (7, 13)]


class PourTests(unittest.TestCase):
    def mk(self, layers=2):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return testing.make_board(Path(t.name), layers=layers)

    def cons(self, rule):
        return Constraints(board="proj", pours=[rule])

    def vout_board(self, bridge):
        board = self.mk()
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "RB", *R, (30, 10), nets={"1": "VOUT"})
        _fx.add_filled_zone(board, "VOUT", "F.Cu", dumbbell(bridge))
        return board

    def fed(self, net, neck, refs, one_piece=False):
        """A block pour (feeds_blocks): per-pad coverage and the neck are checked."""
        blk = Block("B1", "x", refs[0], list(refs), None, _fx.SRC)
        return Constraints(board="proj", blocks=[blk],
                           pours=[PourRule(net, ["F.Cu"], neck, ["B1"], one_piece, 1, _fx.SRC)])

    def test_pour_neck_too_narrow(self):
        board = self.vout_board(0.3)
        r = pours.check_pours(gatectx.GateCtx(board), self.fed("VOUT", 0.5, ["RA", "RB"]))
        self.assertFalse(r.passed)
        self.assertIn("neck", r.offenders[0].detail)

    def test_pour_neck_wide_enough(self):
        board = self.vout_board(0.8)
        r = pours.check_pours(gatectx.GateCtx(board), self.fed("VOUT", 0.5, ["RA", "RB"]))
        self.assertTrue(r.passed, r.offenders)

    def test_neck_ok_directly(self):
        board = self.vout_board(0.3)
        g = gatectx.GateCtx(board)
        z = [z for z in g.rc.zones][0]
        fill = z.GetFilledPolysList(g.layer_id("F.Cu"))
        pads = g.pads_of_net("VOUT")
        self.assertFalse(pours.neck_ok(fill, pads, 0.5))
        self.assertTrue(pours.neck_ok(fill, pads, 0.2))

    def test_fed_pad_not_covered_fails(self):
        board = self.mk()
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "RB", *R, (30, 10), nets={"1": "VOUT"})
        _fx.add_filled_zone(board, "VOUT", "F.Cu", _fx.rect(7, 7, 13, 13))
        r = pours.check_pours(gatectx.GateCtx(board), self.fed("VOUT", 0.5, ["RA", "RB"]))
        self.assertFalse(r.passed)
        self.assertIn("RB.1", r.offenders[0].detail)

    def test_whole_board_pour_skips_coverage_and_neck(self):                 # final review I10
        # an outer fill cut by tracks: one pad outside the fill, a narrow neck; only one_piece is checked
        board = self.vout_board(0.3)
        testing.add_fp(board, "RC", *R, (40, 30), nets={"1": "VOUT"})
        rule = PourRule("VOUT", ["F.Cu"], 0.5, [], False, 1, _fx.SRC)
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(rule))
        self.assertTrue(r.passed, r.offenders)
        rule.one_piece = True
        _fx.add_filled_zone(board, "VOUT", "F.Cu", _fx.rect(38, 38, 45, 45))
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(rule))
        self.assertFalse(r.passed)
        self.assertTrue(all("pieces" in o.detail for o in r.offenders), r.offenders)

    def test_one_piece_fails_with_two_islands(self):
        board = self.mk()
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "VOUT"})
        _fx.add_filled_zone(board, "VOUT", "F.Cu", _fx.rect(5, 5, 35, 35),
                            [_fx.rect(5, 5, 15, 15), _fx.rect(25, 25, 35, 35)])
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(PourRule("VOUT", ["F.Cu"], 0.5, [], True, 1, _fx.SRC)))
        self.assertFalse(r.passed)
        self.assertTrue(any("pieces" in o.detail for o in r.offenders))

    def test_one_piece_only_on_the_plane_layer(self):                       # ruling R28 (laemp GND)
        board = self.mk(layers=4)
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "GND"})
        testing.add_fp(board, "RB", *R, (30, 10), nets={"1": "GND"})
        _fx.add_filled_zone(board, "GND", "F.Cu", _fx.rect(5, 5, 35, 15),
                            fills=[_fx.rect(7, 7, 13, 13), _fx.rect(27, 7, 33, 13)])     # two pieces on F.Cu
        _fx.add_filled_zone(board, "GND", "In1.Cu", _fx.rect(5, 5, 35, 15))
        import pcbnew as pn

        def via(b):
            v = pn.PCB_VIA(b)
            v.SetViaType(pn.VIATYPE_THROUGH)
            v.SetPosition(testing._vec(12, 12))                             # RA's piece reaches In1, RB's does not
            v.SetWidth(pn.FromMM(0.6))
            v.SetDrill(pn.FromMM(0.3))
            v.SetNet(testing._net(b, "GND"))
            b.Add(v)
        testing._edit(board, via)
        rule = PourRule("GND", ["F.Cu", "In1.Cu"], 0.5, [], True, 0, _fx.SRC, ["In1.Cu"])
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(rule))
        details = [o.detail for o in r.offenders]
        self.assertFalse(any("pieces, must be one" in d for d in details), details)     # F.Cu may be pieces
        self.assertEqual(details, ["pad RB.1: its GND piece on F.Cu does not reach In1.Cu"])
        rule.one_piece_layers = None                                         # the old rule: every layer one piece
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(rule))
        self.assertTrue(any("GND fill on F.Cu is 2 pieces, must be one" in o.detail for o in r.offenders))

    def test_missing_zone_on_rule_layer_fails(self):
        board = self.mk()
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "VOUT"})
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(PourRule("VOUT", ["F.Cu"], 0.5, [], False, 1, _fx.SRC)))
        self.assertFalse(r.passed)

    def test_feeds_blocks_limits_fed_pads(self):
        from pcbkit.constraints import Block
        board = self.mk()
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "RB", *R, (30, 10), nets={"1": "VOUT"})
        _fx.add_filled_zone(board, "VOUT", "F.Cu", _fx.rect(7, 7, 13, 13))
        blk = Block("B1", "buck", "RA", ["RA"], None, _fx.SRC)
        c = Constraints(board="proj", blocks=[blk], pours=[PourRule("VOUT", ["F.Cu"], 0.5, ["B1"], False, 1, _fx.SRC)])
        self.assertTrue(pours.check_pours(gatectx.GateCtx(board), c).passed)

    def test_pour_rules_on_two_layer_board(self):              # Review Focus 3
        board = self.mk(2)
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "GND"})
        testing.add_fp(board, "RB", *R, (30, 30), side="B", nets={"1": "GND"})
        for layer in ("F.Cu", "B.Cu"):
            _fx.add_filled_zone(board, "GND", layer, _fx.rect(2, 2, 48, 48))
        g = gatectx.GateCtx(board)
        self.assertEqual(g.layer_id("In1.Cu"), -1)
        r = pours.check_pours(g, self.cons(PourRule("GND", ["F.Cu", "B.Cu"], 0.5, [], True, 1, _fx.SRC)))
        self.assertTrue(r.passed, r.offenders)

    def thermal_board(self, connection="THERMAL", third_x=40):
        board = self.mk()
        hdr = ("Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical")
        testing.add_fp(board, "J1", *hdr, (10, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "J2", *hdr, (20, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "J3", *hdr, (third_x, 10), nets={"1": "VOUT"})
        _fx.add_real_zone(board, "VOUT", "F.Cu", _fx.rect(5, 5, 25, 16), connection)
        return board

    def test_thermal_relief_pads_count_as_covered(self):
        # real refilled zone: each pad sits in a clearance ring joined by spokes, its centre is not in the fill
        board = self.thermal_board(third_x=15)
        g = gatectx.GateCtx(board)
        fill = [z for z in g.rc.zones][0].GetFilledPolysList(g.layer_id("F.Cu"))
        self.assertFalse(fill.Contains(g.pad("J1", "1").GetPosition()))
        r = pours.check_pours(g, self.fed("VOUT", 0.5, ["J1", "J2", "J3"], one_piece=True))
        self.assertTrue(r.passed, r.offenders)

    def thermal_dumbbell(self, bridge):
        board = self.mk()
        hdr = ("Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical")
        testing.add_fp(board, "J1", *hdr, (10, 10), nets={"1": "VOUT"})
        testing.add_fp(board, "J2", *hdr, (30, 10), nets={"1": "VOUT"})
        _fx.add_real_zone(board, "VOUT", "F.Cu", dumbbell(bridge), "THERMAL")
        g = gatectx.GateCtx(board)
        fill = [z for z in g.rc.zones][0].GetFilledPolysList(g.layer_id("F.Cu"))
        return g, fill, g.pads_of_net("VOUT")

    def test_neck_ok_thermal_pads_wide_body_r12(self):
        # neck 1.0 mm, thermal-relief THT pads whose spokes (0.5 mm) vanish in the deflated fill: the body decides
        g, fill, pads = self.thermal_dumbbell(2.0)
        self.assertFalse(fill.Contains(pads[0].GetPosition()))
        self.assertTrue(pours.neck_ok(fill, pads, 1.0))
        r = pours.check_pours(g, self.fed("VOUT", 1.0, ["J1", "J2"]))
        self.assertTrue(r.passed, r.offenders)

    def test_neck_ok_thermal_pads_narrow_body_still_fails(self):
        g, fill, pads = self.thermal_dumbbell(0.6)
        self.assertFalse(pours.neck_ok(fill, pads, 1.0))
        self.assertTrue(pours.neck_ok(fill, pads, 0.4))

    def test_pad_outside_thermal_zone_not_covered(self):
        board = self.thermal_board()
        r = pours.check_pours(gatectx.GateCtx(board), self.fed("VOUT", 0.5, ["J1", "J2", "J3"]))
        self.assertFalse(r.passed)
        self.assertEqual([o.detail.split()[1] for o in r.offenders if "not covered" in o.detail], ["J3.1"])

    def test_pad_with_no_connection_to_zone_not_covered(self):
        board = self.thermal_board("NONE", third_x=15)
        r = pours.check_pours(gatectx.GateCtx(board), self.fed("VOUT", 0.5, ["J1", "J2", "J3"]))
        self.assertFalse(r.passed)

    def test_rule_layer_absent_on_board_is_noted_not_failed(self):
        board = self.mk(2)
        testing.add_fp(board, "RA", *R, (10, 10), nets={"1": "GND"})
        r = pours.check_pours(gatectx.GateCtx(board), self.cons(PourRule("GND", ["In1.Cu"], 0.5, [], True, 1, _fx.SRC)))
        self.assertTrue(r.passed)
        self.assertTrue(any("In1.Cu" in n for n in r.notes))


if __name__ == "__main__":
    unittest.main()
