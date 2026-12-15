import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import proximity  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Constraints, KeepApart, KeepNear  # noqa: E402

R = ("Resistor_SMD", "R_0603_1608Metric")
C06 = ("Capacitor_SMD", "C_0603_1608Metric")
SOT = ("Package_TO_SOT_SMD", "SOT-23-6")
SOIC = ("Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm")
L1210 = ("Inductor_SMD", "L_1210_3225Metric")


class ProximityTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.board = testing.make_board(Path(t.name))
        testing.add_fp(self.board, "U1", *SOT, (15, 15), nets={"5": "VIN"})
        self.vin = _fx.pad_pos(self.board, "U1", "5")
        # C3: nearest pad 6 mm from U1 VIN; C4: nearest pad 1.0 mm away
        testing.add_fp(self.board, "C3", *C06, (self.vin[0] + 6 + 0.775, self.vin[1] + 8), nets={"1": "VIN"})
        testing.add_fp(self.board, "C4", *C06, (self.vin[0] + 1 + 0.775, self.vin[1]), nets={"1": "VIN"})
        testing.add_fp(self.board, "U2", *SOIC, (40, 40), nets={"8": "VOUT"})
        # L1 about 3 mm (courtyard to courtyard) left of U2
        testing.add_fp(self.board, "L1", *L1210, (30.0, 40), nets={"1": "SW"})

    def c(self, near=(), apart=()):
        return Constraints(board="proj", keep_near=list(near), keep_apart=list(apart))

    def g(self):
        return gatectx.GateCtx(self.board)

    def test_keep_near_and_keep_apart(self):
        g = self.g()
        gap = proximity.check_proximity(g, self.c(apart=[KeepApart("L1", "U2", 0.0, _fx.SRC)]))
        self.assertTrue(gap.passed)
        c = self.c([KeepNear("C3", "U1", "5", 2.0, _fx.SRC), KeepNear("C4", "U1", "5", 2.0, _fx.SRC)],
                   [KeepApart("L1", "U2", 99.0, _fx.SRC)])
        r = proximity.check_proximity(g, c)
        self.assertEqual({o.what for o in r.offenders}, {"C3", "L1~U2"})

    def test_keep_near_distance_is_pad_centre_to_pad_centre(self):
        v = self.vin
        c = self.c([KeepNear("C4", "U1", "5", 0.9, _fx.SRC)])      # 1.0 mm away, limit 0.9
        self.assertFalse(proximity.check_proximity(self.g(), c).passed)
        c = self.c([KeepNear("C4", "U1", "5", 1.05, _fx.SRC)])
        self.assertTrue(proximity.check_proximity(self.g(), c).passed, v)

    def test_keep_near_missing_target_pad_fails_with_explanation(self):
        r = proximity.check_proximity(self.g(), self.c([KeepNear("C4", "U1", "99", 2.0, _fx.SRC)]))
        self.assertFalse(r.passed)
        self.assertIn("U1.99", r.offenders[0].detail)

    def test_keep_near_pad_set_measures_to_the_nearest_pad(self):         # R21 follow-up (laemp U1 VIN 10..12)
        testing.add_fp(self.board, "U3", *SOIC, (15, 35), nets={n: "VIN2" for n in ("1", "2", "3", "4")})
        p4 = _fx.pad_pos(self.board, "U3", "4")
        testing.add_fp(self.board, "C5", *C06, (p4[0] - 1.5 - 0.775, p4[1]), nets={"2": "VIN2"})   # 1.5 mm from pad 4
        old = proximity.check_proximity(self.g(), self.c([KeepNear("C5", "U3", "1", 2.0, _fx.SRC)]))
        self.assertFalse(old.passed)                                           # single pad 1, 3.8 mm further up
        self.assertIn("from U3.1", old.offenders[0].detail)
        new = proximity.check_proximity(self.g(), self.c([KeepNear("C5", "U3", "1", 2.0, _fx.SRC, ["1", "2", "3", "4"])]))
        self.assertTrue(new.passed, [o.detail for o in new.offenders])
        self.assertAlmostEqual(new.value, 1.5 / 2.0, places=2)
        tight = proximity.check_proximity(self.g(), self.c([KeepNear("C5", "U3", "1", 1.0, _fx.SRC, ["1", "2", "3", "4"])]))
        self.assertIn("from U3.4", tight.offenders[0].detail)                  # the offender names the nearest pad
        gone = proximity.check_proximity(self.g(), self.c([KeepNear("C5", "U3", "1", 2.0, _fx.SRC, ["1", "9"])]))
        self.assertIn("U3.9", gone.offenders[0].detail)

    def test_keep_near_measures_from_the_pad_on_the_target_net(self):     # ruling R22 (laemp C13 -> U1 VIN)
        v = self.vin
        # C6: GND pad 1.0 mm from U1 VIN (pad 5), its VIN pad 2.55 mm away
        testing.add_fp(self.board, "C6", *C06, (v[0] - 1.0 - 0.775, v[1]), nets={"1": "VIN", "2": "GND"})
        r = proximity.check_proximity(self.g(), self.c([KeepNear("C6", "U1", "5", 2.0, _fx.SRC)]))
        self.assertFalse(r.passed)
        self.assertIn("2.55 mm from U1.5", r.offenders[0].detail)
        # a part with no pad on the target's net falls back to all of its pads
        testing.add_fp(self.board, "R9", *R, (v[0] - 1.0 - 0.775, v[1] + 6), nets={"1": "A", "2": "B"})
        self.assertTrue(proximity.check_proximity(self.g(), self.c([KeepNear("R9", "U1", "5", 6.1, _fx.SRC)])).passed)

    def test_keep_apart_courtyard_distance_is_edge_to_edge(self):
        g = self.g()
        fps = {f.GetReference(): f for f in g.rc.fps}
        u2_left = min(p[0] for p in proximity._courtyard(fps["U2"])[0].pts)     # courtyard outline, not its bbox
        l1_right = max(p[0] for p in proximity._courtyard(fps["L1"])[0].pts)
        gap = u2_left - l1_right
        self.assertGreater(gap, 3.0)
        self.assertLess(gap, 5.0)
        ok = proximity.check_proximity(g, self.c(apart=[KeepApart("L1", "U2", gap - 0.05, _fx.SRC)]))
        bad = proximity.check_proximity(g, self.c(apart=[KeepApart("L1", "U2", gap + 0.05, _fx.SRC)]))
        self.assertTrue(ok.passed)
        self.assertFalse(bad.passed)

    def test_keep_apart_with_nothing_to_measure_fails(self):
        r = proximity.check_proximity(self.g(), self.c(apart=[KeepApart("net:NOPE", "U2", 5.0, _fx.SRC)]))
        self.assertFalse(r.passed)
        self.assertEqual([o.what for o in r.offenders], ["net:NOPE~U2"])
        self.assertIn("net:NOPE", r.offenders[0].detail)

    def test_keep_apart_net_copper_versus_part(self):
        # SW track 1.5 mm above the U2 courtyard top edge vs min 5
        g = self.g()
        fp = [f for f in g.rc.fps if f.GetReference() == "U2"][0]
        import pcbnew as pn
        top = pn.ToMM(fp.GetCourtyard(g_layer(g, "U2")).BBox().GetY())
        testing.add_track(self.board, "SW", [(36, top - 1.5), (44, top - 1.5)], 0.5)
        g = self.g()
        r = proximity.check_proximity(g, self.c(apart=[KeepApart("net:SW", "U2", 5.0, _fx.SRC)]))
        self.assertEqual([o.what for o in r.offenders], ["net:SW~U2"])
        self.assertTrue(proximity.check_proximity(g, self.c(apart=[KeepApart("net:SW", "U2", 1.0, _fx.SRC)])).passed)


def g_layer(g, ref):
    import pcbnew as pn
    fp = [f for f in g.rc.fps if f.GetReference() == ref][0]
    return pn.B_CrtYd if fp.GetLayer() == pn.B_Cu else pn.F_CrtYd


if __name__ == "__main__":
    unittest.main()
