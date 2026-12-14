import _paths  # noqa: F401
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import rc_common  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
