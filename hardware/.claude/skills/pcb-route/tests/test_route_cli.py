import _paths  # noqa: F401
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import pcbnew as pn  # noqa: E402
import rc_common  # noqa: E402
import shutil  # noqa: E402
import route  # noqa: E402
from pcbkit import config, drc, testing  # noqa: E402
from pcbkit.constraints import PourRule, save_constraints  # noqa: E402

ROUTE = Path(__file__).resolve().parents[1] / "scripts" / "route.py"


def write_constraints(path, pours=None):
    c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                 nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC),
                       _fx.NetRule("VOUT", 1.0, 0.4, None, False, _fx.SRC)],
                 pours=pours or [])
    save_constraints(c, path)
    return path


def run_route(board, cfile, work, env=None, extra=()):
    e = dict(os.environ)
    e.update(env or {})
    cmd = [str(config.kicad_python()), "-I", "-W", "ignore", "-B", str(ROUTE), str(board),
           "--constraints", str(cfile), "--work", str(work)] + list(extra)
    p = subprocess.run(cmd, capture_output=True, text=True, env=e, timeout=1500)
    out = "\n".join(l for l in (p.stdout + p.stderr).splitlines() if "memory leak" not in l and "image handler" not in l)
    return p.returncode, out


def positions(board):
    b = pn.LoadBoard(str(board))
    return {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, f.GetOrientation().AsDegrees()) for f in b.GetFootprints()}


def drc_unconnected(board):
    with tempfile.TemporaryDirectory() as t:
        return len(drc.run_drc(board, Path(t) / "d.json", parity=False).get("unconnected_items", []))


class RouteCliTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def test_missing_freerouting_exits_2(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        before = board.read_bytes()
        rc, out = run_route(board, cfile, self.tmp / "work", env={"PCBKIT_FREEROUTING": r"C:\nope.exe"})
        self.assertEqual(rc, 2)
        self.assertIn("freerouting", out.lower())
        self.assertEqual(board.read_bytes(), before)                           # the input project is never written

    def test_stale_constraints_exit_2_before_any_routing(self):
        board, _ = testing.boost_fixture(self.tmp)
        c = _fx.cons(blocks=[_fx.boost_block()],
                     nets=[_fx.NetRule("NO_SUCH_NET", 1.0, 0.4, None, False, _fx.SRC)])
        cfile = self.tmp / "c.yaml"
        save_constraints(c, cfile)
        rc, out = run_route(board, cfile, self.tmp / "work")
        self.assertEqual(rc, 2)
        self.assertIn("NO_SUCH_NET", out)
        self.assertFalse((self.tmp / "work" / "route.md").exists())

    def test_plane_layers_come_from_whole_board_pours_and_the_stackup(self):
        board4, _ = testing.boost_fixture(self.tmp / "a", layers=4)
        board2, _ = testing.boost_fixture(self.tmp / "b", layers=2)
        c = _fx.cons(pours=[PourRule("GND", ["In1.Cu"], 0.3, [], False, 0, _fx.SRC),
                            PourRule("VOUT", ["In2.Cu", "F.Cu"], 0.3, ["B1"], False, 1, _fx.SRC),
                            PourRule("VIN", ["B.Cu"], 0.3, [], False, 0, _fx.SRC)])
        self.assertEqual(route.plane_layers(c, rc_common.Ctx(str(board4))), ["In1.Cu"])
        self.assertEqual(route.plane_layers(c, rc_common.Ctx(str(board2))), [])

    def test_route_end_to_end_boost(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        before = board.read_bytes()
        rc, out = run_route(board, cfile, work)
        self.assertIn(rc, (0, 1), out)
        report = (work / "route.md").read_text(encoding="utf-8")
        for head in ("Stage 1: switching loops", "Stage 3: power tracks", "Freerouting", "Unrouted nets", "Gate"):
            self.assertIn(head, report)
        routed = work / "proj" / board.name              # ruling R4: the routed board keeps the input board's name
        self.assertTrue(routed.is_file())
        self.assertEqual(drc_unconnected(routed), 0)
        self.assertEqual(board.read_bytes(), before)
        self.assertIn("## Post-clean", report)
        self.assertIn("dangling_left", report)
        self.assertIn("## Route clean-up", report)
        # the clean-up's outcome is recorded: accepted, discarded or failed
        self.assertRegex(report, r"accepted board copied back|cleanup result discarded|clean-up failed")
        # no part moved after the placement checkpoint
        self.assertEqual(positions(routed), positions(board))

    def test_cleanup_that_changes_locked_copper_is_discarded(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        changed = []

        def fake_cleanup(proj_board, cwork, keep_refs):
            self.assertIn("U1", keep_refs)                                    # every footprint is kept in place
            acc = Path(cwork) / "accepted.kicad_pcb"
            acc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(proj_board, acc)
            b = pn.LoadBoard(str(acc))
            t = next(t for t in b.Tracks() if t.IsLocked() and t.GetClass() == "PCB_TRACK")
            t.SetWidth(t.GetWidth() + pn.FromMM(0.07))
            changed.append((t.GetNetname(), t.GetWidth()))
            pn.SaveBoard(str(acc), b)
            return True, "fake", acc

        real = route.run_cleanup
        route.run_cleanup = fake_cleanup
        try:
            rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.run_cleanup = real
        self.assertIn(rc, (0, 1))
        self.assertIn("cleanup changed locked copper", (work / "route.md").read_text(encoding="utf-8"))
        self.assertIn("cleanup result discarded", (work / "route.md").read_text(encoding="utf-8"))
        final = pn.LoadBoard(str(work / "proj" / board.name))
        self.assertFalse(any((t.GetNetname(), t.GetWidth()) in changed for t in final.Tracks()
                             if t.GetClass() == "PCB_TRACK" and t.IsLocked()))

    def test_route_md_survives_a_mid_run_failure(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        real = route.freeroute.run

        def boom(*a, **k):
            raise RuntimeError("freerouting blew up")
        route.freeroute.run = boom
        try:
            with contextlib.redirect_stderr(io.StringIO()):                     # the traceback is expected here
                rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.freeroute.run = real
        self.assertEqual(rc, 2)
        report = (work / "route.md").read_text(encoding="utf-8")
        self.assertIn("Stage 1: switching loops", report)
        self.assertIn("freerouting blew up", report)


if __name__ == "__main__":
    unittest.main()
