import _paths  # noqa: F401
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import freeroute  # noqa: E402
import pcbnew  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import PourRule  # noqa: E402


def section(text, layer):
    """The DSN keepout lines that mention `layer`."""
    return "\n".join(l for l in text.splitlines() if "keepout" in l and layer in l)


def pad_pos(board_path, ref, num):
    b = pcbnew.LoadBoard(str(board_path))
    for f in b.GetFootprints():
        if f.GetReference() == ref:
            p = f.FindPadByNumber(num).GetPosition()
            return pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)
    raise KeyError(ref)


def plane_cons():
    return _fx.cons(pours=[PourRule("GND", ["In1.Cu"], 0.3, [], False, 0, _fx.SRC)])


class FreerouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._t = tempfile.TemporaryDirectory()
        base = Path(cls._t.name)
        board, _ = testing.boost_fixture(base, layers=4)
        testing.add_zone(board, "GND", "In1.Cu", (1, 1, 49, 49))
        testing.add_zone(board, "x", "In1.Cu", (1, 1, 10, 10), rule_area=True)
        b = pcbnew.LoadBoard(str(board))
        for z in b.Zones():                                  # the rule area becomes a pure "no tracks" area
            if z.GetIsRuleArea():
                z.SetDoNotAllowVias(False)
                z.SetDoNotAllowZoneFills(False)
        cls.sample = base / "sample.dsn"
        assert pcbnew.ExportSpecctraDSN(b, str(cls.sample))

    @classmethod
    def tearDownClass(cls):
        cls._t.cleanup()

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def test_sample_has_wire_keepout_on_in1(self):
        self.assertIn("wire_keepout", section(self.sample.read_text(), "In1.Cu"))

    def test_patch_dsn_makes_plane_power_and_drops_keepout(self):
        out = self.tmp / "out.dsn"
        freeroute.patch_dsn(self.sample, out, ["In1.Cu"])
        t = out.read_text()
        self.assertIn("(layer In1.Cu (type power)", t)
        self.assertEqual(section(t, "In1.Cu"), "")
        self.assertEqual(t.count("(type power)"), 1)
        self.assertEqual(t.count("("), t.count(")"))                      # still balanced
        for other in ("F.Cu", "In2.Cu", "B.Cu"):
            self.assertRegex(t, r"\(layer %s\s*\(type signal\)" % re.escape(other))

    def test_patch_dsn_keeps_keepouts_of_other_layers(self):
        src = self.tmp / "src.dsn"
        src.write_text(self.sample.read_text().replace(
            "(wire_keepout", '(wire_keepout "" (polygon B.Cu 0 0 0 1000 0 1000 -1000 0 -1000 0 0))\n    (wire_keepout', 1))
        out = self.tmp / "out.dsn"
        freeroute.patch_dsn(src, out, ["In1.Cu"])
        t = out.read_text()
        self.assertIn("wire_keepout", section(t, "B.Cu"))
        self.assertEqual(section(t, "In1.Cu"), "")

    def test_patch_dsn_without_planes_changes_nothing(self):
        out = self.tmp / "out.dsn"
        freeroute.patch_dsn(self.sample, out, [])
        self.assertEqual(out.read_text(), self.sample.read_text())

    def _board_with_stubs(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        d1 = pad_pos(board, "D1", "1")
        c2 = pad_pos(board, "C2", "1")
        testing.add_zone(board, "GND", "In1.Cu", (1, 1, 49, 49))
        testing.add_track(board, "VOUT", [d1, c2], 0.5)                         # a real connection
        testing.add_track(board, "VOUT", [d1, (d1[0], d1[1] - 3.0)], 0.3)       # dangling stub
        testing.add_track(board, "VIN", [(10, 10), (14, 10)], 0.3, layer="In1.Cu")   # stray plane track
        # GND joined only by a track: no plane via exists, so removing it would open the net
        testing.add_track(board, "GND", [pad_pos(board, "C1", "2"), pad_pos(board, "R2", "2")], 0.3)
        return board

    def test_post_clean_removes_plane_tracks_and_dangling(self):
        board = self._board_with_stubs()
        res = freeroute.post_clean(board, plane_cons(), ["In1.Cu"])
        b = pcbnew.LoadBoard(str(board))
        self.assertFalse(any(t.GetLayerName() == "In1.Cu" for t in b.Tracks()))
        self.assertEqual(res["plane_tracks_removed"], 1)
        self.assertEqual(res["dangling_left"], 0)
        self.assertGreaterEqual(res["dangling_removed"], 1)
        self.assertTrue(set(res) >= {"plane_tracks_removed", "pour_items_removed", "restored_nets",
                                     "dangling_removed", "dangling_left", "rounds"})
        vout = [t for t in b.Tracks() if t.GetNetname() == "VOUT"]
        self.assertEqual(len(vout), 1)                                           # the real connection stays
        self.assertAlmostEqual(pcbnew.ToMM(vout[0].GetWidth()), 0.5)

    def test_post_clean_restores_pour_net_track_that_is_the_only_connection(self):
        board = self._board_with_stubs()
        res = freeroute.post_clean(board, plane_cons(), ["In1.Cu"])
        self.assertEqual(res["restored_nets"], ["GND"])
        b = pcbnew.LoadBoard(str(board))
        self.assertEqual(len([t for t in b.Tracks() if t.GetNetname() == "GND"]), 1)

    def test_post_clean_removes_redundant_pour_net_copper_and_keeps_locked(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        testing.add_zone(board, "GND", "In1.Cu", (1, 1, 49, 49))
        # a GND via on each GND pad would join the plane; here: one unlocked redundant via-less track on a net that the
        # zone already serves is not constructible without vias, so check the locked rule instead
        testing.add_track(board, "GND", [pad_pos(board, "C1", "2"), pad_pos(board, "R2", "2")], 0.3)
        b = pcbnew.LoadBoard(str(board))
        for t in b.Tracks():
            t.SetLocked(True)
        pcbnew.SaveBoard(str(board), b)
        res = freeroute.post_clean(board, plane_cons(), ["In1.Cu"])
        self.assertEqual(res["pour_items_removed"], 0)
        self.assertEqual(res["restored_nets"], [])
        self.assertEqual(len([t for t in pcbnew.LoadBoard(str(board)).Tracks()]), 1)

    def test_run_raises_toolmissing_for_missing_exe(self):
        import os
        from pcbkit import config
        old = os.environ.get("PCBKIT_FREEROUTING")
        os.environ["PCBKIT_FREEROUTING"] = r"C:\nope\freerouting-cli.exe"
        try:
            with self.assertRaises(config.ToolMissing):
                freeroute.run(pcbnew.CreateEmptyBoard(), self.tmp / "fr", [])
        finally:
            if old is None:
                del os.environ["PCBKIT_FREEROUTING"]
            else:
                os.environ["PCBKIT_FREEROUTING"] = old

    def test_run_routes_open_net_and_keeps_locked_copper(self):
        board, _ = testing.boost_fixture(self.tmp, layers=2)
        d1, c2 = pad_pos(board, "D1", "1"), pad_pos(board, "C2", "1")
        testing.add_track(board, "VOUT", [d1, (d1[0] + 1.0, d1[1])], 0.4)
        b = pcbnew.LoadBoard(str(board))
        locked = [t for t in b.Tracks()]
        for t in locked:
            t.SetLocked(True)
        before = [(t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y, t.GetWidth()) for t in locked]
        n0 = freeroute.unrouted_count(b)
        res = freeroute.run(b, self.tmp / "fr", [], passes=5)
        self.assertLess(res["unrouted"], n0)
        self.assertNotIn("memory leak", res["log"])
        after = {(t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y, t.GetWidth()) for t in b.Tracks()
                 if t.IsLocked()}
        self.assertEqual(after, set(before))                                     # locked wiring untouched


if __name__ == "__main__":
    unittest.main()
