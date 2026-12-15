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


def add_via(board, net, pos, locked=False):
    def go(b):
        v = pcbnew.PCB_VIA(b)
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetPosition(pcbnew.VECTOR2I(int(round(pcbnew.FromMM(pos[0]))), int(round(pcbnew.FromMM(pos[1])))))
        v.SetWidth(pcbnew.FromMM(0.6))
        v.SetDrill(pcbnew.FromMM(0.3))
        v.SetNet(b.FindNet(net))
        v.SetLocked(locked)
        b.Add(v)
    testing._edit(board, go)


def open_links(board_path):
    """Ratsnest links left with the zones filled."""
    b = pcbnew.LoadBoard(str(board_path))
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    return freeroute.unrouted_count(b)


def plane_cons():    return _fx.cons(pours=[PourRule("GND", ["In1.Cu"], 0.3, [], False, 0, _fx.SRC)])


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

    def test_patch_dsn_restricts_nets_to_their_layers(self):           # final review I2
        out = self.tmp / "out.dsn"
        freeroute.patch_dsn(self.sample, out, [], {"VIN": ["F.Cu", "B.Cu"], "VOUT": ["F.Cu", "B.Cu"],
                                                   "SW": ["F.Cu"]})
        t = out.read_text()
        self.assertEqual(t.count("("), t.count(")"))
        classes = {m.group(1): m.group(2).split() for m in re.finditer(r"\(class (\S+) ([^(]*)", t)}
        self.assertEqual(set(classes), {"kicad_default", "kicad_default_L1", "kicad_default_L2"})
        self.assertNotIn("VIN", classes["kicad_default"])
        self.assertIn("FB", classes["kicad_default"])
        by_nets = {tuple(sorted(v)): k for k, v in classes.items()}
        self.assertIn(("VIN", "VOUT"), by_nets)
        self.assertIn(("SW",), by_nets)
        for name, layers in ((by_nets[("VIN", "VOUT")], "F.Cu B.Cu"), (by_nets[("SW",)], "F.Cu")):
            body = t[t.index("(class %s " % name):]
            body = body[:freeroute._close_of(body, 0) + 1]
            self.assertIn("(circuit (use_layer %s)" % layers, body)
            self.assertIn('(use_via "Via[0-3]_600:300_um")', body)
            self.assertIn("(width 200)", body)

    def test_patch_dsn_keeps_quoted_net_names(self):
        src = self.tmp / "q.dsn"
        src.write_text('(pcb x (network (class "my class" "/a/B+" "Net-(C1-Pad2)" C\n (circuit (use_via v)) '
                       '(rule (width 200)))))', encoding="utf-8")
        out = self.tmp / "q-out.dsn"
        freeroute.patch_dsn(src, out, [], {"/a/B+": ["B.Cu"]})
        t = out.read_text()
        self.assertRegex(t, r'\(class "my class" "Net-\(C1-Pad2\)" C\s+\(circuit \(use_via v\)\)')
        self.assertRegex(t, r'\(class "my class_L1" "/a/B\+"\s+\(circuit \(use_layer B\.Cu\) \(use_via v\)\)')
        self.assertEqual(t.count("("), t.count(")"))

    def test_run_obeys_net_layer_restrictions(self):                  # final review I2, Freerouting reads use_layer
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        b = pcbnew.LoadBoard(str(board))
        # unrestricted, Freerouting puts VOUT on In2 and SW on In1 here; restricted, both stay on the outer layers
        allowed = {"VOUT": ["F.Cu", "B.Cu"], "SW": ["F.Cu", "B.Cu"]}
        res = freeroute.run(b, self.tmp / "fr", [], passes=5, net_layers=allowed)
        self.assertIn("(use_layer F.Cu B.Cu)", (self.tmp / "fr" / "in.dsn").read_text())
        self.assertEqual(res["unrouted"], 0, res["log"][-400:])
        for t in b.Tracks():
            if t.GetClass() == "PCB_TRACK" and t.GetNetname() in allowed:
                self.assertIn(t.GetLayerName(), allowed[t.GetNetname()], t.GetNetname())
        self.assertTrue(any(t.GetNetname() == "VOUT" for t in b.Tracks()))

    def test_post_clean_keeps_tracks_on_a_filled_signal_layer(self):  # final review I2
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        testing.add_zone(board, "GND", "In2.Cu", (1, 1, 49, 49))
        a, b_ = pad_pos(board, "C1", "1"), pad_pos(board, "C3", "1")
        testing.add_track(board, "VIN", [a, b_], 0.3, layer="In2.Cu")       # joined to both pads by vias
        add_via(board, "VIN", a)
        add_via(board, "VIN", b_)
        import rc_common
        import route
        c = _fx.cons(pours=[PourRule("GND", ["In2.Cu"], 0.3, [], False, 0, _fx.SRC)])
        planes = route.plane_layers(c, rc_common.Ctx(str(board)))
        self.assertEqual(planes, [])                                     # a GND fill does not make In2 a plane
        res = freeroute.post_clean(board, c, planes)
        self.assertEqual(res["plane_tracks_removed"], 0)
        self.assertTrue(any(t.GetLayerName() == "In2.Cu" and t.GetNetname() == "VIN"
                            for t in pcbnew.LoadBoard(str(board)).Tracks()))

    def test_timeout_kills_the_process_tree(self):                    # final review minor
        import os
        import subprocess
        board, _ = testing.boost_fixture(self.tmp)
        calls = []

        class Hung:
            pid = 4242
            returncode = None

            def __init__(self, *a, **k):
                self.n = 0

            def communicate(self, timeout=None):
                self.n += 1
                if self.n == 1:
                    raise subprocess.TimeoutExpired("freerouting", timeout)
                return ("Auto-routing pass #21 was completed in 22.76 seconds (19 unrouted)\n"
                        "Routing fallback: stopped at stagnation with 18 unrouted\n"), ""

            def kill(self):
                calls.append("kill")

        real_popen, real_run = freeroute.subprocess.Popen, freeroute.subprocess.run
        old = os.environ.get("PCBKIT_FREEROUTING")
        os.environ["PCBKIT_FREEROUTING"] = sys.executable                  # any existing file passes the lookup
        freeroute.subprocess.Popen = Hung
        freeroute.subprocess.run = lambda cmd, **k: calls.append(cmd)
        try:
            with self.assertRaisesRegex(RuntimeError, "timed out after 3 s") as cm:
                freeroute.run(pcbnew.LoadBoard(str(board)), self.tmp / "fr", [], timeout=3)
        finally:
            freeroute.subprocess.Popen, freeroute.subprocess.run = real_popen, real_run
            if old is None:
                del os.environ["PCBKIT_FREEROUTING"]
            else:
                os.environ["PCBKIT_FREEROUTING"] = old
        self.assertIn(["taskkill", "/T", "/F", "/PID", "4242"], calls)
        # what Freerouting printed before the kill is kept (ruling R24: per-pass numbers instead of a bare timeout)
        log = (self.tmp / "fr" / "freerouting.log").read_text(encoding="utf-8")
        self.assertIn("pass #21", log)
        self.assertIn("stagnation with 18 unrouted", str(cm.exception))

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

    def _gnd_board(self):
        """4-layer boost with a filled GND plane on In1; a locked GND via in C1.2 joins that pad to the plane. Returns the
        board plus the position of the pad."""
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        testing.add_zone(board, "GND", "In1.Cu", (1, 1, 49, 49))
        pos = pad_pos(board, "C1", "2")
        add_via(board, "GND", pos, locked=True)
        return board, pos

    def test_post_clean_removes_pour_net_copper_the_zone_makes_redundant(self):
        board, pos = self._gnd_board()
        add_via(board, "GND", (pos[0] + 0.6, pos[1]))                               # a second, unlocked via in the same pad
        testing.add_track(board, "GND", [pos, (pos[0], pos[1] + 2.0)], 0.3)         # and an unlocked stub
        before = open_links(board)
        res = freeroute.post_clean(board, plane_cons(), ["In1.Cu"])
        self.assertEqual(res["pour_items_removed"], 2)
        self.assertEqual(res["restored_nets"], [])
        b = pcbnew.LoadBoard(str(board))
        gnd = [t for t in b.Tracks() if t.GetNetname() == "GND"]
        self.assertEqual(len(gnd), 1)                                                # only the locked via is left
        self.assertTrue(gnd[0].IsLocked() and gnd[0].GetClass() == "PCB_VIA")
        self.assertEqual(open_links(board), before)                                  # nothing became unconnected

    def test_post_clean_keeps_locked_pour_net_copper(self):
        board, _ = self._gnd_board()
        res = freeroute.post_clean(board, plane_cons(), ["In1.Cu"])
        self.assertEqual(res["pour_items_removed"], 0)
        self.assertEqual(res["restored_nets"], [])
        self.assertEqual(len([t for t in pcbnew.LoadBoard(str(board)).Tracks()]), 1)

    # BOARD.Remove + garbage collection corrupts pcbnew's SWIG types process-wide (testing.swig_probe); post_clean
    # removes stray plane tracks, dangling stubs and pour-net copper, and puts pour-net copper back when needed
    POST_CLEAN = ("import freeroute\nfrom pcbkit.constraints import Constraints, PourRule, Source\n"
                  "c = Constraints(board='proj', pours=[PourRule('GND', ['In1.Cu'], 0.3, [], False, 0, "
                  "Source('user', 'test'))])\nres = freeroute.post_clean(board_path, c, ['In1.Cu'])\n")
    PATHS = [_paths._SKILLS / "pcb-route" / "scripts", _paths._SKILLS / "layout-gate" / "scripts",
             _paths._SKILLS / "kicad-route-cleanup" / "scripts", _paths._SKILLS / "_pcbkit"]

    def test_post_clean_removals_and_restore_keep_swig_types(self):
        board = self._board_with_stubs()
        body = self.POST_CLEAN + "assert res['plane_tracks_removed'] == 1 and res['dangling_removed'] >= 1 and " \
                                 "res['restored_nets'] == ['GND'], res\n"
        self.assertEqual(testing.swig_probe(board, body, self.PATHS), (len(testing._BOOST), 0, "BOARD"))

    def test_post_clean_pour_net_removal_keeps_swig_types(self):
        board, pos = self._gnd_board()
        add_via(board, "GND", (pos[0] + 0.6, pos[1]))
        testing.add_track(board, "GND", [pos, (pos[0], pos[1] + 2.0)], 0.3)
        body = self.POST_CLEAN + "assert res['pour_items_removed'] == 2 and res['restored_nets'] == [], res\n"
        self.assertEqual(testing.swig_probe(board, body, self.PATHS), (len(testing._BOOST), 0, "BOARD"))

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
