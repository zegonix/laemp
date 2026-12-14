import _paths  # noqa: F401
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import gate  # noqa: E402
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
                    kw.get("max_area", 30), "SW", 5, SRC)],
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
        self.assertRegex(out, r"block [AB]\b")
        self.assertFalse((self.tmp / "tiny-work" / "placement.md").exists())

    def test_cli_script_runs_standalone(self):
        script = Path(place.__file__)
        proc = subprocess.run([str(config.kicad_python()), "-I", "-W", "ignore", str(script), str(self.board),
                               "--constraints", str(self.cfile), "--work", str(self.tmp / "sa")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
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
