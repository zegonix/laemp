import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import locks  # noqa: E402
import strip  # noqa: E402
from pcbkit import safewrite, testing  # noqa: E402
from pcbkit.constraints import Constraints  # noqa: E402


class LocksStripTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.board_path, _ = testing.boost_fixture(self.tmp.name)
        self.proj = self.board_path.parent
        testing.add_track(self.board_path, "VIN", [(5, 22), (14, 30), (22, 25)], 0.5)
        testing.add_zone(self.board_path, "GND", "B.Cu", (1, 1, 49, 49))
        testing.add_zone(self.board_path, "", "F.Cu", (30, 30, 40, 40), rule_area=True)
        self.b = pn.LoadBoard(str(self.board_path))

    def tearDown(self):
        self.tmp.cleanup()

    def test_strip_keeps_rule_areas(self):
        self.assertGreater(len(list(self.b.Tracks())), 0)
        counts = strip.strip_copper(self.b)
        self.assertEqual(len(list(self.b.Tracks())), 0)
        zones = list(self.b.Zones())
        self.assertEqual(len(zones), 1)
        self.assertTrue(all(z.GetIsRuleArea() for z in zones))
        self.assertEqual(counts["tracks"], 2)
        self.assertEqual(counts["zones"], 1)
        self.assertEqual(counts["vias"] + counts["arcs"], 0)

    def test_apply_locks_refuses_when_open(self):      # Review Focus 1 (lock-setting path)
        before = self.board_path.read_bytes()
        (self.proj / "~proj.kicad_pcb.lck").write_text("x")
        with self.assertRaises(safewrite.ProjectOpen):
            locks.apply_locks(self.board_path, ["J1"])
        self.assertEqual(self.board_path.read_bytes(), before)

    def test_apply_locks_sets_locks_and_keeps_project(self):
        pro = self.board_path.with_suffix(".kicad_pro")
        pro_before = pro.read_bytes()
        board_before = self.board_path.read_bytes()
        self.assertEqual(locks.locked_refs(self.b), ["J1"])
        locks.apply_locks(self.board_path, ["U2", "J1"])
        self.assertEqual(locks.locked_refs(pn.LoadBoard(str(self.board_path))), ["J1", "U2"])
        self.assertEqual(pro.read_bytes(), pro_before)
        backups = list((self.proj / "layout" / "backups").glob("proj.kicad_pcb.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), board_before)       # the pre-lock board

    def test_apply_locks_unknown_ref(self):
        before = self.board_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "ZZ9"):
            locks.apply_locks(self.board_path, ["J1", "ZZ9"])
        self.assertEqual(self.board_path.read_bytes(), before)

    def test_propose_includes_connector_and_fixed(self):
        c = Constraints(board="proj")
        c.fixed = ["U2"]
        got = set(locks.propose_locks(self.b, c))
        self.assertTrue({"J1", "U2"} <= got)
        self.assertFalse({"C1", "R1", "L1"} & got)

    def test_propose_antenna_keepout(self):
        testing.add_zone(self.board_path, "", "F.Cu", (36, 36, 44, 44), rule_area=True)

        def name(b):
            for z in b.Zones():
                if z.GetIsRuleArea() and pn.ToMM(z.GetBoundingBox().GetLeft()) > 35:
                    z.SetZoneName("Antenna keepout")
        testing._edit(self.board_path, name)
        b = pn.LoadBoard(str(self.board_path))
        got = set(locks.propose_locks(b, Constraints(board="proj")))
        self.assertIn("U2", got)           # U2 sits at (40, 40) inside the keepout
        self.assertNotIn("U1", got)


class SwigRemoveHazardTest(unittest.TestCase):
    """BOARD.Remove + garbage collection corrupts pcbnew's SWIG types (seen running pcb-place on laemp: every
    footprint came back as a bare SwigPyObject in apply_sides). Probed in a fresh process, see testing.swig_probe."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.board_path, _ = testing.boost_fixture(t.name)
        for i in range(20):
            testing.add_track(self.board_path, "GND", [(2 + 2 * i, 46), (3 + 2 * i, 46)], 0.3)
        testing.add_zone(self.board_path, "GND", "B.Cu", (1, 1, 49, 49))
        self.scripts = Path(strip.__file__).parent

    def test_old_remove_pattern_corrupts_swig_types(self):
        n, bad, again = testing.swig_probe(self.board_path, "for t in list(board.Tracks()):\n    board.Remove(t)\n")
        if bad == 0 and again == "BOARD":
            self.skipTest("this KiCad build no longer shows the BOARD.Remove hazard")
        self.assertTrue(bad != 0 or again != "BOARD")

    def test_strip_copper_keeps_swig_types(self):
        body = "import strip\ncounts = strip.strip_copper(board)\nassert counts['tracks'] == 20, counts\n" \
               "assert not list(board.Tracks()) and not list(board.Zones())\n"
        self.assertEqual(testing.swig_probe(self.board_path, body, [self.scripts]),
                         (len(testing._BOOST), 0, "BOARD"))


if __name__ == "__main__":
    unittest.main()


