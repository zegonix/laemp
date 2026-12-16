import _paths  # noqa: F401  (must be first)
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pcbnew

from pcbkit import testing

ROUTE_FIX = Path(__file__).resolve().parents[1] / "scripts" / "route_fix.py"


def run_pass(board, name, *extra):
    p = subprocess.run([sys.executable, "-I", "-W", "ignore", "-B", str(ROUTE_FIX), str(board), "--pass", name] + list(extra),
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr


def widths(board, net):
    b = pcbnew.LoadBoard(str(board))
    return sorted(round(pcbnew.ToMM(t.GetWidth()), 3) for t in b.Tracks() if t.GetClass() == "PCB_TRACK" and t.GetNetname() == net)


class BranchModeTests(unittest.TestCase):                                # pcb-route ruling R28: no necks
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.board = testing.make_board(Path(t.name), (40.0, 20.0), 2, {"Power": {"track_width": 0.8, "nets": ["A"]}})
        testing.add_fp(self.board, "U1", "Package_TO_SOT_SMD", "SOT-23-6", (10, 10), nets={"1": "A", "2": "G"})
        testing.add_fp(self.board, "C1", "Capacitor_SMD", "C_1206_3216Metric", (30, 10), nets={"1": "A", "2": "G"})
        b = pcbnew.LoadBoard(str(self.board))
        fp = {f.GetReference(): f for f in b.GetFootprints()}
        u, c = fp["U1"].FindPadByNumber("1").GetPosition(), fp["C1"].FindPadByNumber("1").GetPosition()
        self.u = (pcbnew.ToMM(u.x), pcbnew.ToMM(u.y))
        self.c = (pcbnew.ToMM(c.x), pcbnew.ToMM(c.y))
        k = (self.u[0] - 1.5, self.u[1])                                   # pin 1 leaves to the left
        testing.add_track(self.board, "A", [self.u, k], 0.3)               # a neck at the 0.6 mm pin
        testing.add_track(self.board, "A", [k, (k[0], 16.0), (self.c[0], 16.0), self.c], 0.8)

    def test_neck_zero_gives_the_branch_one_width(self):
        run_pass(self.board, "unify", "--neck", "0")
        ws = widths(self.board, "A")
        self.assertEqual(len(set(ws)), 1, ws)                             # one run, one width
        self.assertLessEqual(ws[0], 0.6 + 1e-6)                            # no wider than the pin


if __name__ == "__main__":
    unittest.main()
