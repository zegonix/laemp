import _paths  # noqa: F401
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import gate  # noqa: E402
import geom  # noqa: E402
import place  # noqa: E402
from pcbkit import config, constraints as cons, safewrite, testing  # noqa: E402
from pcbkit.constraints import Block, KeepApart, KeepNear, Loop, NetRule, Source  # noqa: E402

SRC = Source("heuristic", "test")
U1_PARTS = ["U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2"]


def boost_constraints(**kw):
    c = cons.Constraints(
        board="proj.kicad_pcb", flow=["J1", "U1", "U2"],
        blocks=[Block("J1", "connector", "J1", ["J1"], None, SRC),
                Block("U1", "boost", "U1", list(U1_PARTS), None, SRC),
                Block("U2", "mcu", "U2", ["U2"], kw.get("u2_side"), SRC)],
        loops=[Loop("U1.boost", "U1", [("U1", "1"), ("D1", "2"), ("D1", "1"), ("C2", "1"), ("C2", "2"), ("U1", "2")],
                    kw.get("max_area", 30), "SW", kw.get("max_sw", 5), SRC)],
        nets=[NetRule("VIN", None, 0.5, None, False, SRC), NetRule("VOUT", 0.3, 0.5, None, False, SRC)],
        keep_near=[KeepNear("C3", "U1", "5", 2.0, SRC)],
        keep_apart=[KeepApart("U1", "U2", 5.0, SRC)], fixed=["J1"])
    return c


def pose_of(path, ref):
    f = next(x for x in pn.LoadBoard(str(path)).GetFootprints() if x.GetReference() == ref)
    return (f.GetPosition().x, f.GetPosition().y, f.GetOrientationDegrees(), f.IsLocked(), f.IsFlipped())


def run_place(board, cfile, work, *extra):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = place.main([str(board), "--constraints", str(cfile), "--work", str(work)] + list(extra))
    return rc, out.getvalue() + err.getvalue()


class PlaceCliTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.board, _ = testing.boost_fixture(self.tmp / "src")          # J1 is locked in the fixture
        self.work = self.tmp / "work"
        self.cfile = self.tmp / "c.yaml"
        cons.save_constraints(boost_constraints(), self.cfile)

    def unlock_j1(self):
        def go(b):
            for f in b.GetFootprints():
                f.SetLocked(False)
        testing._edit(self.board, go)

    def test_cli_refuses_without_locks(self):
        self.unlock_j1()
        before = safewrite.file_hash(self.board)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 3)
        self.assertIn("J1", out)
        self.assertFalse((self.work / "placement.md").exists())
        self.assertEqual(safewrite.file_hash(self.board), before)

    def test_cli_lock_option_locks_on_the_copy(self):
        self.unlock_j1()
        before = safewrite.file_hash(self.board)
        rc, out = run_place(self.board, self.cfile, self.work, "--lock", "J1")
        self.assertEqual(rc, 0, out)
        self.assertTrue(pose_of(self.work / "proj" / "proj.kicad_pcb", "J1")[3])
        self.assertEqual(safewrite.file_hash(self.board), before)           # project board never written

    def test_cli_end_to_end_boost(self):
        before = safewrite.file_hash(self.board)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 0, out)
        for f in ("placement.md", "top.png", "bottom.png"):
            self.assertTrue((self.work / f).exists(), f)
            if f.endswith(".png"):
                self.assertTrue((self.work / f).read_bytes().startswith(b"\x89PNG"), f)
        self.assertGreater((self.work / "top.png").stat().st_size, 3000)      # parts drawn (bottom side is empty here)
        placed = self.work / "proj" / "proj.kicad_pcb"
        self.assertEqual(pose_of(placed, "J1"), pose_of(self.board, "J1"))
        self.assertEqual(safewrite.file_hash(self.board), before)
        md = (self.work / "placement.md").read_text(encoding="utf-8")
        for heading in ("## Placement gate", "## Switching loops", "## Keep-near", "## Keep-apart", "## Connection length"):
            self.assertIn(heading, md)
        self.assertIn("U1.boost", md)
        self.assertIn("| loops | ", md)
        self.assertIn("1 locked", md)
        # every part moved off its fixture position except the locked connector; none overlap (gate courtyards ok)
        results = gate.run_gate(placed, boost_constraints(), [], "placement")
        self.assertTrue(all(r.passed for r in results), [(r.name, r.passed) for r in results])

    def test_cli_deterministic_for_seed(self):
        run_place(self.board, self.cfile, self.tmp / "w1", "--seed", "5")
        run_place(self.board, self.cfile, self.tmp / "w2", "--seed", "5")
        a, b = (pn.LoadBoard(str(self.tmp / w / "proj" / "proj.kicad_pcb")) for w in ("w1", "w2"))
        pa = {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, f.GetOrientationDegrees()) for f in a.GetFootprints()}
        pb = {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, f.GetOrientationDegrees()) for f in b.GetFootprints()}
        self.assertEqual(pa, pb)

    def test_cli_gate_failure_exits_1_with_outputs(self):
        cons.save_constraints(boost_constraints(max_area=0.001), self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 1, out)
        self.assertIn("loops", out)
        for f in ("placement.md", "top.png", "bottom.png"):
            self.assertTrue((self.work / f).exists(), f)
        self.assertIn("| loops |", (self.work / "placement.md").read_text(encoding="utf-8"))

    def test_cli_stale_constraints_exit_2(self):
        c = boost_constraints()
        c.fixed = ["U99"]
        cons.save_constraints(c, self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 2)
        self.assertIn("U99", out)

    def test_cli_block_side_flips_the_block(self):
        cons.save_constraints(boost_constraints(u2_side="B"), self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 0, out)
        self.assertTrue(pose_of(self.work / "proj" / "proj.kicad_pcb", "U2")[4])

    def test_cli_no_fit_exits_4_naming_block(self):                       # Review Focus 4
        board = testing.make_board(self.tmp / "tiny", (12.0, 12.0))
        testing.add_fp(board, "J1", "Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical", (6, 6),
                       locked=True)
        for ref in ("U2", "U3"):
            testing.add_fp(board, ref, "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm", (3, 3))
        c = cons.Constraints(board="proj.kicad_pcb", flow=["A", "B"],
                             blocks=[Block("A", "x", "U2", ["U2"], None, SRC), Block("B", "x", "U3", ["U3"], None, SRC)])
        cf = self.tmp / "tiny.yaml"
        cons.save_constraints(c, cf)
        rc, out = run_place(board, cf, self.tmp / "tiny-work")
        self.assertEqual(rc, 4, out)
        self.assertRegex(out, r"block [AB] does not fit")
        self.assertNotIn("cannot be placed", out)
        self.assertFalse((self.tmp / "tiny-work" / "placement.md").exists())

    def test_cli_unmet_keep_near_exits_1_with_outputs(self):             # final review I8
        c = boost_constraints()
        c.keep_near = [KeepNear("C3", "U1", "5", 0.1, SRC)]                # impossible: tighter than any courtyard
        cons.save_constraints(c, self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 1, out)
        self.assertNotIn("cannot be placed", out)
        self.assertIn("keep-near unmet: C3 -> U1.5", out)
        for f in ("placement.md", "top.png", "bottom.png"):
            self.assertTrue((self.work / f).exists(), f)
        md = (self.work / "placement.md").read_text(encoding="utf-8")
        self.assertRegex(md, "keep-near unmet: C3 → U1\\.5 [0-9.]+ mm > 0\\.1 mm")
        self.assertRegex(md, r"\| proximity \| .* \| NO \|")

    def test_cli_long_switching_node_exits_1_with_outputs(self):         # ruling R25
        cons.save_constraints(boost_constraints(max_sw=1.0), self.cfile)  # tighter than U1.1 -> D1.2 -> L1.2 can be
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"switching node over limit: U1\.boost \(SW\) [0-9.]+ mm > 1 mm")
        md = (self.work / "placement.md").read_text(encoding="utf-8")
        self.assertIn("## Switching node over its limit", md)
        self.assertRegex(md, r"- switching node over limit: U1\.boost \(SW\) [0-9.]+ mm > 1 mm")
        self.assertRegex(md, r"\| loops \| .* \| NO \|")                   # the gate measures it at placement too
        self.assertRegex(md, r"\| U1\.boost \| U1 \| [0-9.]+ \| 30 \| [0-9.]+ \| 1 \| NO \|")

    def test_cli_keep_apart_between_blocks_is_a_hard_limit(self):        # ruling R26
        import inter
        c = boost_constraints()
        c.keep_apart = [KeepApart("L1", "U2", 6.0, SRC), KeepApart("net:SW", "U2", 7.0, SRC)]
        cons.save_constraints(c, self.cfile)
        old = inter.APART_WEIGHT
        inter.APART_WEIGHT = 0.0                                          # the cost alone would let the pull win
        try:
            rc, out = run_place(self.board, self.cfile, self.work)
        finally:
            inter.APART_WEIGHT = old
        self.assertIn(rc, (0, 1), out)
        results = gate.run_gate(self.work / "proj" / "proj.kicad_pcb", c, [], "placement")
        prox = next(r for r in results if r.name == "proximity")
        self.assertEqual([o for o in prox.offenders if "~" in o.what], [])

    def test_cli_keep_apart_that_cannot_be_met_exits_4_naming_the_pair(self):   # ruling R26
        c = boost_constraints()
        c.keep_apart = [KeepApart("U2", "J1", 60.0, SRC)]                  # J1 is locked; the board is 50 mm wide
        cons.save_constraints(c, self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 4, out)
        self.assertIn("block U2 has no legal place on the board: keep-apart U2 ~ J1 (min 60 mm) cannot be met", out)

    def test_cli_no_room_in_pinned_block_exits_4(self):
        board = testing.make_board(self.tmp / "corner", (6.0, 6.0))       # no room for L1 beside the locked U1
        testing.add_fp(board, "U1", "Package_TO_SOT_SMD", "SOT-23-6", (3, 3), nets={"1": "SW", "2": "GND"},
                       locked=True)
        testing.add_fp(board, "L1", "Inductor_SMD", "L_1210_3225Metric", (3, 3), nets={"2": "SW"})
        c = cons.Constraints(board="proj.kicad_pcb", flow=["U1"],
                             blocks=[Block("U1", "boost", "U1", ["U1", "L1"], None, SRC)])
        cf = self.tmp / "corner.yaml"
        cons.save_constraints(c, cf)
        rc, out = run_place(board, cf, self.tmp / "corner-work")
        self.assertEqual(rc, 4, out)
        self.assertIn("block U1 cannot be placed: no room for L1", out)

    def test_cli_records_source_hash(self):                               # final review I5
        before = safewrite.file_hash(self.board)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 0, out)
        src = json.loads((self.work / "source.json").read_text(encoding="utf-8"))
        self.assertEqual(src, {"board": str(Path(self.board).resolve()), "sha256": before})
        self.assertIn(before, (self.work / "placement.md").read_text(encoding="utf-8"))

    def test_cli_bottom_block_goes_under_a_top_part(self):               # final review I6
        board = testing.make_board(self.tmp / "sides", (16.0, 16.0))
        testing.add_fp(board, "U9", "Package_QFP", "LQFP-64_10x10mm_P0.5mm", (8, 8), locked=True)   # top side
        testing.add_fp(board, "U2", "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm", (3, 3), side="B",
                       nets={"1": "A", "2": "B"})
        testing.add_fp(board, "R1", "Resistor_SMD", "R_0603_1608Metric", (13, 13), side="B", nets={"1": "A"})
        c = cons.Constraints(board="proj.kicad_pcb", flow=["U2"],
                             blocks=[Block("U2", "ic", "U2", ["U2", "R1"], "B", SRC)])
        cf = self.tmp / "sides.yaml"
        cons.save_constraints(c, cf)
        rc, out = run_place(board, cf, self.tmp / "sides-work")
        self.assertEqual(rc, 0, out)
        b = pn.LoadBoard(str(self.tmp / "sides-work" / "proj" / "proj.kicad_pcb"))
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        self.assertTrue(fps["U2"].IsFlipped() and fps["R1"].IsFlipped())
        self.assertTrue(geom.overlaps(geom.courtyard_rect(fps["U2"]), geom.courtyard_rect(fps["U9"])))

    def test_cli_keepout_rule_area_is_an_obstacle(self):                 # final review minor (spec 2.1)
        # run 1 finds where the U1 block lands; the keepout then covers that spot
        rc0, out0 = run_place(self.board, self.cfile, self.tmp / "probe")
        self.assertEqual(rc0, 0, out0)
        probe = {f.GetReference(): f for f in pn.LoadBoard(str(self.tmp / "probe" / "proj" / "proj.kicad_pcb"))
                 .GetFootprints()}
        spot = geom.courtyard_rect(probe["U1"])
        for r in ("L1", "D1", "C2"):
            spot = spot.union(geom.courtyard_rect(probe[r]))
        rect = (spot.x0, spot.y0, spot.x1, spot.y1)

        def go(b):
            z = pn.ZONE(b)
            ls = pn.LSET()
            ls.AddLayer(pn.F_Cu)
            ls.AddLayer(pn.B_Cu)
            z.SetLayerSet(ls)
            ol = pn.SHAPE_LINE_CHAIN()
            for x, y in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
                ol.Append(testing._vec(x, y))
            ol.SetClosed(True)
            z.Outline().AddOutline(ol)
            z.SetIsRuleArea(True)
            z.SetDoNotAllowFootprints(True)
            b.Add(z)
        testing._edit(self.board, go)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertIn(rc, (0, 1), out)
        b = pn.LoadBoard(str(self.work / "proj" / "proj.kicad_pcb"))
        keep = geom.Rect(*rect)
        for f in b.GetFootprints():
            self.assertFalse(geom.overlaps(geom.courtyard_rect(f), keep), f.GetReference())

    def test_cli_rule_area_of_a_locked_footprint_is_an_obstacle(self):    # laemp: parts inside the Pico's RF keepout
        # same spot as above, but the no-tracks area belongs to the locked J1 footprint (like a module's RF keepout),
        # which BOARD.Zones() does not list
        rc0, out0 = run_place(self.board, self.cfile, self.tmp / "probe")
        self.assertEqual(rc0, 0, out0)
        probe = {f.GetReference(): f for f in pn.LoadBoard(str(self.tmp / "probe" / "proj" / "proj.kicad_pcb"))
                 .GetFootprints()}
        spot = geom.courtyard_rect(probe["U1"])
        for r in ("L1", "D1", "C2"):
            spot = spot.union(geom.courtyard_rect(probe[r]))
        rect = (spot.x0, spot.y0, spot.x1, spot.y1)

        def go(b):
            j1 = next(f for f in b.GetFootprints() if f.GetReference() == "J1")
            z = pn.ZONE(j1)
            ls = pn.LSET()
            ls.AddLayer(pn.F_Cu)
            ls.AddLayer(pn.B_Cu)
            z.SetLayerSet(ls)
            ol = pn.SHAPE_LINE_CHAIN()
            for x, y in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
                ol.Append(testing._vec(x, y))
            ol.SetClosed(True)
            z.Outline().AddOutline(ol)
            z.SetIsRuleArea(True)
            z.SetDoNotAllowTracks(True)                    # tracks only: the module's own pads may sit inside
            j1.Add(z)
        testing._edit(self.board, go)
        self.assertEqual(sum(1 for f in pn.LoadBoard(str(self.board)).GetFootprints() for _ in f.Zones()), 1)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertIn(rc, (0, 1), out)
        b = pn.LoadBoard(str(self.work / "proj" / "proj.kicad_pcb"))
        keep = geom.Rect(*rect)
        for f in b.GetFootprints():
            if f.GetReference() != "J1":
                self.assertFalse(geom.overlaps(geom.courtyard_rect(f), keep), f.GetReference())

    def test_cli_part_in_two_blocks_exits_2(self):
        c = boost_constraints()
        c.blocks[2].members = ["U2", "C3"]
        cons.save_constraints(c, self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 2)
        self.assertIn("C3", out)
        self.assertIn("two blocks", out)

    def test_cli_unassigned_part_is_an_obstacle(self):
        # run 1 without R3 finds where the U1 block lands; R3 then sits exactly on U1's placed courtyard (binding spot)
        rc0, out0 = run_place(self.board, self.cfile, self.tmp / "probe")
        self.assertEqual(rc0, 0, out0)
        probe = pn.LoadBoard(str(self.tmp / "probe" / "proj" / "proj.kicad_pcb"))
        u1 = next(f for f in probe.GetFootprints() if f.GetReference() == "U1")
        spot = (pn.ToMM(u1.GetPosition().x), pn.ToMM(u1.GetPosition().y))
        testing.add_fp(self.board, "R3", "Resistor_SMD", "R_0603_1608Metric", spot, nets={"1": "SIG_A", "2": "GND"})
        r3_probe = geom.courtyard_rect(next(f for f in pn.LoadBoard(str(self.board)).GetFootprints()
                                            if f.GetReference() == "R3"))
        self.assertTrue(geom.overlaps(r3_probe, geom.courtyard_rect(u1)))   # without obstacle handling this would overlap
        before = pose_of(self.board, "R3")
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 0, out)
        placed = self.work / "proj" / "proj.kicad_pcb"
        self.assertEqual(pose_of(placed, "R3"), before)                    # stays where it was
        b = pn.LoadBoard(str(placed))
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        r3 = geom.courtyard_rect(fps["R3"])
        for ref, fp in fps.items():
            if ref != "R3":
                self.assertFalse(geom.overlaps(geom.courtyard_rect(fp), r3), ref)
        self.assertIn("1 not in any block", (self.work / "placement.md").read_text(encoding="utf-8"))

    def test_cli_locked_anchor_and_locked_member(self):                   # rulings R10 / R11 end to end
        def go(b):
            for f in b.GetFootprints():
                if f.GetReference() in ("U1", "C1"):
                    f.SetLocked(True)
        testing._edit(self.board, go)
        c = boost_constraints()
        c.keep_near.append(KeepNear("L1", "C1", "1", 40.0, SRC))          # target is a locked member: enforced
        c.keep_near.append(KeepNear("R2", "U2", "8", 60.0, SRC))          # cross-block, unlocked target: gate only
        cons.save_constraints(c, self.cfile)
        rc, out = run_place(self.board, self.cfile, self.work)
        self.assertEqual(rc, 0, out)
        placed = self.work / "proj" / "proj.kicad_pcb"
        for ref in ("U1", "C1", "J1"):
            self.assertEqual(pose_of(placed, ref), pose_of(self.board, ref), ref)
        b = pn.LoadBoard(str(placed))
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        u1 = fps["U1"].GetPosition()
        for ref in ("L1", "D1", "C2", "C3", "R1", "R2"):                 # free members around the real U1 pose
            d = pn.ToMM((fps[ref].GetPosition() - u1).EuclideanNorm())
            self.assertLess(d, 20.0, ref)
        d3 = min(pn.ToMM((p.GetPosition() - fps["U1"].FindPadByNumber("5").GetPosition()).EuclideanNorm())
                 for p in fps["C3"].Pads() if p.GetNetname() == "VIN")
        self.assertLessEqual(d3, 2.0)
        import gatectx
        from checks import loops as gate_loops
        area = abs(testing.shoelace(gate_loops.loop_polygon(gatectx.GateCtx(placed), boost_constraints().loops[0],
                                                            routed=False)))
        self.assertLessEqual(area, 30)
        rects = {r: geom.courtyard_rect(f) for r, f in fps.items()}
        refs = sorted(rects)
        for i, ra in enumerate(refs):
            for rb in refs[:i]:
                self.assertFalse(geom.overlaps(rects[ra], rects[rb]), (ra, rb))
        md = (self.work / "placement.md").read_text(encoding="utf-8")
        self.assertIn("3 locked", md)
        self.assertRegex(md, r"\| R2 \| U2\.8 \|.*cross-block, checked by gate")
        self.assertNotRegex(md, r"\| L1 \| C1\.1 \|.*checked by gate")
        self.assertNotRegex(md, r"\| C3 \| U1\.5 \|.*checked by gate")

    def run_script(self, *args):
        return subprocess.run([str(config.kicad_python()), "-I", "-W", "ignore", str(Path(place.__file__))] + list(args),
                              capture_output=True, text=True)

    def test_script_usage_error_keeps_message(self):
        proc = self.run_script(str(self.board), "--work", str(self.tmp / "u"))        # --constraints missing
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)
        self.assertIn("--constraints", proc.stderr)
        self.assertNotRegex(proc.stdout + proc.stderr, r"memory leak|image handler")

    def test_script_error_text_reaches_stderr(self):
        proc = self.run_script(str(self.tmp / "nope.kicad_pcb"), "--constraints", str(self.cfile),
                               "--work", str(self.tmp / "e"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("board not found", proc.stderr)

    def test_cli_script_runs_standalone(self):
        script = Path(place.__file__)
        proc = subprocess.run([str(config.kicad_python()), "-I", "-W", "ignore", str(script), str(self.board),
                               "--constraints", str(self.cfile), "--work", str(self.tmp / "sa")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotRegex(proc.stdout + proc.stderr, r"memory leak|image handler")
        self.assertTrue((self.tmp / "sa" / "placement.md").exists())


class BlockNetsTest(unittest.TestCase):
    def test_rail_double_weight_and_gnd_once(self):
        with tempfile.TemporaryDirectory() as d:
            board, _ = testing.boost_fixture(d)
            b = pn.LoadBoard(str(board))
            fps = {f.GetReference(): f for f in b.GetFootprints()}
            c = boost_constraints()
            block_of = {r: bl.id for bl in c.blocks for r in [bl.anchor] + bl.members}
            n = place.block_nets(c, fps, block_of)
            # J1-U1 share VIN (rail, x2) and GND (once, x2); J1-U2 share only GND; U1-U2 share VOUT (x2) and GND
            self.assertEqual(n[("J1", "U1")], 4)
            self.assertEqual(n[("J1", "U2")], 2)
            self.assertEqual(n[("U1", "U2")], 4)


if __name__ == "__main__":
    unittest.main()
